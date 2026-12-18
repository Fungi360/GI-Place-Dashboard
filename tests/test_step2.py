"""Step 2 feasibility, all 16 runoff-source/BMP combinations: backend results versus the local notebook run.

References (read only):
  * the notebook's feasible-domain GeoTIFFs 01-16 (default settings);
  * a notebook-rule oracle written here independently of backend/step2.py: the notebook's expressions applied
    to the notebook's saved WhiteboxTools distance rasters and to rasters read here, for changed settings;
  * the notebook source, for defaults and the file -> function mapping.

Two kinds of comparison are kept apart:
  * notebook inputs: the notebook's own Step 1 pervious and riparian layers are given to the backend, so any
    difference would come from Step 2 itself (expected: none);
  * production: the dashboard's own Step 1 layers; differences may occur only where those layers differ from
    the notebook's (documented Step 1 fixes).
Reads the real Inputs; never writes to them (results saving is disabled here).
"""
import asyncio
import json
import os
import re
import threading
import time
import unittest
import uuid

os.environ["GI_PLACE_RESULTS_DIR"] = ""

import numpy as np  # noqa: E402
import rasterio  # noqa: E402
from scipy.ndimage import distance_transform_edt  # noqa: E402
from starlette.requests import Request  # noqa: E402

from backend import app as app_module, config, runs, step1, step2  # noqa: E402
from tests import paths  # noqa: E402

# Another test module may have imported backend.config first (before the variable above was set).
config.RESULTS_DIR = None

INPUTS = str(config.INPUT_DIR)
DATA = str(config.INPUT_DIR.parent)
# Notebook reference for the current (reference-matching) inputs: the isolated notebook reproduction in
# Step2_reference_verification_20261117 (README, "Input datasets"). The previous notebook run's outputs in
# GI_Dashboard/Outputs were made from the old inputs and stay untouched; point the variables there to use them.
NB2 = os.environ.get("GI_PLACE_NOTEBOOK2_OUT", paths.STEP2_OUTPUTS)
NB1 = os.environ.get("GI_PLACE_NOTEBOOK1_LAYERS", paths.STEP1_LAYERS)
# Source-distance rasters (buildings, parking/roads, all impervious) from the notebook run; their inputs did not change.
SRC_DIST = os.environ.get("GI_PLACE_SOURCE_DIST", os.path.join(DATA, "Outputs", "Step2_Binary_Feasibility_Screening",
                                                                "Distance_Rasters"))
NB2_SOURCE = os.path.join(DATA, "reference", "Step2_Binary_Feasibility_Screening_Oct_27_2026.ipynb")
WBT_DIST = {"roof": "dist_buildings_aligned.tif", "parking": "dist_parkingroads_aligned.tif",
            "site": "dist_siteimp_aligned.tif"}
ROOF, PARK = "03_roof_bioretention_rain_garden", "09_parking_bioretention_rain_garden"
ALL = list(step2.BMPS)

FEMA_A = (-81.832, 26.452, -81.816, 26.468)   # FEMA Zone A, riparian buffers
DRAIN = (-81.700, 26.575, -81.685, 26.590)    # a natural drainage line
COAST = (-82.03, 26.47, -81.98, 26.51)        # crosses the boundary; missing canopy and land cover
URBAN = (-81.80, 26.42, -81.775, 26.445)      # dense buildings, parking and roads
AREAS = {"FEMA_A": FEMA_A, "DRAIN": DRAIN, "COAST": COAST, "URBAN": URBAN}

S1 = step1.Step1Settings()


def have_notebook_outputs():
    return os.path.isdir(os.path.join(NB2, "Feasible_Domains")) and os.path.isdir(NB1)


def read_window(path, window, nodata_to_nan=True):
    with rasterio.open(path) as ds:
        a = ds.read(1, window=window)
        nod = ds.nodata
    if not nodata_to_nan:
        return a
    a = a.astype(np.float32)
    if nod is not None and not np.isnan(nod):
        a[a == nod] = np.nan
    return a


def s1_run(rect, s1=S1):
    """Step 1 result and arrays, obtained the way step2.run obtains them."""
    res = step1.run(*rect, s1)
    arr, _ = step2.step1_layers(rect, s1, step2.Aoi(*rect), lambda: None)
    return res, arr


def nb_pervious(grid):
    return (read_window(os.path.join(NB1, "pervious_areas.tif"), grid.window, False) == 1).astype(np.uint8)


def nb_riparian(rect, setback_ft):
    """The notebook's Step 1 riparian raster on the same extended window the backend uses."""
    aoi = step2.Aoi(*rect)
    margin = step2._margin_cells(setback_ft, step1.make_grid(aoi.geom_src.bounds).cell)
    E = step1.make_grid(aoi.geom_src.bounds, margin_cells=margin)
    return E, (read_window(os.path.join(NB1, "riparian_areas.tif"), E.window, False) == 1).astype(np.uint8)


def defaults(bmp):
    return step2.Step2Settings(**step2.BMPS[bmp]["defaults"])


def backend(rect, bmp, s, inputs="production", s1=S1):
    """Feasible cells from the backend's own code path (compute is what run() calls)."""
    spec = step2.BMPS[bmp]
    aoi = step2.Aoi(*rect)
    _, arr = s1_run(rect, s1)
    g, inside = arr["grid"], arr["inside"]
    perv = rip = None
    if "perv" in spec["uses"]:
        perv = arr["arrays"]["pervious"] if inputs == "production" else nb_pervious(g)
    if "rip" in spec["uses"]:
        rip = (step2.riparian_for(rect, s1, aoi, s.rip_min_ft, lambda: None) if inputs == "production"
               else nb_riparian(rect, s.rip_min_ft))
    out = step2.compute(aoi, spec, s, perv, g, inside, riparian=rip)
    return out["feasible"].astype(bool), arr, out


def notebook_tif(bmp, grid, inside):
    return (read_window(os.path.join(NB2, "Feasible_Domains", step2.BMPS[bmp]["notebook_file"]), grid.window,
                        False) == 1) & inside


def oracle(bmp, s, grid, perv01):
    """The notebook's section-6 expressions, written out here, on the notebook's WhiteboxTools distances."""
    spec = step2.BMPS[bmp]
    fn = spec["notebook_rule"]
    if fn.startswith("at_source"):
        src = read_window(os.path.join(INPUTS, spec["source_file"]), grid.window)
        return np.isfinite(src) & (src != 0), None
    d = read_window(os.path.join(SRC_DIST, WBT_DIST[spec["source"]]), grid.window)
    sl = read_window(os.path.join(INPUTS, "Slope.tif"), grid.window)
    gw = read_window(os.path.join(INPUTS, "Water_Depth_SAS.tif"), grid.window)
    pv = np.where(perv01 == 1, 1.0, np.nan).astype(np.float32)
    v3 = np.isfinite(d) & np.isfinite(sl) & np.isfinite(pv)

    def GW(t):
        return (~np.isfinite(gw)) | (gw >= t)

    if fn in ("roof_bioswale_or_bioretention", "parking_infiltration_trench", "parking_bioswale_or_bioretention"):
        out = v3 & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (sl < s.slope_max_pct) & GW(s.gw_min_ft) & (pv == 1)
    elif fn == "roof_trees":
        out = np.isfinite(d) & np.isfinite(pv) & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (pv == 1)
    elif fn == "parking_trees":
        out = v3 & (d < s.dist_max_ft) & (sl < s.slope_max_pct) & (pv == 1)
    else:  # site_*
        out = v3 & (d > s.dist_min_ft) & (sl < s.slope_max_pct) & (pv == 1)
        if s.gw_min_ft is not None:
            out &= GW(s.gw_min_ft)
        rip = read_window(os.path.join(NB2, "Distance_Rasters", "riparian_dist_aligned.tif"), grid.window)
        out &= np.isfinite(rip) & (rip >= s.rip_min_ft)
    return out, d


# ================================================================ default settings vs the notebook GeoTIFFs
@unittest.skipUnless(have_notebook_outputs(), "local notebook outputs not found")
class NotebookOutputs(unittest.TestCase):
    def test_notebook_inputs_match_notebook_geotiffs(self):
        """Notebook Step 1 layers as input: every combination equals the notebook's GeoTIFF cell for cell."""
        for name, rect in AREAS.items():
            for bmp in ALL:
                with self.subTest(area=name, bmp=bmp):
                    got, arr, _ = backend(rect, bmp, defaults(bmp), inputs="notebook")
                    nb = notebook_tif(bmp, arr["grid"], arr["inside"])
                    self.assertEqual(int((got ^ nb).sum()), 0)

    def test_test_areas_are_meaningful(self):
        for bmp in ALL:
            with self.subTest(bmp=bmp):
                total = 0
                for rect in AREAS.values():
                    _, arr = s1_run(rect)
                    total += int(notebook_tif(bmp, arr["grid"], arr["inside"]).sum())
                self.assertGreater(total, 0)

    def test_production_differences_come_from_step1_layers(self):
        """Dashboard Step 1 layers as input: differences only where its pervious layer (or, for site BMPs,
        riparian layer) differs from the notebook's."""
        for name, rect in AREAS.items():
            for bmp in ALL:
                with self.subTest(area=name, bmp=bmp):
                    spec = step2.BMPS[bmp]
                    got, arr, _ = backend(rect, bmp, defaults(bmp))
                    g, inside = arr["grid"], arr["inside"]
                    nb = notebook_tif(bmp, g, inside)
                    diff = got ^ nb
                    if not spec["step1"]:
                        self.assertEqual(int(diff.sum()), 0)  # at source: no Step 1, must be identical
                        continue
                    explained = (arr["arrays"]["pervious"].astype(bool) ^ nb_pervious(g).astype(bool)) & inside
                    if "riparian" in spec["step1"]:
                        E, rip_app = step2.riparian_for(rect, S1, step2.Aoi(*rect), 1.0, lambda: None)
                        _, rip_nb = nb_riparian(rect, 1.0)
                        self.assertEqual(int((rip_app ^ rip_nb).sum()), 0, "riparian layers differ")
                    self.assertFalse((diff & ~explained).any())

    def test_pervious_differences_are_the_documented_step1_fixes(self):
        """Every cell where the dashboard's residual pervious differs from the notebook's is explained by
        Step 1 fix 1 (missing land cover is not pervious) or fix 2 (missing canopy is not a tree)."""
        for name, rect in AREAS.items():
            with self.subTest(area=name):
                res = step1.compute(step1.Aoi(*rect), S1)
                g, inside, q = res["grid"], res["inside"], res["quality"]
                nb_perv = nb_pervious(g) == 1
                nb_tree = read_window(os.path.join(NB1, "trees_forests.tif"), g.window, False) == 1
                app_only = (res["arrays"]["pervious"] == 1) & ~nb_perv & inside
                nb_only = nb_perv & (res["arrays"]["pervious"] == 0) & inside
                self.assertFalse((app_only & ~(q["canopy_missing"] & nb_tree)).any())
                self.assertFalse((nb_only & ~q["landcover_missing"]).any())

    def test_at_source_equals_source_raster(self):
        for bmp in ("02_roof_green_roof", "04_roof_rainwater_harvesting", "08_parking_pervious_pavement"):
            with self.subTest(bmp=bmp):
                got, arr, _ = backend(URBAN, bmp, defaults(bmp))
                src = read_window(os.path.join(INPUTS, step2.BMPS[bmp]["source_file"]), arr["grid"].window, False) == 1
                self.assertTrue(np.array_equal(got, src & arr["inside"]))


# ================================================================ changed settings vs the notebook-rule oracle
@unittest.skipUnless(have_notebook_outputs(), "local notebook outputs not found")
class ChangedSettings(unittest.TestCase):
    """Changed thresholds for each rule family, against the notebook's expressions on the notebook's own
    WhiteboxTools distances (notebook Step 1 inputs on both sides)."""

    CASES = [
        (ROOF, URBAN, dict(dist_min_ft=20.0, dist_max_ft=60.0, slope_max_pct=3.0, gw_min_ft=3.0)),
        (PARK, URBAN, dict(dist_min_ft=0.0, dist_max_ft=40.0, slope_max_pct=2.5, gw_min_ft=1.5)),
        (PARK, COAST, dict(dist_min_ft=16.0, dist_max_ft=33.0, slope_max_pct=8.0, gw_min_ft=2.0)),
        (ROOF, FEMA_A, dict(dist_min_ft=10.0, dist_max_ft=50.0, slope_max_pct=5.0, gw_min_ft=4.0)),
        ("01_roof_bioswale", DRAIN, dict(dist_min_ft=5.0, dist_max_ft=45.0, slope_max_pct=4.0, gw_min_ft=1.0)),
        ("05_roof_trees", URBAN, dict(dist_min_ft=20.0, dist_max_ft=60.0)),
        ("06_parking_infiltration_trench", URBAN, dict(dist_min_ft=2.0, dist_max_ft=45.0, slope_max_pct=3.0, gw_min_ft=3.0)),
        ("07_parking_bioswale", COAST, dict(dist_min_ft=0.0, dist_max_ft=30.0, slope_max_pct=6.0, gw_min_ft=2.5)),
        ("10_parking_trees", DRAIN, dict(dist_max_ft=40.0, slope_max_pct=2.0)),
        ("11_site_bioswale", FEMA_A, dict(dist_min_ft=60.0, slope_max_pct=3.0, gw_min_ft=3.0, rip_min_ft=30.0)),
        ("12_site_constructed_wetland", COAST, dict(dist_min_ft=40.0, slope_max_pct=10.0, gw_min_ft=5.0, rip_min_ft=20.0)),
        ("13_site_dry_pond", URBAN, dict(dist_min_ft=55.0, slope_max_pct=12.0, gw_min_ft=3.5, rip_min_ft=17.0)),
        ("14_site_infiltration_basin", DRAIN, dict(dist_min_ft=45.0, slope_max_pct=4.0, gw_min_ft=4.5, rip_min_ft=35.0)),
        ("15_site_trees", FEMA_A, dict(dist_min_ft=33.0, slope_max_pct=10.0, rip_min_ft=40.0)),
        ("16_site_wet_pond", FEMA_A, dict(dist_min_ft=60.0, slope_max_pct=8.0, gw_min_ft=3.0, rip_min_ft=50.0)),
    ]

    def test_changed_settings_match_notebook_rule(self):
        for bmp, rect, values in self.CASES:
            with self.subTest(bmp=bmp, settings=values):
                s = step2.Step2Settings(**values)
                got, arr, _ = backend(rect, bmp, s, inputs="notebook")
                ref, _ = oracle(bmp, s, arr["grid"], nb_pervious(arr["grid"]))
                ref &= arr["inside"]
                base, _, _ = backend(rect, bmp, defaults(bmp), inputs="notebook")
                self.assertNotEqual(int(got.sum()), int(base.sum()), "the changed settings had no effect here")
                self.assertEqual(int((got ^ ref).sum()), 0)

    def test_larger_thresholds_differences_come_from_whitebox_distances(self):
        """Larger thresholds, every family with a distance. Every cell where the result then differs from the
        notebook rule must be one where a WhiteboxTools distance differs from the exact distance and the two
        fall on different sides of that threshold (investigated cell by cell, not assumed)."""
        cases = [(ROOF, URBAN, dict(dist_min_ft=10.0, dist_max_ft=150.0, slope_max_pct=5.0, gw_min_ft=2.0)),
                 ("05_roof_trees", COAST, dict(dist_min_ft=70.0, dist_max_ft=200.0)),
                 ("10_parking_trees", DRAIN, dict(dist_max_ft=150.0, slope_max_pct=5.0)),
                 ("15_site_trees", FEMA_A, dict(dist_min_ft=150.0, slope_max_pct=15.0, rip_min_ft=120.0)),
                 ("11_site_bioswale", URBAN, dict(dist_min_ft=100.0, slope_max_pct=5.0, gw_min_ft=2.0, rip_min_ft=90.0))]
        total = 0
        for bmp, rect, values in cases:
            with self.subTest(bmp=bmp):
                s = step2.Step2Settings(**values)
                spec = step2.BMPS[bmp]
                got, arr, out = backend(rect, bmp, s, inputs="notebook")
                g = arr["grid"]
                ref, wbt = oracle(bmp, s, g, nb_pervious(g))
                ref &= arr["inside"]
                diff = got ^ ref
                total += int(diff.sum())
                aoi = step2.Aoi(*rect)
                reach = max(v for k, v in values.items() if k in ("dist_min_ft", "dist_max_ft"))
                exact, _ = step2.source_distance(spec["source_file"], g, aoi.geom_src.bounds, reach)
                explained = np.zeros(g.shape, dtype=bool)
                for t in (values.get("dist_min_ft"), values.get("dist_max_ft")):
                    if t is not None:
                        explained |= (np.abs(wbt - exact) > 0.01) & ((wbt > t) != (exact > t))
                if "rip_min_ft" in values:
                    E, rip = nb_riparian(rect, s.rip_min_ft)
                    rip_exact, _ = step2.riparian_distance(E, rip, g, s.rip_min_ft)
                    rip_wbt = read_window(os.path.join(NB2, "Distance_Rasters", "riparian_dist_aligned.tif"), g.window)
                    explained |= (np.abs(rip_wbt - rip_exact) > 0.01) & ((rip_wbt >= s.rip_min_ft) != (rip_exact >= s.rip_min_ft))
                    self.assertFalse((rip_wbt + 0.01 < rip_exact)[rip_exact < s.rip_min_ft].any())
                self.assertFalse((diff & ~explained).any())
                self.assertFalse((wbt + 0.01 < exact)[np.isfinite(wbt) & (exact < reach)].any(),
                                 "WhiteboxTools reported a smaller distance than the exact one")
        print(f"\n  [info] larger thresholds: {total} cells differ from the notebook rule, all explained by "
              "WhiteboxTools distances", end="")


# ================================================================ site BMPs: riparian setback and distances
class SiteRules(unittest.TestCase):
    # Inside FEMA_A; riparian areas just outside remove edge cells. Found by searching small squares in FEMA_A with
    # the current (reference-matching) inputs; the previous square (-81.824, 26.456, ...) no longer has such a cell.
    EDGE = (-81.820, 26.458, -81.816, 26.462)

    def test_riparian_window_equals_step1_inside_the_selection(self):
        for rect in (FEMA_A, COAST):
            _, arr = s1_run(rect)
            E, rip = step2.riparian_for(rect, S1, step2.Aoi(*rect), 60.0, lambda: None)
            rs, cs = E.sub(arr["grid"])
            inside = arr["inside"]
            self.assertTrue(np.array_equal(rip[rs, cs].astype(bool) & inside,
                                           arr["arrays"]["riparian"].astype(bool) & inside))

    def test_setback_removes_exactly_cells_near_riparian_areas(self):
        """Whatever the count (the default 1 ft removes none with the current data, an observation only),
        the cells removed are exactly the candidates closer than the setback to a riparian cell."""
        for setback in (1.0, 40.0):
            s = step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=15.0, rip_min_ft=setback)
            got, arr, out = backend(FEMA_A, "15_site_trees", s)
            before = out["steps"][-2][2]
            E, rip = step2.riparian_for(FEMA_A, S1, step2.Aoi(*FEMA_A), setback, lambda: None)
            rs, cs = E.sub(arr["grid"])
            near = distance_transform_edt(rip == 0, sampling=arr["grid"].cell)[rs, cs] < setback
            self.assertTrue(np.array_equal(before & ~got, before & near))
            print(f"\n  [info] site trees, FEMA_A, setback {setback:g} ft removed {int((before & ~got).sum())} cells", end="")

    def test_riparian_outside_the_selection_counts(self):
        s = step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=15.0, rip_min_ft=40.0)
        got_small, arr_s, out = backend(self.EDGE, "15_site_trees", s)
        got_big, arr_b, _ = backend(FEMA_A, "15_site_trees", s)
        rs, cs = arr_b["grid"].sub(arr_s["grid"])
        both = arr_s["inside"] & arr_b["inside"][rs, cs]
        self.assertTrue((got_small == got_big[rs, cs])[both].all())
        # With riparian cells inside the selection only, some edge cells would pass wrongly.
        g = arr_s["grid"]
        E, rip = step2.riparian_for(self.EDGE, S1, step2.Aoi(*self.EDGE), 40.0, lambda: None)
        rs2, cs2 = E.sub(g)
        rip_in = rip[rs2, cs2] & arr_s["inside"]
        d_in = distance_transform_edt(rip_in == 0, sampling=g.cell) if rip_in.any() else np.full(g.shape, np.inf)
        candidates = out["steps"][-2][2]
        self.assertGreater(int((candidates & (d_in >= 40.0) & ~got_small).sum()), 0,
                           "test area has no cells affected by riparian areas outside it")

    def test_larger_riparian_buffer_moves_the_setback(self):
        s = step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=15.0, rip_min_ft=1.0)
        base, _, _ = backend(FEMA_A, "15_site_trees", s)
        wide, _, _ = backend(FEMA_A, "15_site_trees", s, s1=step1.Step1Settings(riparian_buffer_ft=300.0))
        self.assertLess(int(wide.sum()), int(base.sum()))
        self.assertFalse((wide & ~base).any())

    def test_no_source_within_reach_passes_min_and_fails_max(self):
        """Valid background without any source in the window: '> min' passes, '< max' fails; NoData stays NaN."""
        g = step1.make_grid(step2.Aoi(*DRAIN).geom_src.bounds)
        orig = step2._open_on_grid
        try:
            def fake(name, grid):
                a = np.zeros(grid.shape, dtype=np.uint8)
                a[:, : grid.shape[1] // 4] = 3  # NoData strip
                return a, 3.0
            step2._open_on_grid = fake
            d, info = step2.source_distance("Imp_combined.tif", g, g.bounds(), 50.0)
        finally:
            step2._open_on_grid = orig
        self.assertTrue(info["no_source_in_window"])
        finite = np.isfinite(d)
        self.assertTrue(finite.any() and (~finite).any())
        self.assertTrue((d[finite] > 50.0).all())
        ones = np.ones(g.shape, dtype=np.float32)
        x = {"dist": d, "slope": ones, "gw": ones * 5, "perv": ones, "rip": ones * 1e4}
        site = step2.site_bioswale(x, step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=5.0, gw_min_ft=2.0, rip_min_ft=1.0))
        self.assertTrue(np.array_equal(site, finite))
        roof = step2.roof_bioswale_or_bioretention(x, defaults(ROOF))
        self.assertFalse(roof.any())


# ================================================================ rules, operators and missing data
class Rules(unittest.TestCase):
    nan = np.nan

    def check(self, fn, s, rows, keys):
        arrs = {k: np.array([r[i] for r in rows], dtype=np.float32) for i, k in enumerate(keys)}
        self.assertEqual(fn(arrs, s).tolist(), [r[-1] for r in rows])

    def test_bioretention_family(self):
        s = step2.Step2Settings(dist_min_ft=10.0, dist_max_ft=50.0, slope_max_pct=5.0, gw_min_ft=2.0)
        nan = self.nan
        rows = [(20, 1, 3, 1, True), (10, 1, 3, 1, False), (50, 1, 3, 1, False), (49.9, 1, 3, 1, True),
                (20, 5, 3, 1, False), (20, 1, 2, 1, True), (20, 1, 1.99, 1, False), (20, 1, nan, 1, True),
                (20, nan, 3, 1, False), (nan, 1, 3, 1, False), (20, 1, 3, nan, False)]
        for fn in (step2.roof_bioswale_or_bioretention, step2.parking_infiltration_trench,
                   step2.parking_bioswale_or_bioretention):
            self.check(fn, s, rows, ("dist", "slope", "gw", "perv"))

    def test_trees_families(self):
        nan = self.nan
        s = step2.Step2Settings(dist_min_ft=10.0, dist_max_ft=50.0)
        # roof_trees ignores slope and groundwater entirely (even missing slope).
        self.check(step2.roof_trees, s, [(20, nan, nan, 1, True), (10, 1, 1, 1, False), (50, 1, 1, 1, False),
                                         (20, 99, 0, 1, True), (20, 1, 1, nan, False), (nan, 1, 1, 1, False)],
                   ("dist", "slope", "gw", "perv"))
        s = step2.Step2Settings(dist_max_ft=50.0, slope_max_pct=5.0)
        # parking_trees: no minimum distance, no groundwater, but slope must be valid and below the limit.
        self.check(step2.parking_trees, s, [(0, 1, nan, 1, True), (50, 1, 1, 1, False), (20, 5, 1, 1, False),
                                            (20, nan, 1, 1, False), (20, 1, 0, 1, True)],
                   ("dist", "slope", "gw", "perv"))

    def test_site_families(self):
        nan = self.nan
        keys = ("dist", "slope", "gw", "perv", "rip")
        s = step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=15.0, gw_min_ft=4.0, rip_min_ft=1.0)
        rows = [(60, 1, 5, 1, 2, True), (50, 1, 5, 1, 2, False), (60, 15, 5, 1, 2, False), (60, 1, 4, 1, 2, True),
                (60, 1, nan, 1, 2, True), (60, 1, 3.9, 1, 2, False), (60, 1, 5, 1, 1, True),
                (60, 1, 5, 1, 0.99, False), (60, 1, 5, 1, nan, False), (60, nan, 5, 1, 2, False)]
        for fn in (step2.site_bioswale, step2.site_constructed_wetland, step2.site_dry_pond,
                   step2.site_infiltration_basin, step2.site_wet_pond):
            self.check(fn, s, rows, keys)
        s = step2.Step2Settings(dist_min_ft=50.0, slope_max_pct=15.0, rip_min_ft=1.0)
        self.check(step2.site_trees, s, [(60, 1, nan, 1, 2, True), (60, 1, 0, 1, 2, True), (40, 1, 9, 1, 2, False)],
                   keys)

    def test_at_source(self):
        nan = self.nan
        self.check(step2.at_source, step2.Step2Settings(), [(1, True), (0, False), (nan, False)], ("src",))

    def test_inputs_used_per_family(self):
        expect = {"02_roof_green_roof": ["src"], "05_roof_trees": ["dist", "perv"],
                  "10_parking_trees": ["dist", "perv", "slope"], "15_site_trees": ["dist", "perv", "rip", "slope"],
                  "06_parking_infiltration_trench": ["dist", "gw", "perv", "slope"],
                  "11_site_bioswale": ["dist", "gw", "perv", "rip", "slope"]}
        for bmp, uses in expect.items():
            self.assertEqual(step2.BMPS[bmp]["uses"], uses, bmp)
        self.assertEqual(step2.BMPS["02_roof_green_roof"]["step1"], [])
        self.assertEqual(step2.BMPS["05_roof_trees"]["step1"], ["pervious"])
        self.assertEqual(step2.BMPS["15_site_trees"]["step1"], ["pervious", "riparian"])

    def test_float32_comparison_as_in_notebook(self):
        s = step2.Step2Settings(dist_min_ft=0.0, dist_max_ft=16.404167, slope_max_pct=5.0, gw_min_ft=0.0)
        one_cell = np.array([16.404166666666665], dtype=np.float32)
        ones = np.ones(1, dtype=np.float32)
        self.assertEqual(bool(step2.bioretention_rule(one_cell, ones, ones, ones, s)[0]),
                         bool(one_cell[0] < np.float32(16.404167)))

    def test_nodata_is_never_a_source(self):
        """The source rasters store NoData as 3, a positive value; it must not count as a source."""
        g = step1.make_grid(step2.Aoi(*DRAIN).geom_src.bounds)
        seen = {}
        orig = step2._open_on_grid
        try:
            def fake(name, grid):
                a = np.zeros(grid.shape, dtype=np.uint8)
                a[:, : grid.shape[1] // 3] = 3
                a[grid.shape[0] // 2, (2 * grid.shape[1]) // 3] = 1
                seen["a"], seen["grid"] = a, grid
                return a, 3.0
            step2._open_on_grid = fake
            d, _ = step2.source_distance("buildings.tif", g, g.bounds(), 50.0)
        finally:
            step2._open_on_grid = orig
        a, ctx = seen["a"], seen["grid"]
        rs, cs = ctx.sub(g)
        expected = (distance_transform_edt(a != 1, sampling=g.cell)[rs, cs]).astype(np.float32)
        nod = (a == 3)[rs, cs]
        self.assertTrue(np.isnan(d[nod]).all())
        self.assertTrue(np.array_equal(d[~nod], expected[~nod]))

    def test_inputs_on_another_grid_are_refused(self):
        g = step1.make_grid(step2.Aoi(*DRAIN).geom_src.bounds)
        with self.assertRaises(step2.DataError):
            step2._open_on_grid("landcover_NAIP_Coded1.tif", g)  # 6.6 ft cells, not the DEM grid
        with self.assertRaises(step2.DataError):
            step2._open_on_grid("does_not_exist.tif", g)


class Edges(unittest.TestCase):
    def test_results_do_not_depend_on_selection_size(self):
        """A small selection inside URBAN agrees with URBAN on shared cells, for one BMP per family."""
        small = (-81.792, 26.428, -81.786, 26.434)
        for bmp in ("02_roof_green_roof", ROOF, "05_roof_trees", "10_parking_trees", "06_parking_infiltration_trench",
                    "11_site_bioswale", "15_site_trees"):
            with self.subTest(bmp=bmp):
                s = defaults(bmp)
                a_small, arr_s, _ = backend(small, bmp, s)
                a_big, arr_b, _ = backend(URBAN, bmp, s)
                rs, cs = arr_b["grid"].sub(arr_s["grid"])
                both = arr_s["inside"] & arr_b["inside"][rs, cs]
                self.assertTrue((a_small == a_big[rs, cs])[both].all())

    def test_sources_outside_the_selection_count(self):
        small = (-81.792, 26.428, -81.786, 26.434)
        for bmp in (ROOF, PARK, "11_site_bioswale"):
            with self.subTest(bmp=bmp):
                s = defaults(bmp)
                spec = step2.BMPS[bmp]
                _, arr_s, _ = backend(small, bmp, s)
                g = arr_s["grid"]
                reach = max(v for k, v in s.as_dict().items() if k in ("dist_min_ft", "dist_max_ft"))
                src = read_window(os.path.join(INPUTS, spec["source_file"]), g.window, False) == 1
                no_margin = distance_transform_edt(~src, sampling=g.cell).astype(np.float32)
                exact, _ = step2.source_distance(spec["source_file"], g, step2.Aoi(*small).geom_src.bounds, reach)
                changed = arr_s["inside"] & (np.minimum(no_margin, exact) < reach + 30) & (np.abs(no_margin - exact) > 0.01)
                self.assertGreater(int(changed.sum()), 0, "no edge cells influenced by sources outside")
                if have_notebook_outputs():
                    got, _, _ = backend(small, bmp, s, inputs="notebook")
                    self.assertEqual(int((got ^ notebook_tif(bmp, g, arr_s["inside"])).sum()), 0)

    def test_margin_covers_the_largest_threshold(self):
        g = step1.make_grid(step2.Aoi(*DRAIN).geom_src.bounds)
        _, info = step2.source_distance("buildings.tif", g, step2.Aoi(*DRAIN).geom_src.bounds, 333.0)
        self.assertGreaterEqual(info["margin_cells"] * g.cell, 333.0 + g.cell)


# ================================================================ settings and references
class Settings(unittest.TestCase):
    def notebook_source(self):
        if not os.path.isfile(NB2_SOURCE):
            self.skipTest("notebook source not found")
        nb = json.load(open(NB2_SOURCE))
        return "\n".join("".join(c["source"]) for c in nb["cells"] if c["cell_type"] == "code")

    def test_defaults_are_the_notebook_values(self):
        src = self.notebook_source()
        for bmp, spec in step2.BMPS.items():
            for key, var in spec["notebook"].items():
                m = re.search(r"^" + var + r"\s*=\s*([0-9.]+)", src, re.M)
                self.assertIsNotNone(m, var)
                self.assertEqual(float(m.group(1)), spec["defaults"][key], (bmp, var))
            self.assertEqual(set(spec["notebook"]), set(spec["defaults"]), bmp)

    def test_file_to_function_mapping_is_the_notebook_one(self):
        src = self.notebook_source()
        jobs = dict(re.findall(r'\("(\d\d_[a-z_]+)\.tif",\s*([a-z_]+)\)', src))
        self.assertEqual(len(jobs), 16)
        for bmp, spec in step2.BMPS.items():
            self.assertEqual(jobs[bmp], spec["notebook_rule"], bmp)
            self.assertIn("def " + spec["notebook_rule"], src)

    def test_frontend_matches_backend(self):
        js = open(os.path.join(os.path.dirname(__file__), "..", "frontend", "js", "bmp-criteria.js")).read()
        names = {"dist_min_ft": "dist_min", "dist_max_ft": "dist_max", "slope_max_pct": "slope_max",
                 "gw_min_ft": "gw_min", "rip_min_ft": "rip_min"}
        for bmp, spec in step2.BMPS.items():
            with self.subTest(bmp=bmp):
                block = re.search(r'\{ id: "' + bmp + r'".*?screens: \[.*?\] \}', js, re.S).group(0)
                self.assertIn("runnable: true", block)
                m = re.search(r'step1: \[([^\]]*)\]', block)
                self.assertIsNotNone(m)
                self.assertEqual(re.findall(r'"(\w+)"', m.group(1)), spec["step1"])
                found = dict((js_name, (float(v), var)) for js_name, v, var in
                             re.findall(r'p\("(\w+)", "[^"]+", ([0-9.]+), "(\w+)"\)', block))
                self.assertEqual(set(found), {names[k] for k in spec["defaults"]})
                for key, val in spec["defaults"].items():
                    self.assertEqual(found[names[key]], (val, spec["notebook"][key]))

    def test_invalid_rejected(self):
        d = step2.BMPS[ROOF]["defaults"]
        for body, word in (({"dist_min_ft": -1}, "0 or more"), ({"dist_max_ft": "x"}, "number"),
                           ({"dist_min_ft": 50, "dist_max_ft": 50}, "less than"),
                           ({"dist_max_ft": 1000.5}, "processing limit"), ({"slope_max_pct": True}, "number"),
                           ({"bogus": 1}, "Unknown"), ({"gw_min_ft": float("nan")}, "finite"),
                           ({"rip_min_ft": 5}, "does not apply")):
            with self.subTest(body=body):
                with self.assertRaises(step2.SelectionError) as cm:
                    step2.Step2Settings.parse(body, d)
                self.assertIn(word, str(cm.exception))
        with self.assertRaises(step2.SelectionError):
            step2.Step2Settings.parse({"gw_min_ft": 2}, step2.BMPS["05_roof_trees"]["defaults"])
        with self.assertRaises(step2.SelectionError):
            step2.Step2Settings.parse({"dist_min_ft": 1}, step2.BMPS["10_parking_trees"]["defaults"])
        with self.assertRaises(step2.SelectionError):
            step2.Step2Settings.parse({"slope_max_pct": 1}, step2.BMPS["02_roof_green_roof"]["defaults"])
        with self.assertRaises(step2.SelectionError) as cm:
            step2.Step2Settings.parse({"rip_min_ft": 1001}, step2.BMPS["15_site_trees"]["defaults"])
        self.assertIn("processing limit", str(cm.exception))
        with self.assertRaises(step2.SelectionError):
            step2.parse_bmp("99_unknown")


class Step1Link(unittest.TestCase):
    def test_run_needs_the_matching_step1_run(self):
        res, _ = s1_run(DRAIN)
        other = step1.Step1Settings(riparian_buffer_ft=150.0)
        for bmp in (ROOF, "05_roof_trees", "15_site_trees"):
            with self.subTest(bmp=bmp):
                with self.assertRaises(step2.Step1Mismatch):
                    step2.run(*DRAIN, bmp, defaults(bmp), other, res["run_id"])
                with self.assertRaises(step2.Step1Mismatch):
                    step2.run(*FEMA_A, bmp, defaults(bmp), S1, res["run_id"])
                with self.assertRaises(step2.Step1Mismatch):
                    step2.run(*DRAIN, bmp, defaults(bmp), None, None)
                out = step2.run(*DRAIN, bmp, defaults(bmp), S1, res["run_id"])
                self.assertEqual(out["step1"]["run_id"], res["run_id"])
                got, _, _ = backend(DRAIN, bmp, defaults(bmp))
                self.assertEqual(out["feasible"]["cells"], int(got.sum()))
                self.assertEqual(out["breakdown"][-1]["cells"], out["feasible"]["cells"])

    def test_at_source_needs_no_step1(self):
        out = step2.run(*DRAIN, "08_parking_pervious_pavement", step2.Step2Settings(), None, None)
        self.assertIsNone(out["step1"])
        self.assertEqual(out["settings"], {})
        got, _, _ = backend(DRAIN, "08_parking_pervious_pavement", step2.Step2Settings())
        self.assertEqual(out["feasible"]["cells"], int(got.sum()))
        # A Step 1 run id, even a wrong one, is ignored and does not change the result.
        again = step2.run(*DRAIN, "08_parking_pervious_pavement", step2.Step2Settings(),
                          step1.Step1Settings(riparian_buffer_ft=999.0), "bogus")
        self.assertEqual(again["feasible"]["cells"], out["feasible"]["cells"])

    def test_step1_recomputed_when_no_longer_in_memory(self):
        res, _ = s1_run(FEMA_A)
        first = step2.run(*FEMA_A, PARK, defaults(PARK), S1, res["run_id"])
        step1._arrays.clear()
        step2._cache.clear()
        again = step2.run(*FEMA_A, PARK, defaults(PARK), S1, res["run_id"])
        self.assertFalse(again["step1"]["reused_from_memory"])
        self.assertEqual(again["feasible"]["cells"], first["feasible"]["cells"])

    def test_step1_settings_flow_into_the_result(self):
        """A larger riparian buffer shrinks residual pervious areas, so feasibility can only shrink."""
        wide = step1.Step1Settings(riparian_buffer_ft=400.0)
        for bmp in (PARK, "05_roof_trees"):
            base, _, _ = backend(FEMA_A, bmp, defaults(bmp))
            narrow, _, _ = backend(FEMA_A, bmp, defaults(bmp), s1=wide)
            self.assertLess(int(narrow.sum()), int(base.sum()))
            self.assertFalse((narrow & ~base).any())


class Supersede(unittest.TestCase):
    def test_cancel_stops_a_running_request(self):
        big = (-81.85, 26.45, -81.72, 26.57)
        s1 = step1.Step1Settings(drainage_buffer_ft=111.0)
        box = {}
        step1._arrays.clear()

        token = "supersede-test-token-2"
        rid = "x-" + step1.run_hash(step1.run_key(*big, s1))  # Step 1 not in memory: recomputed inside Step 2
        runs.SESSIONS.register_step1(runs.DIRECT, rid)         # as if this session had run Step 1

        def go():
            try:
                box["r"] = step2.run(*big, PARK, defaults(PARK), s1, rid, runs.DIRECT, token)
            except Exception as exc:  # noqa: BLE001
                box["e"] = exc

        t = threading.Thread(target=go)
        t.start()
        time.sleep(0.5)
        self.assertTrue(step2.cancel(runs.DIRECT, token))
        t.join(180)
        self.assertIsInstance(box.get("e"), step2.Superseded)


# ================================================================ API (route handlers called directly)
API_SESSION = str(uuid.uuid4())


def call(handler, body, session=API_SESSION, token=True):
    """Call a route handler as the browser would: session header and (for runs) a fresh run token."""
    if token and isinstance(body, dict) and "run_token" not in body:
        body = {**body, "run_token": uuid.uuid4().hex}
    payload = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    headers = [(b"content-type", b"application/json")]
    if session is not None:
        headers.append((b"x-gi-session", session.encode()))
    scope = {"type": "http", "method": "POST", "path": "/", "headers": headers, "query_string": b""}
    resp = asyncio.run(handler(Request(scope, receive)))
    return resp.status_code, json.loads(resp.body)


class Api(unittest.TestCase):
    def base(self, bmp):
        """A Step 2 request body whose Step 1 run was issued to API_SESSION through the Step 1 endpoint."""
        w, s, e, n = DRAIN
        code, res = call(app_module.step1_run_api, {"west": w, "south": s, "east": e, "north": n})
        self.assertEqual(code, 200, res)
        return {"west": w, "south": s, "east": e, "north": n, "bmp": bmp,
                "step1": {"run_id": res["run_id"], "settings": {}}}

    def test_settings_shown_equal_settings_sent_and_used(self):
        """For every combination: edited values are echoed exactly, only applicable settings appear, and the
        result changes when a value changes (so the backend used them)."""
        for bmp, spec in step2.BMPS.items():
            with self.subTest(bmp=bmp):
                edited = {k: (v + 7.0 if k in ("dist_min_ft", "dist_max_ft", "rip_min_ft") else v + 1.0)
                          for k, v in spec["defaults"].items()}
                if "dist_min_ft" in edited and "dist_max_ft" in edited:
                    edited["dist_max_ft"] += 10.0
                code, body = call(app_module.step2_run_api, {**self.base(bmp), "settings": edited})
                self.assertEqual(code, 200, body)
                self.assertEqual(body["settings"], edited)
                self.assertEqual(body["defaults"], spec["defaults"])
                code, dflt = call(app_module.step2_run_api, {**self.base(bmp), "settings": spec["defaults"]})
                self.assertEqual(dflt["settings"], spec["defaults"])
                if spec["defaults"]:
                    self.assertNotEqual(body["run_id"][-8:], dflt["run_id"][-8:])

    def test_run_and_errors(self):
        code, body = call(app_module.step2_run_api, {**self.base(PARK), "settings": {"slope_max_pct": 4}})
        self.assertEqual(code, 200, body)
        self.assertEqual(body["settings"]["slope_max_pct"], 4.0)
        self.assertEqual(body["settings"]["dist_min_ft"], 1.0)
        self.assertTrue(body["feasible"]["image"].startswith("data:image/png;base64,"))
        self.assertEqual([b["id"] for b in body["breakdown"]], ["pervious", "distance", "slope", "groundwater"])
        code, body = call(app_module.step2_run_api, {**self.base(PARK), "step1": {
            "run_id": self.base(PARK)["step1"]["run_id"], "settings": {"steep_slope_threshold_pct": 30}}})
        self.assertEqual(code, 409)
        self.assertTrue(body.get("step1_outdated"))
        code, body = call(app_module.step2_run_api, {**self.base("15_site_trees"), "step1": None})
        self.assertEqual(code, 409)
        code, body = call(app_module.step2_run_api, {**self.base("99_unknown")})
        self.assertEqual(code, 422)
        code, body = call(app_module.step2_run_api, {**self.base("05_roof_trees"), "settings": {"gw_min_ft": 2}})
        self.assertEqual(code, 422)
        self.assertIn("does not apply", body["error"])
        code, body = call(app_module.step2_run_api, {**self.base(PARK), "settings": {"dist_max_ft": 5000}})
        self.assertEqual(code, 422)
        self.assertIn("processing limit", body["error"])

    def test_at_source_without_step1(self):
        w, s, e, n = DRAIN
        code, body = call(app_module.step2_run_api, {"west": w, "south": s, "east": e, "north": n,
                                                     "bmp": "02_roof_green_roof"})
        self.assertEqual(code, 200, body)
        self.assertIsNone(body["step1"])
        self.assertEqual([b["id"] for b in body["breakdown"]], ["source"])

    def test_site_breakdown_and_setback(self):
        code, body = call(app_module.step2_run_api, {**self.base("12_site_constructed_wetland")})
        self.assertEqual(code, 200, body)
        self.assertEqual([b["id"] for b in body["breakdown"]], ["pervious", "distance", "slope", "groundwater", "setback"])
        self.assertIn("setback_removed", body["data_quality"])

    def test_empty_result_is_a_normal_answer(self):
        for bmp in (ROOF, "15_site_trees"):
            code, body = call(app_module.step2_run_api, {**self.base(bmp), "settings": {"slope_max_pct": 0}})
            self.assertEqual(code, 200, body)
            self.assertEqual(body["feasible"]["cells"], 0)


if __name__ == "__main__":
    unittest.main()
