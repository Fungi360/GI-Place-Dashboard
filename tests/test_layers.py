"""Stage C: AOI-clipped GIS overlays. Reads the real Inputs; never writes to them."""
import base64
import io
import tempfile
import unittest
from pathlib import Path

import geopandas as gpd  # noqa: E402
import numpy as np  # noqa: E402
import pyogrio  # noqa: E402
import rasterio  # noqa: E402
import shapely  # noqa: E402
from pyproj import Transformer  # noqa: E402
from PIL import Image  # noqa: E402
from rasterio.mask import mask  # noqa: E402
from rasterio.transform import from_bounds  # noqa: E402
from shapely.geometry import shape  # noqa: E402
from shapely.ops import unary_union  # noqa: E402

from backend import config, gis, layers  # noqa: E402

COAST = (-82.03, 26.47, -81.98, 26.51)     # crosses the western boundary edge (Punta Rassa)
INLAND = (-81.72, 26.56, -81.66, 26.62)    # entirely inside, Lehigh Acres
OUTSIDE = (-81.98, 26.60, -81.93, 26.65)   # Cape Coral, outside the study boundary


def png(result):
    return np.array(Image.open(io.BytesIO(base64.b64decode(result["image"].split(",", 1)[1]))))


class LayerOverlays(unittest.TestCase):
    def test_every_available_layer_loads(self):
        listing = layers.list_layers()
        available = [m["id"] for m in listing["layers"] if m["available"]]
        self.assertEqual(len(available), 11)
        for lid in available:
            r = layers.layer_overlay(lid, *COAST)
            self.assertIn(r["type"], ("image", "geojson", "empty"), lid)

    def test_raster_stats_match_independent_mask(self):
        r = layers.layer_overlay("slope", *COAST)
        aoi = layers.Aoi(*COAST)
        with rasterio.open(layers.layer_path("slope")) as ds:
            data, _ = mask(ds, [aoi.geom_src], crop=True, filled=False)
        vals = data.compressed()
        self.assertEqual(r["coverage"]["valid_cells"], vals.size)
        self.assertAlmostEqual(r["stats"]["mean"], float(vals.mean()), places=4)
        self.assertAlmostEqual(r["stats"]["max"], float(vals.max()), places=4)

    def test_raster_image_masked_outside_boundary(self):
        r = layers.layer_overlay("slope", *COAST)
        img = png(r)
        self.assertEqual(r["bounds"], [[COAST[1], COAST[0]], [COAST[3], COAST[2]]])
        transparent = (img[..., 3] == 0).mean()
        # About half of this rectangle is water outside the boundary.
        self.assertGreater(transparent, 0.2)
        self.assertLess(transparent, 0.9)

    def test_vector_clipped_to_aoi(self):
        r = layers.layer_overlay("soil", *COAST)
        self.assertEqual(r["type"], "geojson")
        union = unary_union([shape(f["geometry"]) for f in r["geojson"]["features"]])
        aoi_ll = gis.get_boundary().geom_wgs84.intersection(gis.densified_box(*COAST))
        self.assertLess(union.difference(aoi_ll.buffer(1e-6)).area, 1e-10)
        self.assertTrue(all(f["properties"]["_color"] for f in r["geojson"]["features"]))

    def test_soil_uses_notebook_hsg_colours(self):
        r = layers.layer_overlay("soil", *INLAND)
        for color, label in r["legend"]["items"]:
            code = label.replace("HSG ", "")
            if code in layers.PLACE_HSG_COLORS:
                self.assertEqual(color, layers.PLACE_HSG_COLORS[code])

    def test_outside_selection_is_empty(self):
        for lid in ("slope", "soil", "buildings"):
            r = layers.layer_overlay(lid, *OUTSIDE)
            self.assertEqual(r["type"], "empty", lid)

    def test_dem_covers_the_study_area(self):
        """The DEM in Inputs is complete: values inland, and no partial-coverage note."""
        r = layers.layer_overlay("dem", *INLAND)
        self.assertEqual(r["type"], "image")
        self.assertEqual(r["coverage"]["valid_fraction"], 1.0)
        self.assertFalse(any("% of the study area" in n for n in r["notes"]))

    def test_dem_partial_coverage_is_reported(self):
        """A DEM with values only in the west is reported as partial (stub raster, independent of the file in use)."""
        real = layers.layer_path
        x0, y0, x1, y1 = layers._boundary_src().bounds
        n = 300
        data = np.full((n, n), -9999.0, dtype="float32")
        data[:, :n // 4] = 1.0
        with tempfile.TemporaryDirectory() as tmp:
            stub = Path(tmp) / "DEM.tif"
            with rasterio.open(stub, "w", driver="GTiff", height=n, width=n, count=1, dtype="float32", nodata=-9999.0,
                               crs=layers.SRC_CRS, transform=from_bounds(x0, y0, x1, y1, n, n)) as ds:
                ds.write(data, 1)
            try:
                layers.layer_path = lambda lid: stub if lid == "dem" else real(lid)
                notes = layers.dataset_notes.__wrapped__("dem")
                overlay = layers.layer_overlay.__wrapped__("dem", *INLAND)
            finally:
                layers.layer_path = real
        self.assertTrue(any("% of the study area" in note for note in notes), notes)
        self.assertEqual(overlay["type"], "empty")
        self.assertEqual(overlay["coverage"]["valid_fraction"], 0.0)

    def test_large_vector_becomes_overview(self):
        r = layers.layer_overlay("buildings", *INLAND)
        self.assertEqual(r["type"], "image")
        self.assertTrue(r["overview"])
        self.assertGreater(r["feature_count"], layers.MAX_GEOJSON_FEATURES)

    def test_naip_size_limit(self):
        with self.assertRaises(gis.SelectionError):
            layers.layer_overlay("naip", -81.95, 26.35, -81.60, 26.70)
        r = layers.layer_overlay("naip", *COAST)
        self.assertEqual(r["type"], "image")

    def _box_around_feature(self, path, index, half_ft=2000):
        g = gpd.read_file(path)
        c = g.geometry.iloc[index].representative_point()
        to_ll = Transformer.from_crs(layers.SRC_CRS, "EPSG:4326", always_xy=True)
        w, s = to_ll.transform(c.x - half_ft, c.y - half_ft)
        e, n = to_ll.transform(c.x + half_ft, c.y + half_ft)
        return g, (w, s, e, n)

    def test_sparse_vectors_match_independent_clip(self):
        # Drainage and wetlands: where the files have features, the overlay shows exactly those
        # intersecting AOI = rectangle ∩ boundary (empty results elsewhere are the data, not a bug).
        for lid in ("drainage", "wetlands"):
            path = layers.layer_path(lid)
            for index in (0, pyogrio.read_info(path)["features"] // 2):
                g, box = self._box_around_feature(path, index)
                r = layers.layer_overlay(lid, *box)
                expected = int(shapely.intersects(layers.Aoi(*box).geom_src, g.geometry.values).sum())
                self.assertGreater(expected, 0)
                self.assertEqual(r["type"], "geojson", lid)
                self.assertEqual(r["feature_count"], expected, (lid, index))

    def test_sparse_vectors_whole_boundary_returns_every_feature(self):
        x0, y0, x1, y1 = layers._boundary_src().bounds
        to_ll = Transformer.from_crs(layers.SRC_CRS, "EPSG:4326", always_xy=True)
        w, s = to_ll.transform(x0, y0)
        e, n = to_ll.transform(x1, y1)
        for lid in ("drainage", "wetlands"):
            r = layers.layer_overlay(lid, w - 0.01, s - 0.01, e + 0.01, n + 0.01)
            self.assertEqual(r["feature_count"], pyogrio.read_info(layers.layer_path(lid))["features"], lid)

    def test_inland_wetlands_include_freshwater(self):
        """The reference-matching wetlands file (17,261 NWI polygons) covers inland freshwater wetlands, which the
        previous 462-polygon estuarine-only file did not (README, "Input datasets")."""
        r = layers.layer_overlay("wetlands", *INLAND)
        self.assertEqual(r["type"], "geojson")
        types = {f["properties"].get("WETLAND_TY") for f in r["geojson"]["features"]}
        self.assertTrue(any("Freshwater" in str(t) for t in types), types)
        self.assertFalse(any("under-represented" in n for n in r.get("notes", [])))
        n_lines = pyogrio.read_info(layers.layer_path("drainage"))["features"]
        self.assertTrue(any(f"{n_lines:,} drainage lines" in n for n in layers.dataset_notes("drainage")))

    def test_sparse_wetlands_file_is_explained(self):
        """If a wetlands file holds only a few types, empty results and notes say so (independent of the file in use)."""
        real = layers._vector_summary
        try:
            layers._vector_summary = lambda lid: ({"features": 462, "types": ["Estuarine and Marine Deepwater"]}
                                                  if lid == "wetlands" else real(lid))
            msg = layers._empty_message("wetlands")
            notes = layers.dataset_notes.__wrapped__("wetlands")
        finally:
            layers._vector_summary = real
        self.assertIn("Estuarine and Marine Deepwater", msg)
        self.assertIn("other wetland types may be missing", msg)
        self.assertTrue(any("under-represented" in n for n in notes))
        self.assertFalse(any("% of the study area" in n for n in notes))  # no extent-as-coverage claim

    def test_inputs_opened_read_only(self):
        # Overlay generation must not create sidecar files (e.g. .aux.xml, .qix) in Inputs.
        before = set(config.INPUT_DIR.iterdir())
        layers.layer_overlay("ksat", *COAST)
        layers.layer_overlay("floodplain", *COAST)
        self.assertEqual(before, set(config.INPUT_DIR.iterdir()))


if __name__ == "__main__":
    unittest.main()
