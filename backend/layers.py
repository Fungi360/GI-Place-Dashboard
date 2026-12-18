"""GIS input overlays clipped to the area of interest (AOI = selected rectangle ∩ study boundary).

Layer definitions, colours, stretches and legends follow the interactive map-preview helper in
00_PLACE_Download_and_Prepare_Inputs_EPSG2882_Interactive_Maps.ipynb (PLACE_MAP_LAYERS,
PLACE_HSG_COLORS, _place_rgba_for_raster, _place_vector_group). Differences from the notebook:
  * only the AOI is read from disk (windowed raster reads, bounding-box vector reads);
  * colour stretch percentiles are computed within the AOI rather than the whole dataset;
  * vectors with up to MAX_GEOJSON_FEATURES features stay clickable GeoJSON (notebook: 1200).

Inputs are opened read-only and never modified.
"""
import base64
import io
import json
import logging
import math
from functools import lru_cache
from pathlib import Path

import numpy as np
import pyogrio
import rasterio
from matplotlib import colormaps
from matplotlib.colors import to_hex, to_rgb
from PIL import Image
from pyproj import Transformer
from rasterio.enums import Resampling
from rasterio.features import geometry_mask, rasterize
from rasterio.transform import from_bounds
from rasterio.warp import reproject
from rasterio.windows import Window, from_bounds as window_from_bounds
import shapely
from shapely.geometry import mapping

from . import config
from .gis import DataError, SelectionError, densified_box, get_boundary

log = logging.getLogger("gi_place")

SRC_CRS = "EPSG:2882"
WEB_MERCATOR = "EPSG:3857"
MAX_OUTPUT_PX = 1600            # longest side of a raster overlay image
MAX_GEOJSON_FEATURES = 5000     # above this, vectors become a rasterized coverage overview
MAX_GEOJSON_VERTICES = 250_000  # ... or above this many vertices after display simplification
DISPLAY_TOLERANCE_PX = 4000     # vector display simplification: AOI extent / this (never coarser on screen)
STATS_ROWS = 512                # rows read at a time for overlay statistics (bounds memory)
MAX_SOURCE_PIXELS = 192_000_000 # cap on source samples read for one overlay (NAIP: ~5 x 5 miles)

# From the notebook's PLACE_MAP_LAYERS (entries whose files exist in Inputs are offered).
LAYERS = {
    "dem": {"name": "LiDAR DEM", "files": ["DEM.tif"], "kind": "continuous", "cmap": "terrain", "units": "m"},
    "slope": {"name": "Slope", "files": ["Slope.tif", "slope.tif"], "kind": "continuous", "cmap": "YlOrBr", "units": "%"},
    "drainage": {"name": "Natural drainage", "files": ["Natural_Drain_Line_300000.shp"], "kind": "vector",
                 "color": "#00d7ff", "fields": {"STRM_VAL": "Stream value"}},
    "naip": {"name": "NAIP 2023 imagery (RGB)", "files": ["GeoAI/NAIP_Training/LeeCounty_NAIP_2023.tif",
                                                         "GeoAI/NAIP_Training/Bonita_NAIP_2023.tif"], "kind": "rgb"},
    "buildings": {"name": "Building footprints", "files": ["building_footprints.shp"], "kind": "vector", "color": "#ffb14e",
                  "fields": {"BldgDescri": "Description", "BldgUseTyp": "Use type", "MaxStories": "Stories",
                             "ActualYear": "Year built", "ActualArea": "Actual area"}},
    "groundwater": {"name": "Groundwater depth (SAS)", "files": ["Water_Depth_SAS.tif"], "kind": "continuous",
                    "cmap": "viridis", "units": "source units"},
    "wetlands": {"name": "NWI wetlands", "files": ["wetlands.shp"], "kind": "vector", "color": "#00b8a9",
                 "fields": {"WETLAND_TY": "Wetland type", "ATTRIBUTE": "NWI code", "ACRES": "Acres (source)"}},
    "floodplain": {"name": "FEMA floodplains", "files": ["fema_floodplains.shp"], "kind": "vector", "color": "#478bff",
                   "fields": {"FLD_ZONE": "Flood zone", "ZONE_SUB": "Zone subtype", "SFHA_TF": "Special flood hazard area",
                              "STAT_BFE": "Base flood elevation"}},
    "soil": {"name": "Hydrologic soil groups", "files": ["Soil_HSG.shp"], "kind": "soil", "color": "#d98f3a",
             "fields": {"MUSYM": "Map unit symbol", "MUKEY": "Map unit key"}},
    "ksat": {"name": "Saturated conductivity (Ksat)", "files": ["Ksat_inch.tif"], "kind": "continuous", "cmap": "plasma", "units": "in/hr"},
    "rainfall": {"name": "Design rainfall (24-hr, 2-yr)", "files": ["RF_24hr_2yr_Grid.tif"], "kind": "continuous", "cmap": "Blues", "units": "in"},
}
# Notebook layers not offered as input overlays. Each is reported as missing from Inputs only while
# none of its files exists (land cover and tree canopy are used by Step 1; the binary rasters, from the
# sponsor since Nov 17 2026, by Step 2).
NOT_PREPARED = {
    "landcover": ("NAIP classified land cover", ["landcover_NAIP_Coded1.tif"]),
    "tree_fc": ("Fractional tree canopy", ["Tree_Canopy_Final.tif"]),
    "open_water": ("NAIP open-water polygons", []),
    "binary": ("Binary buildings / parking-roads / impervious rasters",
               ["buildings.tif", "Imp_Praking_Roads.tif", "Imp_combined.tif"]),
}
PLACE_HSG_COLORS = {"A": "#53a65c", "B": "#e7d94c", "C": "#e89535", "D": "#d55b4c",
                    "A/D": "#4ba8ba", "B/D": "#9974b7", "C/D": "#ad608f"}
# The notebook looks for these HSG fields; this Soil_HSG.shp stores the group in "hy".
HSG_FIELDS = ("hydgrpdcd", "hydgrp", "hsg", "hydrologic", "hydrologic_group", "hy")

_to_src = Transformer.from_crs("EPSG:4326", SRC_CRS, always_xy=True)
_to_merc = Transformer.from_crs("EPSG:4326", WEB_MERCATOR, always_xy=True)
_src_to_ll = Transformer.from_crs(SRC_CRS, "EPSG:4326", always_xy=True)
_src_to_merc = Transformer.from_crs(SRC_CRS, WEB_MERCATOR, always_xy=True)


def _project(geom, transformer):
    return shapely.transform(geom, lambda c: np.column_stack(transformer.transform(c[:, 0], c[:, 1])))


def layer_path(layer_id) -> Path | None:
    for f in LAYERS[layer_id]["files"]:
        p = config.INPUT_DIR / f
        if p.is_file():
            return p
    return None


def list_layers() -> dict:
    out = []
    for lid, spec in LAYERS.items():
        p = layer_path(lid)
        out.append({"id": lid, "name": spec["name"], "kind": spec["kind"],
                    "group": "raster" if spec["kind"] in ("continuous", "rgb") else "vector",
                    "available": p is not None, "file": p.name if p else spec["files"][0],
                    "units": spec.get("units")})
    missing = [name for name, files in NOT_PREPARED.values()
               if not any((config.INPUT_DIR / f).is_file() for f in files)]
    return {"layers": out, "not_prepared": missing}


# ---------------------------------------------------------------- AOI geometry
class Aoi:
    """Selected rectangle intersected with the full-resolution study boundary."""

    def __init__(self, west, south, east, north):
        self.rect_ll = (west, south, east, north)
        rect_src = _project(densified_box(west, south, east, north), _to_src)
        boundary_src = _boundary_src()
        self.geom_src = rect_src.intersection(boundary_src)
        self.empty = self.geom_src.is_empty or self.geom_src.area == 0
        mx0, my0 = _to_merc.transform(west, south)
        mx1, my1 = _to_merc.transform(east, north)
        self.merc_bounds = (mx0, my0, mx1, my1)
        # Leaflet ImageOverlay bounds: the lat/lon rectangle maps exactly onto this Mercator box.
        self.leaflet_bounds = [[south, west], [north, east]]

    def geom_merc(self):
        return _project(_project(self.geom_src, _src_to_ll), _to_merc)


@lru_cache(maxsize=1)
def _boundary_src():
    # The boundary is loaded in WGS84 by gis.get_boundary(); re-read the original here so
    # clipping against source-CRS data uses the untransformed geometry.
    import geopandas as gpd
    gdf = gpd.read_file(config.boundary_path())
    if gdf.crs is None or gdf.crs.to_epsg() != 2882:
        gdf = gdf.to_crs(SRC_CRS)
    return shapely.union_all(gdf.geometry.values)


# ---------------------------------------------------------------- rasters
def _output_shape(aoi, native_m):
    mx0, my0, mx1, my1 = aoi.merc_bounds
    lat = math.radians((aoi.rect_ll[1] + aoi.rect_ll[3]) / 2)
    # One output pixel ~ one native pixel (Web Mercator metres are stretched by 1/cos(lat)).
    px = native_m / math.cos(lat)
    w, h = (mx1 - mx0) / px, (my1 - my0) / px
    scale = min(1.0, MAX_OUTPUT_PX / max(w, h))
    return max(1, round(w * scale)), max(1, round(h * scale)), scale < 1.0


def _encode_png(rgba) -> str:
    buf = io.BytesIO()
    Image.fromarray(rgba, "RGBA").save(buf, format="PNG", compress_level=6)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _aoi_mask_merc(aoi, shape, transform):
    """True where an output pixel lies inside the AOI."""
    return ~geometry_mask([mapping(aoi.geom_merc())], out_shape=shape, transform=transform, all_touched=False)


def _src_window(ds, aoi):
    minx, miny, maxx, maxy = aoi.geom_src.bounds
    win = window_from_bounds(minx, miny, maxx, maxy, transform=ds.transform)
    c0, r0 = math.floor(win.col_off), math.floor(win.row_off)
    c1, r1 = math.ceil(win.col_off + win.width), math.ceil(win.row_off + win.height)
    return Window(c0, r0, c1 - c0, r1 - r0).intersection(Window(0, 0, ds.width, ds.height))


def _native_stats(ds, aoi):
    """Statistics from native-resolution cells whose centres fall inside the AOI. Read in strips, so that only the
    values inside the AOI are held in memory, not the whole window with its masks."""
    try:
        win = _src_window(ds, aoi)
    except rasterio.errors.WindowError:
        return None, 0, 0
    shape, total, parts = mapping(aoi.geom_src), 0, []
    top, height = int(win.row_off), int(win.height)
    for row in range(top, top + height, STATS_ROWS):
        strip = Window(win.col_off, row, win.width, min(STATS_ROWS, top + height - row))
        data = ds.read(1, window=strip, masked=True)
        inside = ~geometry_mask([shape], out_shape=data.shape, transform=ds.window_transform(strip))
        total += int(inside.sum())
        part = data.data[inside & ~np.ma.getmaskarray(data)]
        parts.append(part[np.isfinite(part)])
    vals = np.concatenate(parts) if parts else np.empty(0)
    del parts
    if vals.size == 0:
        return None, 0, total
    stats = {"min": float(vals.min()), "max": float(vals.max()), "mean": float(vals.mean())}
    p2, p50, p98 = np.percentile(vals, [2, 50, 98], overwrite_input=True)  # reorders vals: keep last
    stats.update({"p2": float(p2), "median": float(p50), "p98": float(p98)})
    return stats, int(vals.size), total


def _raster_overlay(layer_id, spec, path, aoi):
    with rasterio.open(path) as ds:
        if ds.crs is None:
            raise DataError(f"{path.name} has no CRS.")
        try:
            win = _src_window(ds, aoi)
        except rasterio.errors.WindowError:
            win = None
        if win is None or win.width <= 0 or win.height <= 0:
            return {"type": "empty", "message": "The raster does not extend over this area."}
        bands = 3 if spec["kind"] == "rgb" else 1
        if win.width * win.height * bands > MAX_SOURCE_PIXELS:
            side_mi = math.sqrt(MAX_SOURCE_PIXELS / bands) * ds.res[0] / 5280
            raise SelectionError(f"The selection is too large for {spec['name']} at its {ds.res[0]:.1f} ft resolution. "
                                 f"Draw a selection up to about {side_mi:.1f} × {side_mi:.1f} miles.")
        native_m = ds.res[0] * 0.3048006096  # US survey feet -> metres
        w, h, downsampled = _output_shape(aoi, native_m)
        mx0, my0, mx1, my1 = aoi.merc_bounds
        dst_tr = from_bounds(mx0, my0, mx1, my1, w, h)
        inside = _aoi_mask_merc(aoi, (h, w), dst_tr)
        resampling = Resampling.average if downsampled else Resampling.nearest
        info = {"source_file": path.name, "native_resolution_ft": round(ds.res[0], 3),
                "output_size": [w, h], "resampled": "average (downsampled for display)" if downsampled
                else "nearest (one image pixel per source cell or finer)"}

        if spec["kind"] == "rgb":
            rgb = np.zeros((3, h, w), dtype=np.float32)
            for i in range(min(3, ds.count)):
                reproject(rasterio.band(ds, i + 1), rgb[i], src_transform=ds.transform, src_crs=ds.crs,
                          src_nodata=ds.nodata, dst_transform=dst_tr, dst_crs=WEB_MERCATOR, dst_nodata=0,
                          resampling=resampling)
            valid = np.any(rgb > 0, axis=0) & inside
            rgba = np.zeros((h, w, 4), dtype=np.uint8)
            rgba[..., :3] = np.clip(np.moveaxis(rgb, 0, -1), 0, 255).astype(np.uint8)
            rgba[..., 3] = np.where(valid, 255, 0)
            cover = float(valid.sum()) / max(1, int(inside.sum()))
            return {"type": "image", "image": _encode_png(rgba), "bounds": aoi.leaflet_bounds,
                    "legend": {"kind": "rgb", "label": "True-colour imagery (bands 1–3)"},
                    "coverage": {"valid_fraction": cover}, **info}

        arr = np.full((h, w), np.nan, dtype=np.float32)
        reproject(rasterio.band(ds, 1), arr, src_transform=ds.transform, src_crs=ds.crs, src_nodata=ds.nodata,
                  dst_transform=dst_tr, dst_crs=WEB_MERCATOR, dst_nodata=np.nan, resampling=resampling)
        stats, n_valid, n_total = _native_stats(ds, aoi)

    valid = np.isfinite(arr) & inside
    cover = n_valid / n_total if n_total else 0.0
    if stats is None or not valid.any():
        return {"type": "empty", "coverage": {"valid_fraction": 0.0},
                "message": "No valid data inside this selection.", **info}
    lo, hi = stats["p2"], stats["p98"]
    if not hi > lo:
        lo, hi = stats["min"], stats["max"]
    if hi <= lo:
        hi = lo + 1.0
    cmap = colormaps[spec["cmap"]]
    x = np.clip((np.nan_to_num(arr, nan=lo) - lo) / (hi - lo), 0, 1)
    rgba = (cmap(x) * 255).astype(np.uint8)
    rgba[..., 3] = np.where(valid, 205, 0)  # notebook preview alpha
    return {"type": "image", "image": _encode_png(rgba), "bounds": aoi.leaflet_bounds,
            "legend": {"kind": "gradient", "gradient": [to_hex(cmap(t)) for t in np.linspace(0, 1, 7)],
                       "min": lo, "max": hi, "units": spec.get("units", ""),
                       "note": "Colour stretch: 2nd to 98th percentile within this selection"},
            "stats": stats, "units": spec.get("units", ""),
            "coverage": {"valid_fraction": cover, "valid_cells": n_valid, "cells": n_total}, **info}


# ---------------------------------------------------------------- vectors
def _hsg_field(columns):
    lower = {c.lower(): c for c in columns}
    return next((lower[f] for f in HSG_FIELDS if f in lower), None)


def _vector_overlay(layer_id, spec, path, aoi):
    info = pyogrio.read_info(path)
    fields = [f for f in spec.get("fields", {}) if f in info["fields"]]
    hsg = _hsg_field(info["fields"]) if spec["kind"] == "soil" else None
    columns = fields + ([hsg] if hsg and hsg not in fields else [])
    frame = pyogrio.read_dataframe(path, bbox=tuple(aoi.geom_src.bounds), columns=columns)
    if frame.crs is None:
        raise DataError(f"{path.name} has no CRS.")
    frame = frame[frame.geometry.notna() & ~frame.geometry.is_empty]
    if frame.crs.to_epsg() != 2882:
        frame = frame.to_crs(SRC_CRS)
    clip = aoi.geom_src
    shapely.prepare(clip)
    frame = frame[shapely.intersects(clip, frame.geometry.values)].copy()
    count = int(len(frame))
    base = {"source_file": path.name, "feature_count": count, "fields": {f: spec["fields"].get(f, f) for f in fields}}

    if count == 0:
        return {"type": "empty", "message": _empty_message(layer_id), **base}

    if spec["kind"] == "soil" and hsg:
        codes = frame[hsg].fillna("").astype(str).str.upper().str.strip()
        frame["_class"] = codes.where(codes.isin(list(PLACE_HSG_COLORS)), "")
        frame["_color"] = frame["_class"].map(PLACE_HSG_COLORS).fillna("#bdbdbd")
        frame = frame.rename(columns={hsg: "HSG"})
        base["fields"] = {"HSG": "Hydrologic soil group", **base["fields"]}
        present = [k for k in PLACE_HSG_COLORS if (frame["_class"] == k).any()]
        legend = {"kind": "categories", "items": [[PLACE_HSG_COLORS[k], f"HSG {k}"] for k in present]}
        if (frame["_class"] == "").any():
            legend["items"].append(["#bdbdbd", "No HSG value"])
    else:
        frame["_color"] = spec["color"]
        legend = {"kind": "categories", "items": [[spec["color"], spec["name"]]]}

    if count > MAX_GEOJSON_FEATURES:
        return _rasterized_overview(frame, aoi, legend, base, f"{count:,} features are")

    # Display-only simplification scaled to the selection (about 1 ft for a ~0.7 mile site),
    # then clip to the AOI; only features crossing its edge need cutting.
    minx, miny, maxx, maxy = clip.bounds
    tol = max(0.5, max(maxx - minx, maxy - miny) / DISPLAY_TOLERANCE_PX)
    geoms = shapely.simplify(frame.geometry.values, tol, preserve_topology=True)
    crossing = ~shapely.contains_properly(clip, geoms)
    if crossing.any():
        geoms[crossing] = shapely.intersection(geoms[crossing], clip)
    frame["geometry"] = geoms
    frame = frame[~frame.geometry.is_empty]
    base["feature_count"] = count = int(len(frame))
    base["display_simplify_ft"] = round(tol, 2)
    if count == 0:
        return {"type": "empty", "message": _empty_message(layer_id), **base}
    vertices = int(shapely.get_num_coordinates(frame.geometry.values).sum())
    if vertices > MAX_GEOJSON_VERTICES:
        return _rasterized_overview(frame, aoi, legend, base, f"These {count:,} features ({vertices:,} vertices) are")

    out = frame.to_crs("EPSG:4326")
    gj = json.loads(out.to_json(drop_id=True, na="drop"))
    _round(gj, 6)
    return {"type": "geojson", "geojson": gj, "legend": legend,
            "style": {"weight": 1.5 if info["geometry_type"].endswith("Polygon") else 2.5,
                      "fillOpacity": 0.32}, **base}


def _rasterized_overview(frame, aoi, legend, base, what):
    """Too much detail for the browser: rasterize, as the notebook does for large layers.

    Geometries are not cut to the AOI; the image is masked to it instead. Features smaller than
    about two output pixels (most buildings at this scale) are burned by the pixels containing their
    vertices, which is vectorized and far faster than rasterizing each polygon; larger features are
    rasterized normally (all_touched, as in the notebook).
    """
    w, h, _ = _output_shape(aoi, 1.5)  # ~1.5 m ground pixels, capped at MAX_OUTPUT_PX
    mx0, my0, mx1, my1 = aoi.merc_bounds
    tr = from_bounds(mx0, my0, mx1, my1, w, h)
    colors = list(dict.fromkeys(frame["_color"]))
    idx = {c: i + 1 for i, c in enumerate(colors)}
    codes = frame["_color"].map(idx).to_numpy(dtype=np.uint8)
    geoms = frame.geometry.values

    # Output pixel size expressed in source units (approximate, for the small/large split only).
    px_src = _rect_width_src(aoi) / w
    bnds = shapely.bounds(geoms)
    small = np.maximum(bnds[:, 2] - bnds[:, 0], bnds[:, 3] - bnds[:, 1]) < 2 * px_src

    burned = np.zeros((h, w), dtype=np.uint8)
    if (~small).any():
        large = shapely.transform(geoms[~small], lambda c: np.column_stack(_src_to_merc.transform(c[:, 0], c[:, 1])))
        burned = rasterize(zip(large, codes[~small].tolist()), out_shape=(h, w), transform=tr,
                           fill=0, all_touched=True, dtype="uint8")
    if small.any():
        coords, owner = shapely.get_coordinates(geoms[small], return_index=True)
        x, y = _src_to_merc.transform(coords[:, 0], coords[:, 1])
        col = np.floor((np.asarray(x) - mx0) / (mx1 - mx0) * w).astype(np.int64)
        row = np.floor((my1 - np.asarray(y)) / (my1 - my0) * h).astype(np.int64)
        ok = (col >= 0) & (col < w) & (row >= 0) & (row < h)
        burned[row[ok], col[ok]] = codes[small][owner[ok]]
    burned[~_aoi_mask_merc(aoi, (h, w), tr)] = 0

    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    for c, i in idx.items():
        m = burned == i
        rgba[m, :3] = np.rint(np.array(to_rgb(c)) * 255).astype(np.uint8)
        rgba[m, 3] = 210
    return {"type": "image", "image": _encode_png(rgba), "bounds": aoi.leaflet_bounds, "legend": legend,
            "overview": True,
            "message": f"{what} too detailed to draw individually, so this is a rasterized coverage overview "
                       f"without clickable details. Draw a smaller selection to inspect individual features.", **base}


def _rect_width_src(aoi):
    """Width of the selected rectangle in source units (feet), along its centre latitude."""
    w, s, e, n = aoi.rect_ll
    lat = (s + n) / 2
    x0, _ = _to_src.transform(w, lat)
    x1, _ = _to_src.transform(e, lat)
    return abs(x1 - x0)


def _round(obj, nd):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "coordinates":
                obj[k] = _round_list(v, nd)
            else:
                _round(v, nd)
    elif isinstance(obj, list):
        for v in obj:
            _round(v, nd)


def _round_list(v, nd):
    return [_round_list(x, nd) for x in v] if isinstance(v, list) else round(v, nd)


# ---------------------------------------------------------------- dataset-wide notes
@lru_cache(maxsize=None)
def dataset_notes(layer_id) -> list:
    """Coverage facts about the whole dataset (not just the AOI), measured from the data."""
    spec, path = LAYERS[layer_id], layer_path(layer_id)
    notes = []
    if path is None:
        return notes
    if spec["kind"] == "continuous":
        with rasterio.open(path) as ds:
            n = 600
            a = ds.read(1, out_shape=(n, n), resampling=Resampling.nearest)
            tr = ds.transform * ds.transform.scale(ds.width / n, ds.height / n)
            inb = ~geometry_mask([mapping(_boundary_src())], (n, n), tr)
            valid = np.isfinite(a) & (a != ds.nodata if ds.nodata is not None else True)
            frac = (valid & inb).sum() / max(1, inb.sum())
        if frac < 0.995:
            notes.append(f"This dataset has values for about {frac * 100:.0f}% of the study area.")
        if layer_id == "groundwater":
            notes.append("Units are not documented in the preparation notebook (values are whole numbers).")
    elif layer_id == "drainage":
        n = _vector_summary(layer_id)["features"]
        notes.append(f"This file has {n:,} drainage lines for the whole study area. They are main flow paths derived "
                     "from a DEM, not every channel or ditch, so many selections contain none.")
    elif layer_id == "wetlands":
        info = _vector_summary(layer_id)
        types = info["types"]
        if len(types) <= 3:
            notes.append(f"This file has {info['features']:,} polygons and contains only "
                         + ", ".join(sorted(types)) + " features. Other NWI wetland types (for example freshwater "
                         "forested, emergent or riverine wetlands) are not in it, so wetlands may be under-represented. "
                         "An empty result means no features from this file, not that the area has no wetlands.")
    return notes


@lru_cache(maxsize=None)
def _vector_summary(layer_id) -> dict:
    """Feature count and (for wetlands) wetland types of the whole file, measured from the data."""
    path = layer_path(layer_id)
    info = pyogrio.read_info(path)
    types = []
    if "WETLAND_TY" in info["fields"]:
        col = pyogrio.read_dataframe(path, columns=["WETLAND_TY"], read_geometry=False)["WETLAND_TY"]
        types = sorted(col.dropna().unique().tolist())
    return {"features": int(info["features"]), "types": types}


def _empty_message(layer_id) -> str:
    """'No features' plus a short, data-derived reason for layers whose source files are sparse."""
    msg = "No features inside this selection."
    if layer_id == "drainage":
        n = _vector_summary(layer_id)["features"]
        msg += f" The file has only {n:,} main drainage lines for the whole study area."
    elif layer_id == "wetlands":
        types = _vector_summary(layer_id)["types"]
        if len(types) <= 3:
            msg += (" The current file contains only " + ", ".join(types) +
                    " features; other wetland types may be missing.")
    return msg


# ---------------------------------------------------------------- entry point
# Results include encoded images (up to a few MB each), so keep the cache small.
@lru_cache(maxsize=16)
def layer_overlay(layer_id, west, south, east, north) -> dict:
    if layer_id not in LAYERS:
        raise SelectionError(f"Unknown layer '{layer_id}'.")
    spec, path = LAYERS[layer_id], layer_path(layer_id)
    if path is None:
        raise DataError(f"{spec['name']} is not available: {spec['files'][0]} was not found in the input folder.")
    get_boundary()  # raises DataError if the boundary is unavailable
    aoi = Aoi(west, south, east, north)
    common = {"layer": layer_id, "name": spec["name"], "notes": dataset_notes(layer_id)}
    if aoi.empty:
        return {**common, "type": "empty",
                "message": "The selection does not overlap the study boundary, so there is nothing to show."}
    try:
        if spec["kind"] in ("continuous", "rgb"):
            result = _raster_overlay(layer_id, spec, path, aoi)
        else:
            result = _vector_overlay(layer_id, spec, path, aoi)
    except (SelectionError, DataError):
        raise
    except (rasterio.errors.RasterioError, pyogrio.errors.DataSourceError, OSError) as exc:
        log.error("Could not read %s: %s", path, exc)
        raise DataError(f"Could not read {path.name}. The server log has the details.") from exc
    return {**common, **result}
