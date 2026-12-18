"""Validation of the selection area calculations against independently known areas.

Run:  ./run_tests.sh   (or: GI_PLACE_INPUT_DIR=... python -m unittest discover -s tests -v)
Reads the real PROJECT_BOUNDARY.shp; never writes to the input folder.
"""
import math
import os
import random
import unittest

import json  # noqa: E402
import urllib.error  # noqa: E402
import urllib.request  # noqa: E402

import geopandas as gpd  # noqa: E402
import numpy as np  # noqa: E402
import shapely  # noqa: E402
from pyproj import Transformer  # noqa: E402
from shapely.geometry import box  # noqa: E402

from backend import config, gis  # noqa: E402

SQM_PER_ACRE = 4046.8564224
SQFT_PER_ACRE = 43560.0
WGS84_A = 6378137.0
WGS84_F = 1 / 298.257223563


def analytic_quadrangle_acres(west, south, east, north):
    """Closed-form area of a lat/lon quadrangle on the WGS84 ellipsoid (no pyproj involved)."""
    e2 = WGS84_F * (2 - WGS84_F)
    e = math.sqrt(e2)

    def q(phi):
        s = math.sin(phi)
        return (1 - e2) * (s / (1 - e2 * s * s) - (1 / (2 * e)) * math.log((1 - e * s) / (1 + e * s)))

    dlon = math.radians(east - west)
    area = 0.5 * WGS84_A ** 2 * dlon * (q(math.radians(north)) - q(math.radians(south)))
    return area / SQM_PER_ACRE


def reproject(geom, src, dst):
    t = Transformer.from_crs(src, dst, always_xy=True)
    return shapely.transform(geom, lambda c: np.column_stack(t.transform(c[:, 0], c[:, 1])))


def to_2882(geom):
    return reproject(geom, "EPSG:4326", "EPSG:2882")


class AreaValidation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.boundary = gis.get_boundary()
        cls.src = gpd.read_file(config.boundary_path())  # original EPSG:2882 geometry

    def assertRel(self, got, expected, rel, msg=""):
        self.assertLessEqual(abs(got - expected), rel * abs(expected), f"{msg} got={got} expected={expected}")

    # --- independently known areas -------------------------------------------------
    def test_rectangle_matches_closed_form_ellipsoid_area(self):
        for rect in [(-81.80, 26.50, -81.79, 26.51),     # ~0.01 degree, ~270 acres
                     (-81.95, 26.35, -81.60, 26.70),     # spans the study area
                     (-82.5, 25.0, -81.0, 27.5)]:        # large, outside the boundary too
            got = gis.selection_area(*rect)["full_acres"]
            self.assertRel(got, analytic_quadrangle_acres(*rect), 1e-7, str(rect))

    def test_one_square_kilometre_equal_area_square(self):
        # Exactly 1 km x 1 km in a Lambert azimuthal equal-area projection centred in the
        # study area is exactly 1,000,000 m^2 on the ellipsoid = 247.1054 acres.
        laea = "+proj=laea +lat_0=26.55 +lon_0=-81.70 +ellps=WGS84 +units=m"
        sq = box(-500, -500, 500, 500).segmentize(5)
        sq_ll = reproject(sq, laea, "EPSG:4326")
        self.assertRel(gis.geodesic_acres(sq_ll), 1e6 / SQM_PER_ACRE, 1e-6)
        self.assertTrue(self.boundary.prepared_wgs84.contains(sq_ll), "test square should lie inside the boundary")

    def test_boundary_area_matches_planar_epsg2882(self):
        planar = float(self.src.area.sum()) / SQFT_PER_ACRE
        # EPSG:2882 is conformal with a scale factor near 0.99994, so planar and ellipsoidal
        # areas should differ by only about 0.01 %.
        self.assertRel(self.boundary.metadata["area_acres"], planar, 3e-4)

    # --- inside / partial / outside cases -----------------------------------------
    def test_entirely_inside(self):
        r = gis.selection_area(-81.70, 26.58, -81.68, 26.60)   # Lehigh Acres area
        self.assertEqual(r["relation"], "inside")
        self.assertEqual(r["inside_acres"], r["full_acres"])

    def test_entirely_outside(self):
        r = gis.selection_area(-82.20, 26.40, -82.15, 26.45)   # Gulf of Mexico, west of Sanibel
        self.assertEqual(r["relation"], "outside")
        self.assertEqual(r["inside_acres"], 0.0)
        self.assertGreater(r["full_acres"], 0)

    def test_inside_boundary_extent_but_outside_polygon(self):
        # Within the boundary's bounding box but over San Carlos Bay, outside the polygon.
        r = gis.selection_area(-82.005, 26.33, -82.0, 26.335)
        self.assertEqual(r["relation"], "outside")
        self.assertEqual(r["inside_acres"], 0.0)

    def test_covering_whole_boundary_returns_boundary_area(self):
        w, s, e, n = self.boundary.metadata["bounds_wgs84"]
        r = gis.selection_area(w - 0.05, s - 0.05, e + 0.05, n + 0.05)
        self.assertEqual(r["relation"], "partial")
        self.assertRel(r["inside_acres"], gis.geodesic_acres(self.boundary.geom_wgs84), 1e-9)

    def test_partial_matches_independent_planar_clip(self):
        # Straddles the straight eastern edge; compare with clipping done entirely in
        # EPSG:2882 against the original shapefile geometry.
        rect = (-81.60, 26.50, -81.52, 26.56)
        r = gis.selection_area(*rect)
        self.assertEqual(r["relation"], "partial")
        rect_2882 = to_2882(gis.densified_box(*rect))
        planar_inside = rect_2882.intersection(self.src.geometry.iloc[0]).area / SQFT_PER_ACRE
        self.assertRel(r["inside_acres"], planar_inside, 3e-4)
        self.assertLess(r["inside_acres"], r["full_acres"])

    def test_inside_never_exceeds_full_random(self):
        rng = random.Random(2882)
        w, s, e, n = self.boundary.metadata["bounds_wgs84"]
        relations = set()
        for _ in range(300):
            x0, x1 = sorted(rng.uniform(w - 0.15, e + 0.15) for _ in range(2))
            y0, y1 = sorted(rng.uniform(s - 0.15, n + 0.15) for _ in range(2))
            if x1 - x0 < 1e-5 or y1 - y0 < 1e-5:
                continue
            r = gis.selection_area(x0, y0, x1, y1)
            relations.add(r["relation"])
            self.assertGreaterEqual(r["inside_acres"], 0.0)
            self.assertLessEqual(r["inside_acres"], r["full_acres"])
            self.assertAlmostEqual(r["inside_acres"] + r["outside_acres"], r["full_acres"], places=6)
        self.assertEqual(relations, {"inside", "partial", "outside"})

    # --- request validation -------------------------------------------------------
    def test_invalid_rectangles_rejected(self):
        bad = [{}, {"west": "a", "south": 1, "east": 2, "north": 3},
               {"west": -81.7, "south": 26.6, "east": -81.8, "north": 26.7},   # west > east
               {"west": -81.7, "south": 26.6, "east": -81.7, "north": 26.7},   # zero width
               {"west": -200, "south": 26.6, "east": -81.7, "north": 26.7},
               {"west": -90, "south": 20, "east": -80, "north": 30},           # too large
               {"west": float("nan"), "south": 26.6, "east": -81.7, "north": 26.7}]
        for body in bad:
            with self.assertRaises(gis.SelectionError, msg=str(body)):
                gis.parse_rectangle(body)


class ApiSmoke(unittest.TestCase):
    """Exercises the running server (start.sh); skipped if it is not running."""
    BASE = os.environ.get("GI_PLACE_TEST_URL", "http://127.0.0.1:8001")

    def post(self, body: bytes):
        req = urllib.request.Request(self.BASE + "/api/selection/area", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as exc:
            return exc.code, json.load(exc)

    def setUp(self):
        try:
            urllib.request.urlopen(self.BASE + "/api/health", timeout=3)
        except OSError:
            self.skipTest(f"server not running at {self.BASE}")

    def test_endpoint(self):
        status, body = self.post(json.dumps({"west": -81.70, "south": 26.58, "east": -81.68, "north": 26.60}).encode())
        self.assertEqual(status, 200)
        self.assertEqual(body["relation"], "inside")
        self.assertEqual(self.post(b'{"west": 1}')[0], 422)
        self.assertEqual(self.post(b"not json")[0], 400)


if __name__ == "__main__":
    unittest.main()
