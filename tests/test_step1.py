"""Step 1 existing conditions: backend results versus (1) the notebook's own output GeoTIFFs and
(2) an independent application of the notebook rules.

The independent version shares no code with backend/step1.py: it samples every source raster at
the analysis-cell centres directly (no warping), tests cell centres against vector geometry with
shapely, and measures riparian/drainage distances with an STRtree instead of buffering polygons.
Reads the real Inputs; never writes to them (results saving is disabled here).
"""
import json
import math
import os
import threading
import time
import unittest
import urllib.request
import uuid

os.environ["GI_PLACE_RESULTS_DIR"] = ""

import numpy as np  # noqa: E402
import pyogrio  # noqa: E402
import rasterio  # noqa: E402
import shapely  # noqa: E402

from backend import config, gis, layers, runs, step1  # noqa: E402
from tests import paths  # noqa: E402

# Another test module may have imported backend.config first (before the variable above was set).
config.RESULTS_DIR = None

# Notebook reference layers for the current (reference-matching) inputs: the isolated notebook reproduction
# (README, "Input datasets"). Set GI_PLACE_NOTEBOOK_OUT to GI_Dashboard/Outputs/Step1_Existing_Condition_
# Characterization/Layers to compare with the previous notebook run (made from the old inputs) instead.
NOTEBOOK_OUT = os.environ.get("GI_PLACE_NOTEBOOK_OUT", paths.STEP1_LAYERS) + os.sep
needs_notebook_layers = unittest.skipUnless(os.path.isdir(NOTEBOOK_OUT), "notebook Step 1 layers not found")
FEMA_A = (-81.832, 26.452, -81.816, 26.468)    # FEMA Zone A polygon, NAIP water, steep cells
DRAIN = (-81.700, 26.575, -81.685, 26.590)     # a natural drainage line, steep cells
COAST = (-82.03, 26.47, -81.98, 26.51)         # crosses the boundary; wetlands; missing land cover
OUTSIDE = (-81.98, 26.60, -81.93, 26.65)       # Cape Coral, outside the study boundary
DEFAULT = step1.Step1Settings()


# ---------------------------------------------------------------- independent implementation
def centres(grid):
    h, w = grid.shape
    t = grid.transform
    xs = t.c + (np.arange(w) + 0.5) * t.a
    ys = t.f + (np.arange(h) + 0.5) * t.e
    return np.meshgrid(xs, ys)


def sample(path, x, y, boundary):
    """Value of the source pixel containing each point; nodata where that pixel is nodata or its
    centre lies outside the boundary (the notebook clips each source raster before aligning it)."""
    with rasterio.open(path) as ds:
        t = ds.transform
        col = np.floor((x - t.c) / t.a).astype(np.int64)
        row = np.floor((y - t.f) / t.e).astype(np.int64)
        r0, c0 = int(row.min()), int(col.min())
        r1, c1 = int(row.max()) + 1, int(col.max()) + 1
        # Read the in-bounds part and pad with nodata. Same values as ds.read(boundless=True), which
        # segfaults in GDAL 3.10 / rasterio 1.4.4 here after the backend run has used GDAL in this process.
        arr = np.full((r1 - r0, c1 - c0), ds.nodata if ds.nodata is not None else 0, dtype=ds.dtypes[0])
        rr0, cc0, rr1, cc1 = max(r0, 0), max(c0, 0), min(r1, ds.height), min(c1, ds.width)
        if rr1 > rr0 and cc1 > cc0:
            arr[rr0 - r0:rr1 - r0, cc0 - c0:cc1 - c0] = ds.read(
                1, window=rasterio.windows.Window(cc0, rr0, cc1 - cc0, rr1 - rr0))
        vals = arr[row - r0, col - c0].astype("float64")
        pcx, pcy = t.c + (col + 0.5) * t.a, t.f + (row + 0.5) * t.e
        missing = (vals == ds.nodata) | ~shapely.contains_xy(boundary, pcx, pcy)
    return vals, missing


def read(name, bounds, where=None, columns=None):
    f = pyogrio.read_dataframe(step1.input_path(name), bbox=bounds, where=where, columns=columns)
    return f[f.geometry.notna() & ~f.geometry.is_empty]


def nearest_distance(geoms, x, y):
    if len(geoms) == 0:
        return np.full(x.shape, np.inf)
    tree = shapely.STRtree(geoms)
    pts = shapely.points(x.ravel(), y.ravel())
    idx, dist = tree.query_nearest(pts, return_distance=True, all_matches=False)
    out = np.full(pts.shape, np.inf)
    out[idx[0]] = dist
    return out.reshape(x.shape)


def independent(rect, s):
    aoi = layers.Aoi(*rect)
    grid = step1.make_grid(aoi.geom_src.bounds)
    b = layers._boundary_src()
    x, y = centres(grid)
    inb = shapely.contains_xy(b, x, y)
    inside = inb & shapely.contains_xy(aoi.geom_src, x, y)

    lc, lc_missing = sample(step1.input_path("landcover_NAIP_Coded1.tif"), x, y, b)
    lc[lc_missing] = 0
    lc[~np.isin(lc, (0, 1, 2, 3, 4))] = 0
    canopy, c_missing = sample(step1.input_path("Tree_Canopy_Final.tif"), x, y, b)
    canopy[c_missing] = 0
    slope, s_missing = sample(step1.input_path("Slope.tif"), x, y, b)
    slope[s_missing] = 0

    # Riparian: distance from each cell centre to NAIP water cells (as squares), wetlands, FEMA Zone A.
    cell = grid.cell
    m = math.ceil(s.riparian_buffer_ft / cell) + 3
    ctx = step1.make_grid(aoi.geom_src.bounds, margin_cells=m)
    cx, cy = centres(ctx)
    clc, cmiss = sample(step1.input_path("landcover_NAIP_Coded1.tif"), cx, cy, b)
    water = (clc == 3) & ~cmiss & shapely.contains_xy(b, cx, cy)
    h = cell / 2
    boxes = list(shapely.box(cx[water] - h, cy[water] - h, cx[water] + h, cy[water] + h))
    q = tuple(step1.expand(grid.bounds(), s.riparian_buffer_ft + 2 * cell))
    boxes += list(shapely.buffer(read("wetlands.shp", q).geometry.values, 0))
    fema = read("fema_floodplains.shp", q, columns=["FLD_ZONE"])
    boxes += list(shapely.buffer(fema[fema.FLD_ZONE.astype(str).str.strip().str.upper() == "A"].geometry.values, 0))
    rip_dist = nearest_distance(np.array(boxes, dtype=object), x, y)

    # Drainage lines: distance and distance to line ends.
    lines = read("Natural_Drain_Line_300000.shp", tuple(step1.expand(grid.bounds(), 6 * s.drainage_buffer_ft + 50)))
    lines = lines[lines.geom_type.isin(["LineString", "MultiLineString"])].geometry.values
    dr_dist = nearest_distance(lines, x, y)
    parts = shapely.get_parts(lines) if len(lines) else np.array([], dtype=object)
    ends = np.array([shapely.points(shapely.get_coordinates(p)[[0, -1]]) for p in parts], dtype=object).ravel() \
        if len(parts) else np.array([], dtype=object)
    end_dist = nearest_distance(np.array(list(ends), dtype=object), x, y)

    soils = read("Soil_HSG.shp", tuple(grid.bounds()), columns=["hy"])
    hy = soils.hy.astype(str).str.upper().str.replace(" ", "", regex=False)
    ab = shapely.union_all(shapely.buffer(soils[hy.isin(["A", "B"])].geometry.values, 0))
    in_ab = shapely.contains_xy(ab, x, y) if not ab.is_empty else np.zeros(x.shape, bool)

    d = s.riparian_buffer_ft
    out = {
        "rip_dist": rip_dist, "dr_dist": dr_dist, "end_dist": end_dist,
        "riparian": (rip_dist <= d) & inb,
        "rip_uncertain": np.abs(rip_dist - d) <= d * (1 - math.cos(math.pi / 64)) + 1e-6,
        "trees": (canopy > s.tree_canopy_threshold_pct) & inb,
        "recharge": in_ab & (lc != 1) & inb,
        "steep": (slope > s.steep_slope_threshold_pct) & inb,
        "lc": lc, "canopy": canopy, "slope": slope, "inside": inside, "grid": grid,
    }
    dd = s.drainage_buffer_ft
    out["drain_sure"] = (dr_dist < dd * 0.999) & (end_dist > dd * 1.001) & inb
    out["drain_possible"] = (dr_dist <= step1.MITRE_LIMIT * dd + 1e-6) & inb
    for k in ("riparian", "trees", "recharge", "steep", "drain_sure", "drain_possible"):
        out[k] &= inside
    return out


def backend(rect, s):
    return step1.compute(layers.Aoi(*rect), s)


@needs_notebook_layers
class NotebookOutputs(unittest.TestCase):
    """At the default settings the notebook's own GeoTIFFs are an exact reference."""

    def test_defaults_match_notebook_geotiffs(self):
        counts = {}
        for rect in (FEMA_A, DRAIN, COAST):
            r = backend(rect, DEFAULT)
            g = r["grid"]
            lc = independent(rect, DEFAULT)["lc"]
            for spec in step1.LAYERS:
                with rasterio.open(NOTEBOOK_OUT + spec["file"]) as ds:
                    self.assertEqual(ds.transform, step1.dem_grid_info()[1])
                    ref = ds.read(1, window=g.window).astype(bool) & r["inside"]
                mine = r["arrays"][spec["id"]].astype(bool)
                diff = mine ^ ref
                canopy_missing = r["quality"]["canopy_missing"]
                if spec["id"] == "trees":
                    # The notebook counted missing canopy (255 passed through the warp) as trees.
                    self.assertTrue(np.all(ref[diff] & canopy_missing[diff]), (rect, int(diff.sum())))
                    self.assertFalse(np.any(mine & canopy_missing))
                elif spec["id"] == "pervious":
                    # ... and counted missing land cover as pervious; cells freed from "trees" may be pervious.
                    self.assertTrue(np.all((ref[diff] & (lc[diff] == 0)) | canopy_missing[diff]), (rect, int(diff.sum())))
                else:
                    self.assertEqual(int(diff.sum()), 0, (rect, spec["id"]))
                counts.setdefault(spec["id"], 0)
                counts[spec["id"]] += int(diff.sum())
        print("\n  cells differing from the notebook GeoTIFFs (explained above):", counts)


# Known issue (README, "Known issue: riparian buffer overreach"). With the 17,261-polygon wetlands, the notebook's
# riparian method (merge water, wetlands and FEMA Zone A, then buffer once), which the dashboard reproduces, marks
# these 8 cells riparian although their true distance to the nearest source is 100.54-103.94 ft (> 100 ft).
# Recorded for exactly this area and buffer; keys are (selection, riparian_buffer_ft); cells are DEM-grid (row, col).
# Found Nov 18 2026 for every setting combination these tests use; no other area/buffer showed a difference.
KNOWN_RIPARIAN_OVERREACH = {
    (FEMA_A, 100.0): frozenset({(5867, 3902), (5870, 3904), (5873, 3906), (5876, 3908),
                                (5879, 3910), (5882, 3912), (5885, 3914), (5888, 3916)}),
}


def riparian_disagreement(r, ind):
    """Cells (DEM-grid row, col) where dashboard and independent riparian differ, outside the arc tolerance band."""
    g = r["grid"]
    bad = (r["arrays"]["riparian"].astype(bool) ^ ind["riparian"]) & ~ind["rip_uncertain"]
    rows, cols = np.nonzero(bad)
    return bad, {(int(g.window.row_off + a), int(g.window.col_off + b)) for a, b in zip(rows, cols)}


class IndependentRules(unittest.TestCase):
    def check(self, rect, s):
        r = backend(rect, s)
        ind = independent(rect, s)
        a = r["arrays"]
        self.assertTrue(np.array_equal(r["inside"], ind["inside"]))
        for k in ("trees", "recharge", "steep"):
            self.assertEqual(int((a[k].astype(bool) ^ ind[k]).sum()), 0, (rect, s, k))
        # Riparian: exact agreement, except the recorded known-issue cells for this exact area and buffer (if any).
        bad, cells = riparian_disagreement(r, ind)
        known = KNOWN_RIPARIAN_OVERREACH.get((rect, s.riparian_buffer_ft), frozenset())
        self.assertEqual(sorted(cells - known), [], (rect, s, "riparian: disagreement outside the known-issue cells"))
        self.assertFalse(np.any(bad & ~a["riparian"].astype(bool)), (rect, s, "riparian: oracle-only cells"))
        dr = a["drainage"].astype(bool)
        self.assertEqual(int((ind["drain_sure"] & ~dr).sum()), 0, (rect, s, "drainage missing"))
        self.assertEqual(int((dr & ~ind["drain_possible"]).sum()), 0, (rect, s, "drainage too far"))
        union = a["riparian"] | a["trees"] | a["recharge"] | a["drainage"] | a["steep"]
        exp_perv = np.isin(ind["lc"], (2, 3, 4)) & ~union.astype(bool) & ind["inside"]
        self.assertTrue(np.array_equal(a["pervious"].astype(bool), exp_perv), (rect, s, "pervious"))
        return r, ind

    def test_defaults(self):
        for rect in (FEMA_A, DRAIN, COAST):
            r, ind = self.check(rect, DEFAULT)
        r, _ = self.check(FEMA_A, DEFAULT)
        self.assertGreater(r["info"]["fema_zone_a_polygons"], 0)
        self.assertGreater(r["arrays"]["riparian"].sum(), 0)
        r, _ = self.check(DRAIN, DEFAULT)
        self.assertGreater(r["arrays"]["drainage"].sum(), 0)
        r, _ = self.check(COAST, DEFAULT)
        self.assertGreater(r["info"]["wetland_polygons"], 0)

    def test_each_setting_changes_only_its_layer(self):
        base = {rect: backend(rect, DEFAULT)["arrays"] for rect in (FEMA_A, DRAIN)}
        cases = [
            ("riparian_buffer_ft", 250.0, "riparian", "grows"), ("riparian_buffer_ft", 0.0, "riparian", "shrinks"),
            ("drainage_buffer_ft", 300.0, "drainage", "grows"), ("drainage_buffer_ft", 30.0, "drainage", "shrinks"),
            ("tree_canopy_threshold_pct", 20.0, "trees", "grows"), ("tree_canopy_threshold_pct", 90.0, "trees", "shrinks"),
            ("steep_slope_threshold_pct", 5.0, "steep", "grows"), ("steep_slope_threshold_pct", 40.0, "steep", "shrinks"),
        ]
        for key, value, layer, direction in cases:
            s = step1.Step1Settings(**{key: value})
            rect = DRAIN if layer == "drainage" else FEMA_A
            r, ind = self.check(rect, s)
            a, b0 = r["arrays"], base[rect]
            new, old = a[layer].astype(bool), b0[layer].astype(bool)
            if direction == "grows":
                self.assertTrue(np.all(new >= old) and new.sum() > old.sum(), (key, value))
            else:
                self.assertTrue(np.all(new <= old) and new.sum() < old.sum(), (key, value))
            for other in ("riparian", "trees", "recharge", "drainage", "steep"):
                if other != layer:
                    self.assertTrue(np.array_equal(a[other], b0[other]), (key, value, other))

    def test_thresholds_are_strict(self):
        ind = independent(FEMA_A, DEFAULT)
        vals, counts = np.unique(ind["canopy"][ind["inside"]], return_counts=True)
        t = float(vals[np.argmax(counts * (vals > 0) * (vals < 100))])  # a common canopy value
        r = backend(FEMA_A, step1.Step1Settings(tree_canopy_threshold_pct=t))
        trees = r["arrays"]["trees"].astype(bool)
        at_t = (ind["canopy"] == t) & ind["inside"]
        self.assertGreater(at_t.sum(), 0)
        self.assertFalse(np.any(trees & at_t))
        self.assertTrue(np.all(trees[(ind["canopy"] > t) & ind["inside"]]))


class KnownIssueRiparianOverreach(unittest.TestCase):
    """README, "Known issue: riparian buffer overreach". Reproducible example and the evidence for it."""

    @needs_notebook_layers
    def test_example_is_reproducible(self):
        """FEMA_A, default settings: exactly the 8 recorded cells differ; only the dashboard (and the notebook) mark
        them riparian; their true distance is just over 100 ft; buffering the nearest single polygon does not reach them."""
        r, ind = backend(FEMA_A, DEFAULT), independent(FEMA_A, DEFAULT)
        bad, cells = riparian_disagreement(r, ind)
        self.assertEqual(cells, KNOWN_RIPARIAN_OVERREACH[(FEMA_A, 100.0)])
        self.assertTrue(np.all(r["arrays"]["riparian"].astype(bool)[bad]))       # dashboard: riparian
        self.assertFalse(np.any(ind["riparian"][bad]))                           # exact distance: not riparian
        dist = ind["rip_dist"][bad]
        self.assertTrue(np.all((dist > 100.5) & (dist < 104.0)), dist)
        g = r["grid"]
        with rasterio.open(NOTEBOOK_OUT + "riparian_areas.tif") as ds:           # notebook parity at these cells
            self.assertTrue(np.all(ds.read(1, window=g.window)[bad] == 1))
        x, y = centres(g)
        px, py = x[bad], y[bad]
        wet = read("wetlands.shp", (px.min() - 500, py.min() - 500, px.max() + 500, py.max() + 500))
        pts = shapely.points(px, py)
        nearest = wet.geometry.values[int(np.argmin([shapely.distance(gm, pts).min() for gm in wet.geometry.values]))]
        self.assertFalse(np.any(shapely.contains_xy(shapely.buffer(nearest, 100.0), px, py)))

    @unittest.expectedFailure
    def test_riparian_matches_exact_distance_at_default_buffer(self):
        """Strict expected failure: exact agreement with the independent distance check at FEMA_A, default buffer.
        An unexpected success means the overreach is gone (or the inputs changed) and must be reviewed."""
        r, ind = backend(FEMA_A, DEFAULT), independent(FEMA_A, DEFAULT)
        _, cells = riparian_disagreement(r, ind)
        self.assertEqual(sorted(cells), [])


class Edges(unittest.TestCase):
    def test_result_does_not_depend_on_selection_size(self):
        """Buffers reach across selection edges: a small selection equals the same cells of a larger one."""
        small = (-81.828, 26.456, -81.820, 26.464)
        s = step1.Step1Settings(riparian_buffer_ft=300, drainage_buffer_ft=300)
        big, sm = backend(FEMA_A, s), backend(small, s)
        rs, cs = big["grid"].sub(sm["grid"])
        for k in sm["arrays"]:
            self.assertTrue(np.array_equal(big["arrays"][k][rs, cs][sm["inside"]], sm["arrays"][k][sm["inside"]]), k)

    def test_sources_beyond_selection_edge_buffer_into_it(self):
        """Some riparian cells exist only because of water/wetlands outside the selection."""
        r, ind = backend(COAST, DEFAULT), independent(COAST, DEFAULT)
        g, aoi_geom = r["grid"], layers.Aoi(*COAST).geom_src
        x, y = centres(g)
        water_in, h = (ind["lc"] == 3) & ind["inside"], g.cell / 2
        own = list(shapely.box(x[water_in] - h, y[water_in] - h, x[water_in] + h, y[water_in] + h))
        wet = read("wetlands.shp", tuple(g.bounds()))
        own += [p for p in shapely.intersection(shapely.buffer(wet.geometry.values, 0), aoi_geom) if not p.is_empty]
        d_own = nearest_distance(np.array(own, dtype=object), x, y)
        only_outside = r["arrays"]["riparian"].astype(bool) & (d_own > DEFAULT.riparian_buffer_ft + 1)
        self.assertGreater(int(only_outside.sum()), 0)

    def test_partially_outside_boundary(self):
        r = step1.run(*COAST, DEFAULT)
        area = gis.selection_area(*COAST)
        self.assertEqual(area["relation"], "partial")
        self.assertLess(abs(r["aoi"]["acres"] - area["inside_acres"]) / area["inside_acres"], 0.005)
        full = backend(COAST, DEFAULT)
        b = layers._boundary_src()
        x, y = centres(full["grid"])
        outside = ~shapely.contains_xy(b, x, y)
        for k, v in full["arrays"].items():
            self.assertEqual(int(v[outside].sum()), 0, k)
        for l in r["layers"]:
            self.assertLessEqual(l["acres"], r["aoi"]["acres"] + 1e-9)
        self.assertEqual(len(r["layers"]), 6)
        self.assertTrue(all(l["image"].startswith("data:image/png;base64,") for l in r["layers"]))

    def test_outside_boundary_rejected(self):
        with self.assertRaises(gis.SelectionError):
            step1.run(*OUTSIDE, DEFAULT)


class MissingData(unittest.TestCase):
    def test_missing_land_cover_is_never_pervious(self):
        r = backend(COAST, DEFAULT)
        lc = independent(COAST, DEFAULT)["lc"]
        missing = (lc == 0) & r["inside"]
        self.assertGreater(int(missing.sum()), 0)  # COAST has cells without land cover
        self.assertEqual(int(r["arrays"]["pervious"][missing].sum()), 0)
        self.assertEqual(int(r["quality"]["landcover_missing"].sum()), int(missing.sum()))

    def test_residual_pervious_unit(self):
        lc = np.array([[0, 1, 2, 3, 4, 7]], dtype=np.uint8)
        lc[lc == 7] = 0
        bnd = np.ones_like(lc)
        none = [np.zeros_like(lc)] * 5
        self.assertEqual(step1.residual_pervious(lc, bnd, none).tolist(), [[0, 0, 1, 1, 1, 0]])
        trees = np.array([[0, 0, 1, 0, 0, 0]], dtype=np.uint8)
        self.assertEqual(step1.residual_pervious(lc, bnd, [trees] + none[:4]).tolist(), [[0, 0, 0, 1, 1, 0]])

    def test_missing_canopy_and_slope_never_count(self):
        r = backend(COAST, DEFAULT)
        q = r["quality"]
        self.assertGreater(int(q["canopy_missing"].sum()), 0)
        self.assertEqual(int(r["arrays"]["trees"][q["canopy_missing"]].sum()), 0)
        self.assertEqual(int(r["arrays"]["steep"][q["slope_missing"]].sum()), 0)


class Settings(unittest.TestCase):
    def test_defaults_are_documented_values(self):
        self.assertEqual(step1.Step1Settings.parse({}), step1.Step1Settings(100.0, 100.0, 50.0, 25.0))

    def test_invalid_rejected(self):
        for bad in ({"riparian_buffer_ft": -1}, {"tree_canopy_threshold_pct": 101}, {"steep_slope_threshold_pct": "x"},
                    {"drainage_buffer_ft": float("nan")}, {"drainage_buffer_ft": 1e6}, {"bogus": 1},
                    {"riparian_buffer_ft": True}, [1, 2]):
            with self.assertRaises(gis.SelectionError, msg=str(bad)):
                step1.Step1Settings.parse(bad)


class Notes(unittest.TestCase):
    def test_wetland_note_describes_the_file_in_use(self):
        frame = pyogrio.read_dataframe(step1.input_path("wetlands.shp"), columns=["WETLAND_TY"], read_geometry=False)
        note = step1.wetland_note()
        self.assertIn(f"{len(frame):,} polygons", note)
        for t in frame["WETLAND_TY"].unique():
            self.assertIn(str(t), note)


class Supersede(unittest.TestCase):
    def test_newer_request_supersedes_running_one(self):
        big = (-81.85, 26.45, -81.72, 26.57)
        box = {}

        token = "supersede-test-token"

        def go():
            try:
                box["r"] = step1.run(*big, step1.Step1Settings(riparian_buffer_ft=123.0), runs.DIRECT, token)
            except Exception as exc:  # noqa: BLE001
                box["e"] = exc

        t = threading.Thread(target=go)
        t.start()
        time.sleep(0.5)
        self.assertTrue(step1.cancel(runs.DIRECT, token))
        t.join(120)
        self.assertIsInstance(box.get("e"), step1.Superseded)


SERVER = os.environ.get("GI_PLACE_TEST_SERVER", "http://127.0.0.1:8001")


API_SESSION = str(uuid.uuid4())


def post(path, body):
    body = {**body, "run_token": body.get("run_token", uuid.uuid4().hex)}
    req = urllib.request.Request(SERVER + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", "X-GI-Session": API_SESSION})
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


class Api(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            urllib.request.urlopen(SERVER + "/api/health", timeout=2)
        except OSError:
            raise unittest.SkipTest("server not running")

    def test_run_and_errors(self):
        w, s, e, n = DRAIN
        code, body = post("/api/step1/run", {"west": w, "south": s, "east": e, "north": n,
                                             "settings": {"drainage_buffer_ft": 150}})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["settings"]["drainage_buffer_ft"], 150.0)
        self.assertEqual([l["id"] for l in body["layers"]], [l["id"] for l in step1.LAYERS])
        code, body = post("/api/step1/run", {"west": OUTSIDE[0], "south": OUTSIDE[1], "east": OUTSIDE[2], "north": OUTSIDE[3]})
        self.assertEqual(code, 422)
        code, body = post("/api/step1/run", {"west": w, "south": s, "east": e, "north": n,
                                             "settings": {"tree_canopy_threshold_pct": 150}})
        self.assertEqual(code, 422)
        self.assertIn("cannot exceed", body["error"])


if __name__ == "__main__":
    unittest.main()
