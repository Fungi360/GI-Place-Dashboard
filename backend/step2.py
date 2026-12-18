"""PLACE Step 2, binary feasibility screening, for one selected area and one runoff-source/BMP combination.
All 16 combinations of the notebook are implemented.

Reference: GI_Dashboard/reference/Step2_Binary_Feasibility_Screening_Oct_27_2026.ipynb, sections 2-7
(thresholds, helpers, common rasters, source distances, BMP rules, feasible domains). The notebook is not
executed. Each rule function below carries the name of the notebook function it reproduces and uses the
same expressions.

How this differs from the notebook, and why:

  * Only the area of interest (AOI = selected rectangle ∩ study boundary) is computed, on the AOI's window
    of the DEM grid (the window Step 1 uses, so cells line up with Step 1 and with the notebook's GeoTIFFs).
  * Residual pervious and riparian areas come from the dashboard's Step 1 run for the same selection and
    settings (never from countywide files). The dashboard's Step 1 differs from the notebook's Step 1 in two
    documented cells types (missing land cover, missing canopy; see step1.py).
  * Distances (to buildings, parking/roads, all impervious surfaces, riparian areas) are exact Euclidean
    distances between cell centres (scipy distance_transform_edt) on a window that extends beyond the AOI by
    more than the largest distance threshold, so sources outside the selection count. The notebook uses
    WhiteboxTools EuclideanDistance on the whole grid. In samples of the notebook's own output the two agreed
    for every cell closer than about 67 ft, and WhiteboxTools sometimes reported larger distances beyond that.
    That is sampled evidence, not a guaranteed cut-off; see README.
  * Where the window holds no source at all, the true distance exceeds the window margin, so it is larger
    than every threshold in use. Such cells get an internal placeholder just above the margin: it gives the
    same screening decision as the true distance ("> min" passes, "< max" fails) and is never reported as a
    measured distance. Cells that are NoData in the source raster (outside the boundary) stay NaN (invalid),
    as in the notebook.
  * Distance thresholds and the riparian setback are capped at MAX_DISTANCE_FT, a processing limit of this
    prototype.

Everything else follows the notebook: the same inputs; thresholds in feet and percent; strict ">" and "<"
for distance and slope, ">=" for groundwater and the riparian setback; groundwater NoData passes; float32
values with NoData as NaN (what the notebook's warp_to_ref produces), compared the same way.
Inputs are opened read-only. Results are written only to config.RESULTS_DIR.
"""
from __future__ import annotations

import hashlib
import json
import math
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime

import numpy as np
import rasterio
from rasterio.enums import Resampling
from rasterio.transform import from_bounds
from rasterio.warp import reproject
from scipy.ndimage import distance_transform_edt

from . import config, runs, step1
from .gis import DataError, SelectionError, get_boundary
from .layers import WEB_MERCATOR, Aoi, _aoi_mask_merc, _output_shape

FILES = {"slope": "Slope.tif", "groundwater": "Water_Depth_SAS.tif"}

# Processing limit of this prototype, not a documented value: the distance windows grow with it.
MAX_DISTANCE_FT = 1000.0

# Setting kinds. Operators are the notebook's comparison operators.
SETTINGS = {
    "dist_min_ft": {"label": "Distance from source, min", "unit": "ft", "op": ">", "distance": True},
    "dist_max_ft": {"label": "Distance from source, max", "unit": "ft", "op": "<", "distance": True},
    "slope_max_pct": {"label": "Slope, max", "unit": "%", "op": "<", "distance": False},
    "gw_min_ft": {"label": "Groundwater depth, min", "unit": "ft", "op": "≥", "distance": False},
    "rip_min_ft": {"label": "Riparian setback, min", "unit": "ft", "op": "≥", "distance": True},
}

FEASIBLE_RGBA = (255, 140, 0, 0.85)  # display colour only (not used by any Step 1 layer)

SOURCES = {
    "roof": {"name": "Roof", "file": "buildings.tif", "label": "building"},
    "parking": {"name": "Parking/road", "file": "Imp_Praking_Roads.tif", "label": "parking lot or road"},
    "site": {"name": "Pervious surfaces on site", "file": "Imp_combined.tif",
             "label": "impervious surface (building, parking lot or road)"},
}


# ---------------------------------------------------------------- the notebook rules (section 6)
def valid(*arrays):
    """Notebook valid(): every array finite."""
    mask = np.ones(arrays[0].shape, dtype=bool)
    for a in arrays:
        mask &= np.isfinite(a)
    return mask


def gw_ok(gw, minimum):
    """Notebook GW_OK_*: groundwater NoData passes; otherwise depth >= minimum."""
    return ~np.isfinite(gw) | (gw >= minimum)


def apply_riparian_setback(mask, rip, s):
    """Notebook apply_riparian_setback: mask & isfinite(riparian_distance) & (riparian_distance >= setback)."""
    return mask & np.isfinite(rip) & (rip >= s.rip_min_ft)


def at_source(x, s):
    """at_source_buildings / at_source_parking: valid(source) & (source != 0)."""
    return valid(x["src"]) & (x["src"] != 0)


def roof_bioswale_or_bioretention(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    return (v & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (slope < s.slope_max_pct)
            & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1))


def roof_trees(x, s):
    d, perv = x["dist"], x["perv"]
    v = valid(d, perv)
    return v & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (perv == 1)


def parking_infiltration_trench(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    return (v & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (slope < s.slope_max_pct)
            & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1))


def parking_bioswale_or_bioretention(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    return (v & (d > s.dist_min_ft) & (d < s.dist_max_ft) & (slope < s.slope_max_pct)
            & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1))


def parking_trees(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    return v & (d < s.dist_max_ft) & (slope < s.slope_max_pct) & (perv == 1)


def site_bioswale(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    mask = v & (d > s.dist_min_ft) & (slope < s.slope_max_pct) & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1)
    return apply_riparian_setback(mask, x["rip"], s)


def site_constructed_wetland(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    mask = v & (d > s.dist_min_ft) & (slope < s.slope_max_pct) & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1)
    return apply_riparian_setback(mask, x["rip"], s)


site_dry_pond = site_constructed_wetland  # notebook: def site_dry_pond(): return site_constructed_wetland()


def site_infiltration_basin(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    mask = v & (d > s.dist_min_ft) & (slope < s.slope_max_pct) & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1)
    return apply_riparian_setback(mask, x["rip"], s)


def site_trees(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    mask = v & (d > s.dist_min_ft) & (slope < s.slope_max_pct) & (perv == 1)
    return apply_riparian_setback(mask, x["rip"], s)


def site_wet_pond(x, s):
    d, slope, perv = x["dist"], x["slope"], x["perv"]
    v = valid(d, slope, perv)
    mask = v & (d > s.dist_min_ft) & (slope < s.slope_max_pct) & gw_ok(x["gw"], s.gw_min_ft) & (perv == 1)
    return apply_riparian_setback(mask, x["rip"], s)


def bioretention_rule(dist, slope, gw, pervious, s):
    """Array form of roof/parking_bioswale_or_bioretention (kept for tests and readability)."""
    return roof_bioswale_or_bioretention({"dist": dist, "slope": slope, "gw": gw, "perv": pervious}, s)


# ---------------------------------------------------------------- the 16 combinations (sections 2 and 7)
def _bmp(source, name, rule, notebook_rule, notebook_file, defaults, notebook_vars, valid_inputs, notebook_ref, sponsor,
         same_rule=()):
    uses = set(valid_inputs)
    if "gw_min_ft" in defaults:
        uses.add("gw")
    if "rip_min_ft" in defaults:
        uses.add("rip")
    step1_needs = [n for n in ("pervious", "riparian") if {"pervious": "perv", "riparian": "rip"}[n] in uses]
    src = SOURCES[source]
    return {"name": name, "source": source, "source_name": src["name"], "source_file": src["file"],
            "source_label": src["label"], "rule": rule, "notebook_rule": notebook_rule,
            "notebook_file": notebook_file, "defaults": defaults, "notebook": notebook_vars,
            "valid_inputs": list(valid_inputs), "uses": sorted(uses), "step1": step1_needs,
            "countywide": {"notebook_reference": notebook_ref, "sponsor": sponsor}, "same_rule": list(same_rule)}


_ROOF = {"dist_min_ft": "ROOF_DIST_MIN_FT", "dist_max_ft": "ROOF_DIST_MAX_FT",
         "slope_max_pct": "ROOF_MAX_SLOPE_PCT", "gw_min_ft": "ROOF_MIN_GW_DEPTH_FT"}
_PARK = {"dist_min_ft": "PARK_DIST_MIN_FT", "dist_max_ft": "PARK_DIST_MAX_FT", "slope_max_pct": "PARK_MAX_SLOPE_PCT"}
_SITE = {"dist_min_ft": "SITE_DIST_MIN_FT", "rip_min_ft": "RIPARIAN_MIN_DIST_FT"}
_ROOF_BIO = dict(dist_min_ft=10.0, dist_max_ft=50.0, slope_max_pct=5.0, gw_min_ft=2.0)
_PARK_BIO = dict(dist_min_ft=1.0, dist_max_ft=50.0, slope_max_pct=5.0, gw_min_ft=2.0)
_DSP = ("dist", "slope", "perv")

# Countywide feasible cells, whole study area, NOTEBOOK rules (not dashboard production results, which add the two
# Step 1 NoData fixes and exact distances): notebook_reference = isolated notebook reproduction with the current
# reference-matching inputs (Step2_reference_verification_20261117, Nov 18 2026); sponsor = the sponsor's saved
# output of the Oct 27 Step 2 notebook.
BMPS = {
    "01_roof_bioswale": _bmp(
        "roof", "Bioswale", roof_bioswale_or_bioretention, "roof_bioswale_or_bioretention", "01_roof_bioswale.tif",
        _ROOF_BIO, _ROOF, _DSP, 812_406, 812_406, ["03_roof_bioretention_rain_garden"]),
    "02_roof_green_roof": _bmp(
        "roof", "Green roof", at_source, "at_source_buildings", "02_roof_green_roof.tif", {}, {}, ("src",),
        2_748_265, 2_748_265, ["04_roof_rainwater_harvesting"]),
    "03_roof_bioretention_rain_garden": _bmp(
        "roof", "Bioretention (rain garden)", roof_bioswale_or_bioretention, "roof_bioswale_or_bioretention",
        "03_roof_bioretention_rain_garden.tif", _ROOF_BIO, _ROOF, _DSP, 812_406, 812_406, ["01_roof_bioswale"]),
    "04_roof_rainwater_harvesting": _bmp(
        "roof", "Rainwater harvesting", at_source, "at_source_buildings", "04_roof_rainwater_harvesting.tif", {}, {},
        ("src",), 2_748_265, 2_748_265, ["02_roof_green_roof"]),
    "05_roof_trees": _bmp(
        "roof", "Trees", roof_trees, "roof_trees", "05_roof_trees.tif",
        dict(dist_min_ft=10.0, dist_max_ft=50.0), {k: _ROOF[k] for k in ("dist_min_ft", "dist_max_ft")},
        ("dist", "perv"), 1_395_064, 1_395_062),
    "06_parking_infiltration_trench": _bmp(
        "parking", "Infiltration trench", parking_infiltration_trench, "parking_infiltration_trench",
        "06_parking_infiltration_trench.tif", dict(dist_min_ft=1.0, dist_max_ft=50.0, slope_max_pct=5.0, gw_min_ft=4.0),
        {**_PARK, "gw_min_ft": "PARK_MIN_GW_TRENCH_FT"}, _DSP, 1_997_687, 1_997_683),
    "07_parking_bioswale": _bmp(
        "parking", "Bioswale", parking_bioswale_or_bioretention, "parking_bioswale_or_bioretention",
        "07_parking_bioswale.tif", _PARK_BIO, {**_PARK, "gw_min_ft": "PARK_MIN_GW_BIO_FT"}, _DSP,
        3_953_937, 3_953_935, ["09_parking_bioretention_rain_garden"]),
    "08_parking_pervious_pavement": _bmp(
        "parking", "Pervious pavement", at_source, "at_source_parking", "08_parking_pervious_pavement.tif", {}, {},
        ("src",), 14_227_739, 14_227_739),
    "09_parking_bioretention_rain_garden": _bmp(
        "parking", "Bioretention (rain garden)", parking_bioswale_or_bioretention, "parking_bioswale_or_bioretention",
        "09_parking_bioretention_rain_garden.tif", _PARK_BIO, {**_PARK, "gw_min_ft": "PARK_MIN_GW_BIO_FT"}, _DSP,
        3_953_937, 3_953_935, ["07_parking_bioswale"]),
    "10_parking_trees": _bmp(
        "parking", "Trees", parking_trees, "parking_trees", "10_parking_trees.tif",
        dict(dist_max_ft=50.0, slope_max_pct=5.0), {k: _PARK[k] for k in ("dist_max_ft", "slope_max_pct")}, _DSP,
        5_600_966, 5_600_962),
    "11_site_bioswale": _bmp(
        "site", "Bioswale", site_bioswale, "site_bioswale", "11_site_bioswale.tif",
        dict(dist_min_ft=50.0, slope_max_pct=5.0, gw_min_ft=2.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_5_PCT", "gw_min_ft": "SITE_MIN_GW_2_FT"}, _DSP,
        1_800_137, 1_800_137),
    "12_site_constructed_wetland": _bmp(
        "site", "Constructed wetland", site_constructed_wetland, "site_constructed_wetland",
        "12_site_constructed_wetland.tif", dict(dist_min_ft=50.0, slope_max_pct=15.0, gw_min_ft=4.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_15_PCT", "gw_min_ft": "SITE_MIN_GW_4_FT"}, _DSP,
        1_022_747, 1_022_747, ["13_site_dry_pond", "16_site_wet_pond"]),
    "13_site_dry_pond": _bmp(
        "site", "Dry pond", site_dry_pond, "site_dry_pond", "13_site_dry_pond.tif",
        dict(dist_min_ft=50.0, slope_max_pct=15.0, gw_min_ft=4.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_15_PCT", "gw_min_ft": "SITE_MIN_GW_4_FT"}, _DSP,
        1_022_747, 1_022_747, ["12_site_constructed_wetland", "16_site_wet_pond"]),
    "14_site_infiltration_basin": _bmp(
        "site", "Infiltration basin", site_infiltration_basin, "site_infiltration_basin",
        "14_site_infiltration_basin.tif", dict(dist_min_ft=50.0, slope_max_pct=5.0, gw_min_ft=4.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_5_PCT", "gw_min_ft": "SITE_MIN_GW_4_FT"}, _DSP,
        1_004_698, 1_004_698),
    "15_site_trees": _bmp(
        "site", "Trees", site_trees, "site_trees", "15_site_trees.tif",
        dict(dist_min_ft=50.0, slope_max_pct=15.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_15_PCT"}, _DSP, 2_639_114, 2_639_114),
    "16_site_wet_pond": _bmp(
        "site", "Wet pond", site_wet_pond, "site_wet_pond", "16_site_wet_pond.tif",
        dict(dist_min_ft=50.0, slope_max_pct=15.0, gw_min_ft=4.0, rip_min_ft=1.0),
        {**_SITE, "slope_max_pct": "SITE_MAX_SLOPE_15_PCT", "gw_min_ft": "SITE_MIN_GW_4_FT"}, _DSP,
        1_022_747, 1_022_747, ["12_site_constructed_wetland", "13_site_dry_pond"]),
}


# A newer run of the same session, or that session's cancel request, replaced this run (backend/runs.py).
Superseded = runs.Superseded


class Step1Mismatch(Exception):
    """The Step 1 result the browser holds is not for this selection and these settings."""


# ---------------------------------------------------------------- settings
@dataclass(frozen=True)
class Step2Settings:
    """Thresholds of one BMP. Settings that do not apply to the BMP are None."""
    dist_min_ft: float | None = None
    dist_max_ft: float | None = None
    slope_max_pct: float | None = None
    gw_min_ft: float | None = None
    rip_min_ft: float | None = None

    def as_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if v is not None}

    @classmethod
    def parse(cls, body, defaults: dict) -> "Step2Settings":
        """Values for the settings in `defaults` (the BMP's applicable settings); others are refused."""
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise SelectionError("settings must be a JSON object.")
        unknown = set(body) - set(SETTINGS)
        if unknown:
            raise SelectionError("Unknown setting(s): " + ", ".join(sorted(unknown)) + ".")
        inapplicable = set(body) - set(defaults)
        if inapplicable:
            raise SelectionError(", ".join(SETTINGS[k]["label"] for k in sorted(inapplicable)) +
                                 " does not apply to this BMP.")
        values = {}
        for key in defaults:
            spec = SETTINGS[key]
            raw = body.get(key, defaults[key])
            if isinstance(raw, bool):
                raise SelectionError(f"{spec['label']} must be a number.")
            try:
                v = float(raw)
            except (TypeError, ValueError):
                raise SelectionError(f"{spec['label']} must be a number.")
            if not math.isfinite(v):
                raise SelectionError(f"{spec['label']} must be a finite number.")
            if v < 0:
                raise SelectionError(f"{spec['label']} must be 0 or more.")
            if spec["distance"] and v > MAX_DISTANCE_FT:
                raise SelectionError(f"{spec['label']} cannot exceed {MAX_DISTANCE_FT:,.0f} ft "
                                     "(a processing limit of this prototype).")
            values[key] = v
        if "dist_min_ft" in values and "dist_max_ft" in values and values["dist_min_ft"] >= values["dist_max_ft"]:
            raise SelectionError("Distance from source, min must be less than the maximum.")
        return cls(**values)


def parse_bmp(bmp_id) -> dict:
    if bmp_id not in BMPS:
        raise SelectionError("Unknown BMP. Choose one of the 16 runoff-source/BMP combinations.")
    return BMPS[bmp_id]


def settings_info() -> dict:
    keep = ("name", "source", "source_name", "defaults", "notebook", "notebook_rule", "step1", "same_rule")
    return {
        "settings": SETTINGS,
        "max_distance_ft": MAX_DISTANCE_FT,
        "bmps": {k: {kk: v[kk] for kk in keep} for k, v in BMPS.items()},
        "color": "#%02x%02x%02x" % FEASIBLE_RGBA[:3], "alpha": FEASIBLE_RGBA[3],
    }


def fmt(v) -> str:
    return f"{v:,.2f}".rstrip("0").rstrip(".")


# ---------------------------------------------------------------- inputs on the DEM grid
def _open_on_grid(name: str, grid: step1.Grid):
    """Read `grid`'s window of an input that is stored on the DEM grid itself (as all Step 2 inputs are).
    Inputs on any other grid are refused instead of being resampled."""
    path = step1.input_path(name)
    if not path.is_file():
        raise DataError(f"Step 2 input missing from the input folder: {name}.")
    crs, transform, width, height = step1.dem_grid_info()
    with rasterio.open(path) as ds:
        if ds.crs is None or ds.crs != crs:
            raise DataError(f"{name} is not in the DEM's CRS ({crs}).")
        if not ds.transform.almost_equals(transform, 1e-9) or (ds.width, ds.height) != (width, height):
            raise DataError(f"{name} is not on the DEM grid (origin, cell size and size must match DEM.tif).")
        return ds.read(1, window=grid.window), ds.nodata


def read_float(name: str, grid: step1.Grid) -> np.ndarray:
    """float32 values with NoData as NaN, as the notebook's warp_to_ref returns them."""
    arr, nodata = _open_on_grid(name, grid)
    out = arr.astype(np.float32)
    if nodata is not None:
        out[arr == nodata] = np.nan
    return out


def _margin_cells(reach_ft, cell) -> int:
    return math.ceil(reach_ft / cell) + 2


def _edt(src: np.ndarray, ctx: step1.Grid, aoi_grid: step1.Grid, margin: int):
    """Exact distances from AOI cell centres to the nearest source cell centre in the window `ctx`.
    Returns (distances, no_source). Without any source in the window every AOI cell gets the placeholder
    margin * cell (> every threshold in use); `no_source` marks those cells."""
    rs, cs = ctx.sub(aoi_grid)
    if src.any():
        dist = distance_transform_edt(~src, sampling=(abs(ctx.transform.e), abs(ctx.transform.a)))[rs, cs]
        return dist.astype(np.float32), np.zeros(aoi_grid.shape, dtype=bool)
    return (np.full(aoi_grid.shape, np.float32(margin * aoi_grid.cell), dtype=np.float32),
            np.ones(aoi_grid.shape, dtype=bool))


def source_distance(name: str, aoi_grid: step1.Grid, aoi_bounds, reach_ft: float):
    """Distance (CRS units = US survey feet) from each AOI cell centre to the nearest source cell centre.

    Source cells are non-zero cells that are not NoData; WhiteboxTools treats the source raster the same way.
    The window extends beyond the AOI by more than `reach_ft` (the largest distance threshold), so every
    source closer than that is included and every distance up to it is exact; farther cells keep a distance
    that is at least the true one, so their screening decision is the same. Cells that are NoData in the
    source raster (outside the boundary) get NaN, as in the notebook."""
    margin = _margin_cells(reach_ft, aoi_grid.cell)
    ctx = step1.make_grid(aoi_bounds, margin_cells=margin)
    arr, nodata = _open_on_grid(name, ctx)
    nod = (arr == nodata) if nodata is not None else np.zeros(arr.shape, dtype=bool)
    if np.issubdtype(arr.dtype, np.floating):
        nod |= ~np.isfinite(arr)
    src = (arr != 0) & ~nod
    dist, no_source = _edt(src, ctx, aoi_grid, margin)
    rs, cs = ctx.sub(aoi_grid)
    dist[nod[rs, cs]] = np.nan
    return dist, {"margin_cells": margin, "source_cells_in_window": int(src.sum()),
                  "no_source_in_window": bool(no_source.all())}


def riparian_distance(rip_grid: step1.Grid, rip: np.ndarray, aoi_grid: step1.Grid, reach_ft: float):
    """Distance from each AOI cell to the nearest riparian cell. The notebook's riparian source is binary
    (riparian 1, everything else 0, no NoData), so distances are valid everywhere. `rip_grid` must extend
    beyond the AOI by the margin for `reach_ft` (step1.riparian_window does this)."""
    margin = _margin_cells(reach_ft, aoi_grid.cell)
    dist, no_source = _edt(rip == 1, rip_grid, aoi_grid, margin)
    return dist, {"riparian_margin_cells": margin, "riparian_cells_in_window": int((rip == 1).sum())}


# ---------------------------------------------------------------- one combination for one AOI
def compute(aoi: Aoi, spec: dict, s: Step2Settings, pervious01, grid: step1.Grid, inside: np.ndarray,
            check=lambda: None, riparian=None) -> dict:
    """Feasible cells on the AOI window.

    pervious01: Step 1 residual pervious layer (0/1) on `grid` (None if the BMP does not use it).
    riparian:   (grid, 0/1 array) of Step 1 riparian areas on a window around the AOI (site BMPs only)."""
    uses, x, info = set(spec["uses"]), {}, {}
    if "src" in uses:
        x["src"] = read_float(spec["source_file"], grid)
    if "dist" in uses:
        reach = max(v for k, v in s.as_dict().items() if k in ("dist_min_ft", "dist_max_ft"))
        x["dist"], dinfo = source_distance(spec["source_file"], grid, aoi.geom_src.bounds, reach)
        info.update(dinfo)
        check()
    if "slope" in uses:
        x["slope"] = read_float(FILES["slope"], grid)
    if "gw" in uses:
        x["gw"] = read_float(FILES["groundwater"], grid)
    if "perv" in uses:
        # Step 1 writes 0 for "not pervious" with nodata 0, which the notebook reads back as NaN.
        x["perv"] = np.where(pervious01 == 1, np.float32(1), np.float32(np.nan)).astype(np.float32)
    if "rip" in uses:
        rgrid, rip = riparian
        x["rip"], rinfo = riparian_distance(rgrid, rip, grid, s.rip_min_ft)
        info.update(rinfo)
    check()
    feasible = spec["rule"](x, s) & inside
    steps = breakdown(spec, s, x, inside)
    if not np.array_equal(steps[-1][2], feasible):  # the breakdown must describe the result exactly
        raise RuntimeError("Step 2 breakdown does not match the feasibility result.")
    quality = {}
    if "dist" in uses:
        quality["source_nodata"] = inside & ~np.isfinite(x["dist"])
    if "slope" in spec["valid_inputs"]:
        quality["slope_missing"] = inside & ~np.isfinite(x["slope"])
    if "gw" in uses:
        quality["gw_missing"] = inside & ~np.isfinite(x["gw"])
        quality["gw_missing_feasible"] = feasible & ~np.isfinite(x["gw"])
    if "rip" in uses:
        before = steps[-2][2]
        quality["setback_removed"] = before & ~feasible
    return {"feasible": feasible.astype(np.uint8), "steps": steps, "quality": quality, "info": info}


def breakdown(spec, s: Step2Settings, x, inside):
    """Cells left after each rule, in the notebook's order. The last entry equals the feasible cells."""
    v = s.as_dict()
    if "src" in spec["uses"]:
        return [("source", f"{spec['source_label'].capitalize()} cells (feasible at the source)",
                 inside & spec["rule"](x, s))]
    label = spec["source_label"]
    m = inside & valid(*[x[k] for k in spec["valid_inputs"]]) & (x["perv"] == 1)
    steps = [("pervious", "Residual pervious area (existing conditions)", m)]
    d = x["dist"]
    if "dist_min_ft" in v and "dist_max_ft" in v:
        m = m & (d > s.dist_min_ft) & (d < s.dist_max_ft)
        steps.append(("distance", f"… and {fmt(s.dist_min_ft)}–{fmt(s.dist_max_ft)} ft from the nearest {label} "
                                  "(both limits excluded)", m))
    elif "dist_max_ft" in v:
        m = m & (d < s.dist_max_ft)
        steps.append(("distance", f"… and less than {fmt(s.dist_max_ft)} ft from the nearest {label}", m))
    else:
        m = m & (d > s.dist_min_ft)
        steps.append(("distance", f"… and more than {fmt(s.dist_min_ft)} ft from the nearest {label}", m))
    if "slope_max_pct" in v:
        m = m & (x["slope"] < s.slope_max_pct)
        steps.append(("slope", f"… and slope below {fmt(s.slope_max_pct)} %", m))
    if "gw_min_ft" in v:
        m = m & gw_ok(x["gw"], s.gw_min_ft)
        steps.append(("groundwater", f"… and groundwater at least {fmt(s.gw_min_ft)} ft deep, or no groundwater data", m))
    if "rip_min_ft" in v:
        m = apply_riparian_setback(m, x["rip"], s)
        steps.append(("setback", f"… and at least {fmt(s.rip_min_ft)} ft from riparian areas", m))
    return steps


# ---------------------------------------------------------------- Step 1 dependency
def check_step1_run(rect, s1: step1.Step1Settings, s1_run_id):
    """The Step 1 run id the browser shows must belong to exactly this selection and these settings."""
    key = step1.run_key(*rect, s1)
    if not isinstance(s1_run_id, str) or not s1_run_id.endswith("-" + step1.run_hash(key)):
        raise Step1Mismatch("Existing conditions are not current for this selection and its settings. "
                            "Run existing conditions again, then run feasibility.")


def step1_layers(rect, s1: step1.Step1Settings, aoi: Aoi, check):
    """Step 1 arrays for exactly this selection and these settings."""
    key = step1.run_key(*rect, s1)
    got = step1.cached_arrays(key)
    if got is not None:
        return got, True
    # Not in memory any more: recompute with the same code and inputs (deterministic).
    res = step1.compute(aoi, s1, check)
    return {"grid": res["grid"], "arrays": res["arrays"], "inside": res["inside"]}, False


_rip_cache: dict = {}


def riparian_for(rect, s1: step1.Step1Settings, aoi: Aoi, setback_ft: float, check):
    """Step 1 riparian areas on a window extending beyond the AOI by the setback margin."""
    margin = _margin_cells(setback_ft, step1.make_grid(aoi.geom_src.bounds).cell)
    key = (step1.run_key(*rect, s1), margin)
    if key not in _rip_cache:
        _rip_cache[key] = step1.riparian_window(aoi, s1, margin, check)
        while len(_rip_cache) > 4:
            _rip_cache.pop(next(iter(_rip_cache)))
    return _rip_cache[key]


# ---------------------------------------------------------------- display and storage
def overlay_image(aoi: Aoi, grid: step1.Grid, feasible: np.ndarray) -> dict:
    native_m = grid.cell * step1.FT_US_M
    w, h, downsampled = _output_shape(aoi, native_m)
    mx0, my0, mx1, my1 = aoi.merc_bounds
    dst_tr = from_bounds(mx0, my0, mx1, my1, w, h)
    inside = _aoi_mask_merc(aoi, (h, w), dst_tr)
    frac = np.zeros((h, w), dtype=np.float32)
    reproject(feasible.astype(np.float32), frac, src_transform=grid.transform, src_crs=grid.crs,
              dst_transform=dst_tr, dst_crs=WEB_MERCATOR,
              resampling=Resampling.average if downsampled else Resampling.nearest, src_nodata=None, dst_nodata=None)
    frac[~inside] = 0
    r, g, b, a = FEASIBLE_RGBA
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[..., 0], rgba[..., 1], rgba[..., 2] = r, g, b
    rgba[..., 3] = np.rint(np.clip(frac, 0, 1) * a * 255).astype(np.uint8)
    return {"image": step1._encode_png(rgba), "size": [w, h], "downsampled": downsampled}


def save_results(run_id, grid: step1.Grid, feasible, bmp_id, summary) -> str | None:
    root = config.RESULTS_DIR
    if root is None:
        return None
    inputs = config.INPUT_DIR.resolve()
    folder = (root / "step2" / run_id).resolve()
    if inputs == folder or inputs in folder.parents or (inputs.parent / "Outputs") in folder.parents:
        raise DataError("The results folder must be outside the data project's Inputs and Outputs.")
    folder.mkdir(parents=True, exist_ok=True)
    profile = {"driver": "GTiff", "height": grid.shape[0], "width": grid.shape[1], "count": 1, "dtype": "uint8",
               "crs": grid.crs, "transform": grid.transform, "nodata": 0, "compress": "lzw"}
    with rasterio.open(folder / BMPS[bmp_id]["notebook_file"], "w", **profile) as dst:
        dst.write(feasible, 1)
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    return f"{root.name}/step2/{run_id}"  # shown in the browser, so no server path


def notes(bmp_id, spec, s: Step2Settings, s1, quality_acres) -> list:
    uses, out = set(spec["uses"]), []
    if "src" in uses:
        out.append(f"Feasible on the {spec['source_label']} footprint itself: no distance, slope, groundwater or "
                   "existing-conditions limits apply, as in the notebook.")
    for other in spec["same_rule"]:
        o = BMPS[other]
        out.append(f"The notebook uses the same rule for {o['name'].lower()} ({o['source_name'].lower()}), so its "
                   "result is identical at the same settings.")
    if "dist" in uses:
        out.append("Distances are exact straight-line distances between 16.4 ft cell centres. The notebook uses "
                   "WhiteboxTools; in samples of its output both agreed for every cell closer than about 67 ft "
                   "(sampled evidence, not a guaranteed limit), and WhiteboxTools sometimes reported larger distances "
                   "beyond that, so a few cells near larger limits can differ from the notebook.")
    if "rip" in uses:
        removed = quality_acres.get("setback_removed", 0.0)
        out.append(f"Riparian setback: measured from the edge of the existing-conditions riparian areas (water, "
                   f"wetlands and FEMA Zone A buffered by the riparian buffer of {fmt(s1.riparian_buffer_ft)} ft), "
                   f"including riparian areas outside the selection. Here it removed {removed:,.1f} acres. Residual "
                   "pervious areas exclude riparian cells (Step 1 rule), so a setback shorter than one 16.4 ft cell is "
                   "expected to remove none; longer setbacks remove pervious cells near riparian areas.")
        out.append(step1.wetland_note())
    if "gw" in uses:
        out.append(f"Cells without groundwater data pass the groundwater limit, as in the notebook: "
                   f"{quality_acres.get('gw_missing_feasible', 0.0):,.1f} of the feasible acres here have no "
                   "groundwater data.")
        out.append("Groundwater depth is the FDEP estimated depth to the water table (feet), a 30 m grid resampled "
                   "to 16.4 ft. FDEP states the estimate can be off by 6.58 ft on average.")
    if "perv" in uses:
        out.append("Residual pervious areas come from the existing-conditions run for this selection. Unlike the "
                   "notebook's Step 1, it does not count cells with missing land cover as pervious, nor cells with "
                   "missing tree canopy as trees.")
    cw = spec["countywide"]
    diff = cw["notebook_reference"] - cw["sponsor"]
    match = "the same count" if diff == 0 else f"{cw['sponsor']:,} ({diff:+,} cells)"
    out.append(f"Reference check (whole study area, notebook rules): with the current inputs the notebook finds "
               f"{cw['notebook_reference']:,} feasible cells for this BMP; the sponsor's saved output has {match}. "
               "11 of the 16 BMPs match exactly and the rest are within 4 cells, traced to a 209-cell difference in the "
               "drainage layer. These are notebook reference counts, not this dashboard's results, which also apply "
               "the two Step 1 NoData fixes and exact distances.")
    if "slope" in spec["valid_inputs"]:
        out.append("Slope.tif is percent slope, computed by the preparation notebook from its DEM; it is the file that "
                   "preparation run logged (maximum 165 %), from the sponsor's shared folder.")
    if any(SETTINGS[k]["distance"] for k in s.as_dict()):
        out.append(f"Distance limits and the riparian setback are limited to {MAX_DISTANCE_FT:,.0f} ft. This is a "
                   "processing limit of the prototype, not a documented value.")
    for key, label in (("slope_missing", "slope"), ("source_nodata", "runoff-source")):
        if quality_acres.get(key):
            out.append(f"Missing {label} data: {quality_acres[key]:,.1f} acres in this selection (never feasible).")
    return out


# ---------------------------------------------------------------- run
_cache: dict = {}
_CACHE_MAX = 4


def cancel(session, token) -> bool:
    """Cancel the named run if it is this session's current Step 2 run (backend/runs.py). Other sessions unaffected."""
    return runs.SESSIONS.cancel(session, "step2", token)


def run(west, south, east, north, bmp_id, settings: Step2Settings, s1: step1.Step1Settings | None,
        s1_run_id, session=runs.DIRECT, token=None) -> dict:
    """One combination for one selection and `session`. `s1`/`s1_run_id` are required (and checked) only for BMPs
    that use existing conditions; at-source BMPs ignore them. The Step 1 run must have been issued to the same session.
    The HTTP layer always passes a validated session; runs.DIRECT is only reachable by direct (test) calls."""
    token = token or uuid.uuid4().hex
    runs.SESSIONS.start(session, "step2", token)
    try:
        return _run(west, south, east, north, bmp_id, settings, s1, s1_run_id, session, token)
    finally:
        runs.SESSIONS.finish(session, "step2", token)


def _run(west, south, east, north, bmp_id, settings: Step2Settings, s1, s1_run_id, session, token) -> dict:
    def check():
        runs.SESSIONS.check(session, "step2", token)

    spec = parse_bmp(bmp_id)
    rect = (west, south, east, north)
    needs_step1 = bool(spec["step1"])
    if needs_step1:
        if s1 is None:
            raise Step1Mismatch("Run existing conditions for this selection first, then run feasibility.")
        check_step1_run(rect, s1, s1_run_id)
        if not runs.SESSIONS.owns_step1(session, s1_run_id):
            raise Step1Mismatch("This existing-conditions run is not available to this session (for example after a "
                                "server restart). Run existing conditions again, then run feasibility.")
    else:
        s1, s1_run_id = None, None
    key = (tuple(round(v, 9) for v in rect), step1.run_key(*rect, s1) if s1 else None, bmp_id,
           repr(settings.as_dict()))
    check()
    if key in _cache:  # no large allocation: answered without a calculation slot
        return {**_cache[key], "cached": True}
    # One heavy calculation at a time (shared with Step 1), acquired before allocating. The Step 1 work done inside
    # (step1_layers -> step1.compute, riparian_for -> step1.riparian_window) never acquires a slot: no deadlock.
    with runs.heavy_slot(check):
        check()
        if key in _cache:
            return {**_cache[key], "cached": True}
        get_boundary()
        t0 = time.perf_counter()
        aoi = Aoi(*rect)
        if aoi.empty:
            raise SelectionError("The selection does not overlap the study boundary. Draw a rectangle that "
                                 "includes part of the study area.")
        grid = step1.make_grid(aoi.geom_src.bounds)
        n_cells = grid.shape[0] * grid.shape[1]
        if n_cells > step1.MAX_AOI_CELLS:
            side = math.sqrt(step1.MAX_AOI_CELLS) * grid.cell / 5280
            raise SelectionError(f"The selection is too large for a feasibility run in this prototype. "
                                 f"Draw a selection up to about {side:.0f} × {side:.0f} miles.")
        s1_reused, pervious, riparian = None, None, None
        if needs_step1:
            s1data, s1_reused = step1_layers(rect, s1, aoi, check)
            if s1data["grid"].window != grid.window:
                raise RuntimeError("Step 1 arrays are not on this selection's grid.")
            inside, pervious = s1data["inside"], s1data["arrays"]["pervious"]
            if "riparian" in spec["step1"]:
                riparian = riparian_for(rect, s1, aoi, settings.rip_min_ft, check)
        else:
            inside = (step1.burn([aoi.geom_src], grid) == 1) & (step1.burn([step1._boundary_src()], grid) == 1)
        check()
        res = compute(aoi, spec, settings, pervious, grid, inside, check, riparian)
        check()
        feasible = res["feasible"]
        ca = step1.cell_acres(grid)
        n_inside = int(inside.sum())
        if n_inside == 0:
            raise SelectionError("The selection overlaps the study boundary by less than one 16.4 ft analysis cell.")
        n = int(feasible.sum())
        img = overlay_image(aoi, grid, feasible)
        check()
        quality_acres = {k: int(v.sum()) * ca for k, v in res["quality"].items()}
        bd = [{"id": i, "label": label, "cells": int(m.sum()), "acres": int(m.sum()) * ca} for i, label, m in res["steps"]]
        seconds = time.perf_counter() - t0
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + hashlib.sha1(repr(key).encode()).hexdigest()[:8]
        summary = {
            "run_id": run_id,
            "selection": {"west": west, "south": south, "east": east, "north": north},
            "bmp": {"id": bmp_id, "name": spec["name"], "source": spec["source"], "source_name": spec["source_name"],
                    "notebook_rule": spec["notebook_rule"]},
            "settings": settings.as_dict(),
            "defaults": spec["defaults"],
            "notebook_variables": spec["notebook"],
            "step1": ({"run_id": s1_run_id, "settings": asdict(s1), "reused_from_memory": s1_reused,
                       "layers": spec["step1"]} if needs_step1 else None),
            "grid": {"crs": grid.crs.to_string(), "cell_ft": grid.cell, "shape": list(grid.shape),
                     "transform": list(grid.transform)[:6],
                     "dem_window": [grid.window.col_off, grid.window.row_off, grid.window.width, grid.window.height]},
            "aoi": {"cells": n_inside, "acres": n_inside * ca, "cell_acres": ca},
            "feasible": {"cells": n, "acres": n * ca, "fraction": n / n_inside},
            "breakdown": bd,
            "data_quality": {k: {"cells": int(v.sum()), "acres": quality_acres[k]} for k, v in res["quality"].items()},
            "info": res["info"],
            "seconds": round(seconds, 2),
        }
        saved, save_error = None, None
        try:
            saved = save_results(run_id, grid, feasible, bmp_id, summary)
        except (OSError, rasterio.errors.RasterioError, DataError) as exc:
            save_error = step1.save_error_message(exc)
        result = {
            **summary,
            "feasible": {**summary["feasible"], "name": "Feasible locations",
                         "color": "#%02x%02x%02x" % FEASIBLE_RGBA[:3], "alpha": FEASIBLE_RGBA[3],
                         "image": img["image"]},
            "bounds": aoi.leaflet_bounds,
            "image_size": img["size"],
            "image_downsampled": img["downsampled"],
            "saved_to": saved,
            "save_error": save_error,
            "notes": notes(bmp_id, spec, settings, s1, quality_acres),
        }
        _cache[key] = result
        while len(_cache) > _CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        return {**result, "cached": False}
