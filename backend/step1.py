"""PLACE Step 1, existing-condition characterization, for one selected area.

Calculations follow GI_Dashboard/Step1_Existing_Condition_Characterization.ipynb (the reference);
each function below names the notebook section it reproduces. Differences, all deliberate:

  * Only the area of interest (AOI = selected rectangle ∩ study boundary) is computed. Rasters are
    read through windows of the DEM grid, extended by the riparian buffer so water outside the AOI
    still buffers into it; vectors are read with a bounding-box filter extended by each buffer
    (drainage: 5 × buffer, the mitre-join limit). Results are clipped to the AOI at the end.
  * The grid is the DEM grid itself (same origin and 16.404 ft cells), so every cell matches the
    notebook's output GeoTIFFs.
  * Residual pervious areas need a known non-impervious land-cover code (2, 3 or 4). The notebook
    used `landcover != 1`, which also counted missing land cover (0) as pervious.
  * Missing or unusable CRS raises an error instead of being replaced by the boundary CRS.
  * An AOI without NAIP water is allowed (the notebook stops if the whole study area has none).
  * Source nodata is mapped to 0 explicitly. In the notebook, GDAL copied tree-canopy nodata (255)
    through the warp, so rows of missing canopy were counted as trees (see align_raster).

Inputs are opened read-only. Results are written only to config.RESULTS_DIR.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyogrio
import rasterio
import shapely
from PIL import Image
from pyproj import CRS as PyCRS
from rasterio.enums import Resampling
from rasterio.features import rasterize, shapes
from rasterio.transform import from_bounds
from rasterio.warp import reproject
from rasterio.windows import Window, from_bounds as window_from_bounds
from shapely.geometry import mapping, shape as shapely_shape

from . import config, runs
from .gis import DataError, SelectionError, get_boundary
from .layers import WEB_MERCATOR, Aoi, _aoi_mask_merc, _boundary_src, _output_shape

log = logging.getLogger("gi_place")

# ---------------------------------------------------------------- notebook parameters (section 2)
IMP_CODE, TREE_CODE, WATER_CODE, OPEN_CODE = 1, 2, 3, 4
KNOWN_CODES = (IMP_CODE, TREE_CODE, WATER_CODE, OPEN_CODE)
HSG_FIELD = "hy"
RECHARGE_HSG = {"A", "B"}
FEMA_ZONE_FIELD = "FLD_ZONE"
FEMA_RIPARIAN_ZONE = "A"
MITRE_LIMIT = 5.0  # shapely default, used by the notebook's join_style=2 drainage buffer

FILES = {
    "dem": "DEM.tif",
    "slope": "Slope.tif",
    "landcover": "landcover_NAIP_Coded1.tif",
    "canopy": "Tree_Canopy_Final.tif",
    "wetlands": "wetlands.shp",
    "soils": "Soil_HSG.shp",
    "drainage": "Natural_Drain_Line_300000.shp",
}
OPTIONAL_FILES = {"fema": "fema_floodplains.shp"}

# Settings: documented defaults (criteria document = notebook). Upper limits on the buffers are a
# processing limit of this prototype (the context read grows with the buffer), not documented values.
MAX_BUFFER_FT = config.MAX_BUFFER_FT
SETTINGS = {
    "riparian_buffer_ft": {"label": "Riparian buffer", "default": 100.0, "max": MAX_BUFFER_FT, "unit": "ft",
                           "notebook": "RIPARIAN_BUFFER_FT"},
    "drainage_buffer_ft": {"label": "Drainage buffer", "default": 100.0, "max": MAX_BUFFER_FT, "unit": "ft",
                           "notebook": "DRAINAGE_BUFFER_FT"},
    "tree_canopy_threshold_pct": {"label": "Tree canopy threshold", "default": 50.0, "max": 100.0, "unit": "%",
                                  "notebook": "TREE_CANOPY_THRESHOLD_PCT"},
    "steep_slope_threshold_pct": {"label": "Steep slope threshold", "default": 25.0, "max": None, "unit": "%",
                                  "notebook": "STEEP_SLOPE_THRESHOLD_PCT"},
}

# Largest AOI processed in one request (cells of the 16.4 ft grid, before the context margin).
# About 10 x 10 miles; larger areas take minutes, as the full-county notebook run (~20 min) shows.
MAX_AOI_CELLS = 10_500_000

# Colours (RGBA) and drawing order from the notebook's existing-condition overlay figure (section 10).
LAYERS = [
    {"id": "riparian", "name": "Riparian areas", "rgba": (0, 170, 160, 0.80), "file": "riparian_areas.tif",
     "rule": "NAIP open water, wetlands and FEMA Zone A, buffered by the riparian buffer"},
    {"id": "trees", "name": "Trees/forests", "rgba": (0, 100, 0, 0.80), "file": "trees_forests.tif",
     "rule": "Tree canopy greater than the canopy threshold"},
    {"id": "recharge", "name": "Groundwater recharge zones", "rgba": (140, 90, 200, 0.80),
     "file": "groundwater_recharge_zones.tif",
     "rule": "Hydrologic soil group A or B, excluding impervious land cover"},
    {"id": "drainage", "name": "Natural drainage pathways", "rgba": (0, 120, 215, 0.75),
     "file": "natural_drainage_pathways_buffer.tif",
     "rule": "Natural drainage lines, buffered by the drainage buffer (flat ends)"},
    {"id": "steep", "name": "Steep slopes", "rgba": (245, 0, 0, 0.80), "file": "steep_slopes.tif",
     "rule": "Slope greater than the steep-slope threshold"},
    {"id": "pervious", "name": "Residual pervious areas", "rgba": (145, 200, 80, 0.80), "file": "pervious_areas.tif",
     "rule": "Known non-impervious land cover not in any of the other five layers"},
]
DRAW_ORDER = ["pervious", "riparian", "trees", "recharge", "steep", "drainage"]  # bottom to top

FT_US_M = 1200.0 / 3937.0
SQM_PER_ACRE = 4046.8564224


# A newer run of the same session, or that session's cancel request, replaced this run (backend/runs.py).
Superseded = runs.Superseded


# ---------------------------------------------------------------- settings
@dataclass(frozen=True)
class Step1Settings:
    riparian_buffer_ft: float = 100.0
    drainage_buffer_ft: float = 100.0
    tree_canopy_threshold_pct: float = 50.0
    steep_slope_threshold_pct: float = 25.0

    @classmethod
    def parse(cls, body) -> "Step1Settings":
        if body is None:
            body = {}
        if not isinstance(body, dict):
            raise SelectionError("settings must be a JSON object.")
        unknown = set(body) - set(SETTINGS)
        if unknown:
            raise SelectionError("Unknown setting(s): " + ", ".join(sorted(unknown)) + ".")
        values = {}
        for key, spec in SETTINGS.items():
            raw = body.get(key, spec["default"])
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
            if spec["max"] is not None and v > spec["max"]:
                raise SelectionError(f"{spec['label']} cannot exceed {spec['max']:g} {spec['unit']}.")
            values[key] = v
        return cls(**values)


def settings_info() -> dict:
    return {k: {kk: vv for kk, vv in v.items()} for k, v in SETTINGS.items()}


# ---------------------------------------------------------------- notebook helpers (section 3)
def meters_per_crs_unit(crs) -> float:
    crs_obj = PyCRS.from_user_input(crs)
    if crs_obj.is_geographic:
        raise DataError("A projected CRS is required for distance buffering.")
    unit = (crs_obj.axis_info[0].unit_name or "").lower()
    return 0.3048 if "foot" in unit or "feet" in unit else 1.0


def feet_to_crs_units(feet, crs) -> float:
    return (float(feet) * 0.3048) / meters_per_crs_unit(crs)


def input_path(name: str) -> Path:
    return config.INPUT_DIR / name


def check_inputs() -> dict:
    missing = [f for f in FILES.values() if not input_path(f).is_file()]
    if missing:
        raise DataError("Step 1 input(s) missing from the input folder: " + ", ".join(missing) + ".")
    return {"fema_available": input_path(OPTIONAL_FILES["fema"]).is_file()}


# ---------------------------------------------------------------- analysis grid (section 4)
@dataclass
class Grid:
    """A window of the DEM grid, in the DEM's CRS."""
    crs: object
    transform: object
    shape: tuple
    window: Window

    @property
    def cell(self) -> float:
        return abs(self.transform.a)

    def bounds(self):
        h, w = self.shape
        t = self.transform
        return (t.c, t.f + h * t.e, t.c + w * t.a, t.f)

    def sub(self, other: "Grid"):
        """Slices that select `other` (a window inside this one)."""
        r = int(other.window.row_off - self.window.row_off)
        c = int(other.window.col_off - self.window.col_off)
        return slice(r, r + other.shape[0]), slice(c, c + other.shape[1])


@lru_cache(maxsize=1)
def dem_grid_info():
    with rasterio.open(input_path(FILES["dem"])) as ds:
        if ds.crs is None:
            raise DataError(f"{FILES['dem']} has no CRS.")
        return ds.crs, ds.transform, ds.width, ds.height


def make_grid(bounds, margin_cells=0) -> Grid:
    crs, transform, width, height = dem_grid_info()
    win = window_from_bounds(*bounds, transform=transform)
    c0 = math.floor(win.col_off) - margin_cells
    r0 = math.floor(win.row_off) - margin_cells
    c1 = math.ceil(win.col_off + win.width) + margin_cells
    r1 = math.ceil(win.row_off + win.height) + margin_cells
    win = Window(c0, r0, c1 - c0, r1 - r0).intersection(Window(0, 0, width, height))
    win = Window(int(win.col_off), int(win.row_off), int(win.width), int(win.height))
    return Grid(crs, rasterio.windows.transform(win, transform), (win.height, win.width), win)


def burn(geoms, grid: Grid) -> np.ndarray:
    """Cells whose centres fall inside the geometries (rasterio default, as in the notebook)."""
    geoms = [g for g in geoms if g is not None and not g.is_empty]
    if not geoms:
        return np.zeros(grid.shape, dtype=np.uint8)
    return rasterize([(mapping(g), 1) for g in geoms], out_shape=grid.shape, transform=grid.transform,
                     fill=0, dtype="uint8")


def align_raster(path: Path, grid: Grid, boundary_geom, dst_dtype, dst_nodata=0):
    """Notebook align_raster_to_dem, windowed: clip the source to the boundary (cells outside become
    nodata), then nearest-neighbour resample onto the DEM grid with source nodata -> dst_nodata.

    Returns (values, missing). Nodata is mapped explicitly after a plain nearest-neighbour sample:
    GDAL's warper, given src_nodata, copies a sampled nodata value into the output instead of
    dst_nodata (seen with Tree_Canopy_Final.tif's rows of 255, which the notebook therefore counts
    as > 50 % canopy). Each output cell takes the source pixel containing its centre either way."""
    with rasterio.open(path) as src:
        if src.crs is None:
            raise DataError(f"{path.name} has no CRS.")
        if src.crs != grid.crs:
            raise DataError(f"{path.name} is in {src.crs}, not the analysis CRS {grid.crs}. Reproject it in the "
                            "preparation notebook; the app does not replace source CRS definitions.")
        win = window_from_bounds(*grid.bounds(), transform=src.transform)
        win = Window(math.floor(win.col_off) - 2, math.floor(win.row_off) - 2,
                     math.ceil(win.width) + 5, math.ceil(win.height) + 5)
        win = win.intersection(Window(0, 0, src.width, src.height))
        win = Window(int(win.col_off), int(win.row_off), int(win.width), int(win.height))
        arr = src.read(1, window=win)
        src_tr = src.window_transform(win)
        nodata = src.nodata
    src_grid = Grid(grid.crs, src_tr, arr.shape, win)
    valid = burn([boundary_geom], src_grid) == 1
    if nodata is not None:
        valid &= arr != nodata
        if np.issubdtype(arr.dtype, np.floating):
            valid &= np.isfinite(arr)
    # Sample values and validity separately with plain nearest neighbour (no nodata handling in GDAL).
    vals = np.zeros(grid.shape, dtype=arr.dtype)
    ok = np.zeros(grid.shape, dtype=np.uint8)
    for a, b in ((arr, vals), (valid.astype(np.uint8), ok)):
        reproject(source=a, destination=b, src_transform=src_tr, src_crs=grid.crs, dst_transform=grid.transform,
                  dst_crs=grid.crs, resampling=Resampling.nearest, src_nodata=None, dst_nodata=None,
                  init_dest_nodata=False)
    covered = _covered(grid, src_tr, arr.shape)
    missing = (ok == 0) | ~covered
    out = vals.astype(np.dtype(dst_dtype))
    out[missing] = dst_nodata
    return out, missing


def _covered(grid: Grid, src_tr, src_shape):
    """Cells whose centre falls on the source window (so the sampled value is real, not fill)."""
    h, w = grid.shape
    t = grid.transform
    xs = t.c + (np.arange(w) + 0.5) * t.a
    ys = t.f + (np.arange(h) + 0.5) * t.e
    cols = np.floor((xs - src_tr.c) / src_tr.a)
    rows = np.floor((ys - src_tr.f) / src_tr.e)
    return ((rows >= 0) & (rows < src_shape[0]))[:, None] & ((cols >= 0) & (cols < src_shape[1]))[None, :]


def read_vectors(name: str, bbox, columns=None):
    path = input_path(name)
    frame = pyogrio.read_dataframe(path, bbox=tuple(bbox), columns=columns)
    if frame.crs is None:
        raise DataError(f"{name} has no CRS (.prj missing?); the app does not assume one.")
    crs, *_ = dem_grid_info()
    if PyCRS.from_user_input(frame.crs) != PyCRS.from_user_input(crs):
        frame = frame.to_crs(crs)
    return frame[frame.geometry.notna() & ~frame.geometry.is_empty].copy()


def expand(bounds, d):
    x0, y0, x1, y1 = bounds
    return (x0 - d, y0 - d, x1 + d, y1 + d)


# ---------------------------------------------------------------- the six layers
def riparian_areas(landcover_ctx, ctx: Grid, aoi_grid: Grid, boundary_ctx, buffer_ft, fema_available):
    """Notebook section 5: (NAIP open water ∪ wetlands ∪ FEMA Zone A) buffered by buffer_ft."""
    water_mask = (landcover_ctx == WATER_CODE) & (boundary_ctx == 1)
    sources = []
    n_water = int(water_mask.sum())
    if n_water:
        polys = [shapely_shape(g) for g, v in shapes(water_mask.astype("uint8"), mask=water_mask,
                                                     transform=ctx.transform) if v == 1]
        sources.append(shapely.union_all(polys))

    buf = feet_to_crs_units(buffer_ft, ctx.crs)
    query = expand(aoi_grid.bounds(), buf + 2 * ctx.cell)
    wet = read_vectors(FILES["wetlands"], query, columns=[])
    if len(wet):
        sources.append(shapely.union_all(shapely.buffer(wet.geometry.values, 0)))

    n_fema = 0
    if fema_available:
        info = pyogrio.read_info(input_path(OPTIONAL_FILES["fema"]))
        if FEMA_ZONE_FIELD not in info["fields"]:
            raise DataError(f"{OPTIONAL_FILES['fema']} is missing '{FEMA_ZONE_FIELD}'.")
        fema = read_vectors(OPTIONAL_FILES["fema"], query, columns=[FEMA_ZONE_FIELD])
        zone = fema[FEMA_ZONE_FIELD].astype(str).str.upper().str.strip()
        fema_a = fema[zone == FEMA_RIPARIAN_ZONE]
        n_fema = int(len(fema_a))
        if n_fema:
            sources.append(shapely.union_all(shapely.buffer(fema_a.geometry.values, 0)))

    if not sources:
        out = np.zeros(aoi_grid.shape, dtype=np.uint8)
    else:
        core = shapely.union_all(sources)
        out = burn([core.buffer(buf)], aoi_grid)
    return out, {"water_cells_in_context": n_water, "wetland_polygons": int(len(wet)), "fema_zone_a_polygons": n_fema}


def trees_forests(canopy, threshold_pct):
    """Notebook section 6: canopy percentage strictly greater than the threshold."""
    return (canopy > threshold_pct).astype(np.uint8)


def recharge_zones(aoi_grid: Grid, impervious):
    """Notebook section 6: HSG exactly A or B (field 'hy'), minus impervious land cover."""
    info = pyogrio.read_info(input_path(FILES["soils"]))
    if HSG_FIELD not in info["fields"]:
        raise DataError(f"{FILES['soils']} is missing the hydrologic soil group field '{HSG_FIELD}'.")
    soils = read_vectors(FILES["soils"], aoi_grid.bounds(), columns=[HSG_FIELD])
    hsg = soils[HSG_FIELD].astype(str).str.upper().str.replace(" ", "", regex=False)
    picked = soils[hsg.isin(RECHARGE_HSG)]
    out = burn([shapely.union_all(shapely.buffer(picked.geometry.values, 0))], aoi_grid) if len(picked) else \
        np.zeros(aoi_grid.shape, dtype=np.uint8)
    out[impervious] = 0
    # Dual groups (A/D, B/D) are not recharge under the notebook's exact match; report how much there is.
    dual_mask = burn(list(shapely.buffer(soils[hsg.isin({"A/D", "B/D"})].geometry.values, 0)), aoi_grid)
    no_value = soils[HSG_FIELD].isna() | hsg.isin({"", "NAN", "NONE"})
    nohsg_mask = burn(list(shapely.buffer(soils[no_value].geometry.values, 0)), aoi_grid)
    return out, dual_mask, nohsg_mask


def drainage_pathways(aoi_grid: Grid, buffer_ft):
    """Notebook section 7: drainage lines buffered with flat caps and mitre joins."""
    buf = feet_to_crs_units(buffer_ft, aoi_grid.crs)
    lines = read_vectors(FILES["drainage"], expand(aoi_grid.bounds(), MITRE_LIMIT * buf + 2 * aoi_grid.cell),
                         columns=[])
    lines = lines[lines.geometry.geom_type.isin(["LineString", "MultiLineString"])]
    if not len(lines) or buf <= 0:
        return np.zeros(aoi_grid.shape, dtype=np.uint8), int(len(lines))
    polys = shapely.buffer(lines.geometry.values, buf, cap_style="flat", join_style="mitre",
                           mitre_limit=MITRE_LIMIT)
    return burn(list(polys), aoi_grid), int(len(lines))


def steep_slopes(slope, threshold_pct):
    """Notebook section 7: slope percentage strictly greater than the threshold."""
    return (slope > threshold_pct).astype(np.uint8)


def residual_pervious(landcover, boundary, others):
    """Notebook section 8, corrected: known non-impervious land cover outside the other five layers."""
    known_pervious = np.isin(landcover, (TREE_CODE, WATER_CODE, OPEN_CODE)) & (boundary == 1)
    union = np.zeros(landcover.shape, dtype=bool)
    for a in others:
        union |= a == 1
    return (known_pervious & ~union).astype(np.uint8)


# ---------------------------------------------------------------- run
def cancel(session, token) -> bool:
    """Cancel the named run if it is this session's current Step 1 run (backend/runs.py). Other sessions unaffected."""
    return runs.SESSIONS.cancel(session, "step1", token)


def compute(aoi: Aoi, s: Step1Settings, check=lambda: None) -> dict:
    """Run the six Step 1 calculations for the AOI. Returns arrays on the AOI's DEM-grid window."""
    avail = check_inputs()
    boundary_geom = _boundary_src()
    crs, *_ = dem_grid_info()
    bcrs = pyogrio.read_info(config.boundary_path())["crs"]
    if bcrs is None or PyCRS.from_user_input(bcrs) != PyCRS.from_user_input(crs):
        raise DataError("The study boundary and DEM.tif are not in the same CRS.")

    aoi_grid = make_grid(aoi.geom_src.bounds)
    n_cells = aoi_grid.shape[0] * aoi_grid.shape[1]
    if n_cells > MAX_AOI_CELLS:
        side = math.sqrt(MAX_AOI_CELLS) * aoi_grid.cell / 5280
        raise SelectionError(f"The selection is too large for an existing-conditions run in this prototype. "
                             f"Draw a selection up to about {side:.0f} × {side:.0f} miles.")
    rip_cells = math.ceil(feet_to_crs_units(s.riparian_buffer_ft, crs) / aoi_grid.cell) + 3
    ctx = make_grid(aoi.geom_src.bounds, margin_cells=rip_cells)
    rs, cs = ctx.sub(aoi_grid)

    boundary_ctx = burn([boundary_geom], ctx)
    boundary = boundary_ctx[rs, cs]
    aoi_mask = burn([aoi.geom_src], aoi_grid)
    check()

    landcover_ctx, _ = align_raster(input_path(FILES["landcover"]), ctx, boundary_geom, "uint8", 0)
    landcover_ctx[~np.isin(landcover_ctx, (0,) + KNOWN_CODES)] = 0  # notebook: unknown codes -> 0
    landcover = landcover_ctx[rs, cs]
    impervious = (landcover == IMP_CODE) & (boundary == 1)
    check()

    riparian, rip_info = riparian_areas(landcover_ctx, ctx, aoi_grid, boundary_ctx, s.riparian_buffer_ft,
                                        avail["fema_available"])
    riparian &= boundary
    check()

    canopy, canopy_missing = align_raster(input_path(FILES["canopy"]), aoi_grid, boundary_geom, "float32", 0)
    trees = trees_forests(canopy, s.tree_canopy_threshold_pct) & boundary
    check()

    recharge, dual_hsg, no_hsg = recharge_zones(aoi_grid, impervious)
    recharge &= boundary
    check()

    drainage, n_lines = drainage_pathways(aoi_grid, s.drainage_buffer_ft)
    drainage &= boundary
    check()

    slope, slope_missing = align_raster(input_path(FILES["slope"]), aoi_grid, boundary_geom, "float32", 0)
    steep = steep_slopes(slope, s.steep_slope_threshold_pct) & boundary
    check()

    pervious = residual_pervious(landcover, boundary, [riparian, trees, recharge, drainage, steep])

    inside = (aoi_mask == 1) & (boundary == 1)
    arrays = {"riparian": riparian, "trees": trees, "recharge": recharge, "drainage": drainage,
              "steep": steep, "pervious": pervious}
    arrays = {k: (v.astype(bool) & inside).astype(np.uint8) for k, v in arrays.items()}
    quality = {
        "landcover_missing": inside & (landcover == 0),
        "canopy_missing": inside & canopy_missing,
        "slope_missing": inside & slope_missing,
        "dual_hsg": inside & (dual_hsg == 1),
        "no_hsg": inside & (no_hsg == 1),
    }
    return {"grid": aoi_grid, "arrays": arrays, "inside": inside, "quality": quality,
            "info": {**rip_info, "drainage_lines_read": n_lines, "context_margin_cells": rip_cells}}


def riparian_window(aoi: Aoi, s: Step1Settings, margin_cells: int, check=lambda: None):
    """Riparian areas (the Step 1 layer, same rule and settings) on the AOI's grid window extended by
    `margin_cells`, clipped to the study boundary like the notebook's riparian_areas.tif. Step 2 site BMPs
    measure their riparian setback from these cells, including those outside the selection.
    Inside the AOI the result equals compute()'s riparian layer. Returns (grid, uint8 array)."""
    avail = check_inputs()
    boundary_geom = _boundary_src()
    crs, *_ = dem_grid_info()
    target = make_grid(aoi.geom_src.bounds, margin_cells=margin_cells)
    rip_cells = math.ceil(feet_to_crs_units(s.riparian_buffer_ft, crs) / target.cell) + 3
    ctx = make_grid(aoi.geom_src.bounds, margin_cells=margin_cells + rip_cells)
    boundary_ctx = burn([boundary_geom], ctx)
    check()
    landcover_ctx, _ = align_raster(input_path(FILES["landcover"]), ctx, boundary_geom, "uint8", 0)
    landcover_ctx[~np.isin(landcover_ctx, (0,) + KNOWN_CODES)] = 0  # as in compute()
    check()
    riparian, _ = riparian_areas(landcover_ctx, ctx, target, boundary_ctx, s.riparian_buffer_ft,
                                 avail["fema_available"])
    rs, cs = ctx.sub(target)
    riparian &= boundary_ctx[rs, cs]
    return target, riparian


def cell_acres(grid: Grid) -> float:
    return (abs(grid.transform.a) * FT_US_M) * (abs(grid.transform.e) * FT_US_M) / SQM_PER_ACRE


# ---------------------------------------------------------------- display
def _encode_png(rgba) -> str:
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, format="PNG", optimize=False, compress_level=6)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def overlay_images(aoi: Aoi, grid: Grid, arrays: dict) -> dict:
    """One transparent PNG per layer in Web Mercator. Display only; acreage uses the native grid."""
    native_m = grid.cell * FT_US_M
    w, h, downsampled = _output_shape(aoi, native_m)
    mx0, my0, mx1, my1 = aoi.merc_bounds
    dst_tr = from_bounds(mx0, my0, mx1, my1, w, h)
    inside = _aoi_mask_merc(aoi, (h, w), dst_tr)
    out = {}
    for spec in LAYERS:
        frac = np.zeros((h, w), dtype=np.float32)
        # Downsampled: the fraction of each image pixel covered, shown as partial transparency.
        reproject(arrays[spec["id"]].astype(np.float32), frac, src_transform=grid.transform, src_crs=grid.crs,
                  dst_transform=dst_tr, dst_crs=WEB_MERCATOR,
                  resampling=Resampling.average if downsampled else Resampling.nearest,
                  src_nodata=None, dst_nodata=None)
        frac[~inside] = 0
        r, g, b, a = spec["rgba"]
        rgba = np.zeros((h, w, 4), dtype=np.uint8)
        rgba[..., 0], rgba[..., 1], rgba[..., 2] = r, g, b
        rgba[..., 3] = np.rint(np.clip(frac, 0, 1) * a * 255).astype(np.uint8)
        out[spec["id"]] = _encode_png(rgba)
    return {"images": out, "size": [w, h], "downsampled": downsampled}


# ---------------------------------------------------------------- storage of new results
def save_results(run_id, grid: Grid, arrays, summary) -> str | None:
    root = config.RESULTS_DIR
    if root is None:
        return None
    inputs = config.INPUT_DIR.resolve()
    folder = (root / "step1" / run_id).resolve()
    if inputs == folder or inputs in folder.parents or (inputs.parent / "Outputs") in folder.parents:
        raise DataError("The results folder must be outside the data project's Inputs and Outputs.")
    folder.mkdir(parents=True, exist_ok=True)
    profile = {"driver": "GTiff", "height": grid.shape[0], "width": grid.shape[1], "count": 1, "dtype": "uint8",
               "crs": grid.crs, "transform": grid.transform, "nodata": 0, "compress": "lzw"}
    for spec in LAYERS:
        with rasterio.open(folder / spec["file"], "w", **profile) as dst:
            dst.write(arrays[spec["id"]], 1)
    (folder / "summary.json").write_text(json.dumps(summary, indent=2))
    return f"{root.name}/step1/{run_id}"  # shown in the browser, so no server path


def save_error_message(exc: Exception) -> str:
    """Message for the browser. File errors can contain server paths, so those go to the log only."""
    log.error("Results could not be saved: %s", exc)
    reason = str(exc) if isinstance(exc, DataError) else "The server log has the details."
    return f"Results were calculated but could not be saved. {reason}"


# ---------------------------------------------------------------- entry point
_cache: dict = {}
_CACHE_MAX = 4
# Arrays of recent runs, for Step 2 (which needs this selection's residual pervious areas).
_arrays: dict = {}


def run_key(west, south, east, north, settings: Step1Settings) -> tuple:
    """Identifies one Step 1 calculation: the selection and the settings."""
    return (round(west, 9), round(south, 9), round(east, 9), round(north, 9), asdict(settings).__repr__())


def run_hash(key: tuple) -> str:
    """The last part of a run id; the same selection and settings always give the same hash."""
    return hashlib.sha1(repr(key).encode()).hexdigest()[:8]


def cached_arrays(key: tuple):
    """{grid, arrays, inside} of a recent run with this key, or None."""
    return _arrays.get(key)


def run(west, south, east, north, settings: Step1Settings, session=runs.DIRECT, token=None) -> dict:
    """One Step 1 run for `session`. A newer run of the same session supersedes this one; other sessions do not.
    The HTTP layer always passes a validated session; runs.DIRECT is only reachable by direct (test) calls."""
    token = token or uuid.uuid4().hex
    runs.SESSIONS.start(session, "step1", token)
    try:
        return _run(west, south, east, north, settings, session, token)
    finally:
        runs.SESSIONS.finish(session, "step1", token)


def _cached(key, session):
    result = _cache[key]
    runs.SESSIONS.register_step1(session, result["run_id"])
    return {**result, "cached": True}


def _run(west, south, east, north, settings: Step1Settings, session, token) -> dict:
    def check():
        runs.SESSIONS.check(session, "step1", token)

    key = run_key(west, south, east, north, settings)
    check()
    if key in _cache:  # no large allocation: answered without a calculation slot
        return _cached(key, session)
    with runs.heavy_slot(check):  # one heavy calculation at a time (shared with Step 2), acquired before allocating
        check()
        if key in _cache:
            return _cached(key, session)
        get_boundary()
        t0 = time.perf_counter()
        aoi = Aoi(west, south, east, north)
        if aoi.empty:
            raise SelectionError("The selection does not overlap the study boundary. Draw a rectangle that "
                                 "includes part of the study area.")
        res = compute(aoi, settings, check)
        check()
        grid, arrays, inside = res["grid"], res["arrays"], res["inside"]
        ca = cell_acres(grid)
        n_inside = int(inside.sum())
        if n_inside == 0:
            raise SelectionError("The selection overlaps the study boundary by less than one 16.4 ft analysis cell.")
        layers_out = []
        for spec in LAYERS:
            n = int(arrays[spec["id"]].sum())
            layers_out.append({"id": spec["id"], "name": spec["name"], "rule": spec["rule"],
                               "color": "#%02x%02x%02x" % spec["rgba"][:3], "alpha": spec["rgba"][3],
                               "cells": n, "acres": n * ca, "fraction": n / n_inside})
        quality = {k: {"cells": int(v.sum()), "acres": int(v.sum()) * ca} for k, v in res["quality"].items()}
        imgs = overlay_images(aoi, grid, arrays)
        check()
        seconds = time.perf_counter() - t0
        run_id = datetime.now().strftime("%Y%m%d-%H%M%S-") + run_hash(key)
        summary = {
            "run_id": run_id,
            "selection": {"west": west, "south": south, "east": east, "north": north},
            "settings": asdict(settings),
            "grid": {"crs": grid.crs.to_string(), "cell_ft": grid.cell, "shape": list(grid.shape),
                     "transform": list(grid.transform)[:6], "dem_window": [grid.window.col_off, grid.window.row_off,
                                                                          grid.window.width, grid.window.height]},
            "aoi": {"cells": n_inside, "acres": n_inside * ca, "cell_acres": ca},
            "layers": [{k: v for k, v in l.items()} for l in layers_out],
            "data_quality": quality,
            "info": res["info"],
            "seconds": round(seconds, 2),
        }
        saved = None
        save_error = None
        try:
            saved = save_results(run_id, grid, arrays, summary)
        except (OSError, rasterio.errors.RasterioError, DataError) as exc:
            save_error = save_error_message(exc)
        for l in layers_out:
            l["image"] = imgs["images"][l["id"]]
        result = {
            **summary,
            "layers": layers_out,
            "draw_order": DRAW_ORDER,
            "bounds": aoi.leaflet_bounds,
            "image_size": imgs["size"],
            "image_downsampled": imgs["downsampled"],
            "saved_to": saved,
            "save_error": save_error,
            "notes": notes(quality, res["info"]),
        }
        _cache[key] = result
        _arrays[key] = {"grid": grid, "arrays": arrays, "inside": inside}
        while len(_cache) > _CACHE_MAX:
            _cache.pop(next(iter(_cache)))
        while len(_arrays) > _CACHE_MAX:
            _arrays.pop(next(iter(_arrays)))
        runs.SESSIONS.register_step1(session, run_id)
        return {**result, "cached": False}


WETLAND_TYPE_FIELD = "WETLAND_TY"  # NWI "WETLAND_TYPE", truncated to 10 characters in the shapefile


@lru_cache(maxsize=4)
def _wetland_types(path_str: str, mtime_ns: int) -> dict:
    """Polygon count per wetland type in the whole wetlands file (attributes only; cached per file version)."""
    info = pyogrio.read_info(path_str)
    if WETLAND_TYPE_FIELD not in info["fields"]:
        return {}
    frame = pyogrio.read_dataframe(path_str, columns=[WETLAND_TYPE_FIELD], read_geometry=False)
    return {str(k): int(v) for k, v in frame[WETLAND_TYPE_FIELD].value_counts().items()}


def wetland_note() -> str:
    """Describe what the wetlands input actually contains, read from the file (not assumed)."""
    path = input_path(FILES["wetlands"])
    try:
        types = _wetland_types(str(path), path.stat().st_mtime_ns)
    except Exception:  # noqa: BLE001  (a note must never fail a run)
        types = {}
    if not types:
        return f"Wetlands: {FILES['wetlands']} has no '{WETLAND_TYPE_FIELD}' field, so its wetland types are not listed."
    total = sum(types.values())
    parts = ", ".join(f"{k} ({v:,})" for k, v in sorted(types.items(), key=lambda kv: -kv[1]))
    text = f"Wetlands: {FILES['wetlands']} has {total:,} polygons: {parts}."
    if not any("freshwater" in k.lower() for k in types):
        text += " It has no freshwater wetland types, so freshwater wetlands are not part of the riparian source."
    return text


def notes(quality, info) -> list:
    """Source-data limitations, always shown with the results."""
    out = [
        wetland_note(),
        "FEMA: only Zone A contributes to riparian areas, as in the notebook; Zones AE, AH and VE are not "
        f"included. Zone A polygons near this selection: {info['fema_zone_a_polygons']}.",
        "Recharge: only hydrologic soil groups exactly A or B count, as in the notebook. Dual groups A/D and B/D "
        "(the most common soils here) are not counted as recharge.",
        "Tree canopy (3.3 ft cells) and land cover (6.6 ft) are sampled onto the 16.4 ft grid by nearest "
        "neighbour, as in the notebook, so each cell takes one source value rather than an average.",
        "Residual pervious areas exclude cells with missing land cover (the notebook would count them as pervious).",
        "Missing tree canopy (stored as 255) is treated as no canopy. The notebook's output counted these cells as "
        "trees/forests because the value passed through its resampling step unchanged.",
    ]
    if quality["dual_hsg"]["cells"]:
        out.append(f"In this selection, {quality['dual_hsg']['acres']:,.1f} acres have dual soil group A/D or B/D.")
    if quality["no_hsg"]["cells"]:
        out.append(f"In this selection, {quality['no_hsg']['acres']:,.1f} acres of soil polygons have no HSG value.")
    for key, label in (("landcover_missing", "land cover"), ("canopy_missing", "tree canopy"),
                       ("slope_missing", "slope")):
        if quality[key]["cells"]:
            out.append(f"Missing {label} data: {quality[key]['acres']:,.1f} acres in this selection "
                       f"(treated as not tree / not steep / not pervious).")
    return out
