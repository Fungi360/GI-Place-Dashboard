"""Read-only access to the prepared GIS inputs, and selection area calculations.

Area method
-----------
Leaflet rectangles are latitude/longitude boxes. Selections are therefore intersected
with the full-resolution study boundary in geographic coordinates (EPSG:4326), after
densifying the rectangle edges so they follow parallels and meridians, and measured
geodesically on the WGS84 ellipsoid. This is independent of any map projection, so
Web Mercator distortion never enters the result. The study boundary's total area is
measured the same way so all reported acreages are comparable.
"""
import json
import logging
import math
from dataclasses import dataclass
from functools import lru_cache

import geopandas as gpd
from pyproj import Geod
from shapely import prepared
from shapely.geometry import Polygon
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union

from . import config

log = logging.getLogger("gi_place")

SQM_PER_ACRE = 4046.8564224
GEOD = Geod(ellps="WGS84")
AREA_METHOD = "Geodesic area on the WGS84 ellipsoid (full-resolution boundary)"

# Rectangle edges are densified to at most this many degrees between vertices.
DENSIFY_DEG = 0.001
# Reject absurd selections; the study area spans about 0.45 by 0.41 degrees.
MAX_SPAN_DEG = 5.0


class DataError(Exception):
    """A configured input is missing or unusable; the message is shown to the user (no server paths in it)."""


class SelectionError(ValueError):
    """A selection request is invalid; the message is shown to the user."""


@dataclass(frozen=True)
class Boundary:
    geom_wgs84: BaseGeometry          # full resolution, for calculations
    prepared_wgs84: object            # prepared copy for fast containment tests
    display_geojson: dict             # simplified, for drawing only
    metadata: dict


def geodesic_acres(geom: BaseGeometry) -> float:
    """Ellipsoidal area of a lon/lat geometry, in acres."""
    if geom.is_empty:
        return 0.0
    area_m2, _ = GEOD.geometry_area_perimeter(geom)
    return abs(area_m2) / SQM_PER_ACRE


@lru_cache(maxsize=1)
def get_boundary() -> Boundary:
    """Load the project boundary once; restart the server to pick up a changed file."""
    path = config.boundary_path()
    if not config.INPUT_DIR.is_dir():
        log.error("Input folder not found: %s", config.INPUT_DIR)
        raise DataError("Input folder not found. Set GI_PLACE_INPUT_DIR.")
    if not path.is_file():
        log.error("Boundary file not found: %s", path)
        raise DataError(f"Boundary file not found in the input folder: {path.name}")

    try:
        gdf = gpd.read_file(path)
    except Exception as exc:  # pyogrio raises several exception types
        log.error("Could not read %s: %s", path, exc)
        raise DataError(f"Could not read {path.name}. The server log has the details.") from exc

    if gdf.empty:
        raise DataError(f"{path.name} contains no features.")
    if gdf.crs is None:
        raise DataError(f"{path.name} has no coordinate reference system (.prj missing?).")

    full_wgs84 = gdf.to_crs("EPSG:4326")
    geom = unary_union(full_wgs84.geometry.values)
    if not geom.is_valid:
        geom = geom.buffer(0)

    display = gdf[["geometry"]].copy()
    if gdf.crs.is_projected:
        display["geometry"] = display.geometry.simplify(
            config.BOUNDARY_SIMPLIFY_TOLERANCE, preserve_topology=True
        )
    display = display.to_crs("EPSG:4326")
    # 6 decimal places is about 0.1 m, far finer than the simplification tolerance.
    geojson = _round_coords(json.loads(display.to_json(drop_id=True)), 6)

    west, south, east, north = (float(v) for v in geom.bounds)
    epsg = gdf.crs.to_epsg()
    metadata = {
        "source_file": path.name,
        "source_crs": f"EPSG:{epsg}" if epsg else gdf.crs.name,
        "source_crs_name": gdf.crs.name,
        "feature_count": int(len(gdf)),
        "area_acres": round(geodesic_acres(geom), 1),
        "area_method": AREA_METHOD,
        "bounds_wgs84": [west, south, east, north],
        "display_simplify_tolerance": config.BOUNDARY_SIMPLIFY_TOLERANCE,
    }
    return Boundary(geom, prepared.prep(geom), geojson, metadata)


def load_boundary() -> dict:
    b = get_boundary()
    return {"geojson": b.display_geojson, "metadata": b.metadata}


def densified_box(west: float, south: float, east: float, north: float) -> Polygon:
    """A lon/lat rectangle whose edges have vertices at most DENSIFY_DEG apart."""
    nx = max(1, math.ceil((east - west) / DENSIFY_DEG))
    ny = max(1, math.ceil((north - south) / DENSIFY_DEG))
    xs = [west + (east - west) * i / nx for i in range(nx + 1)]
    ys = [south + (north - south) * j / ny for j in range(ny + 1)]
    ring = (
        [(x, south) for x in xs]
        + [(east, y) for y in ys[1:]]
        + [(x, north) for x in reversed(xs[:-1])]
        + [(west, y) for y in reversed(ys[1:-1])]
    )
    return Polygon(ring)


def parse_rectangle(body) -> tuple:
    if not isinstance(body, dict):
        raise SelectionError("Expected a JSON object with west, south, east and north.")
    try:
        west, south, east, north = (float(body[k]) for k in ("west", "south", "east", "north"))
    except (KeyError, TypeError, ValueError):
        raise SelectionError("west, south, east and north must all be numbers.")
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        raise SelectionError("Coordinates must be finite numbers.")
    if not (-180 <= west <= 180 and -180 <= east <= 180 and -90 <= south <= 90 and -90 <= north <= 90):
        raise SelectionError("Coordinates are outside valid longitude/latitude ranges.")
    if not (east > west and north > south):
        raise SelectionError("The rectangle has no area (west must be < east and south < north).")
    if east - west > MAX_SPAN_DEG or north - south > MAX_SPAN_DEG:
        raise SelectionError(f"The rectangle is too large; keep each side under {MAX_SPAN_DEG:g} degrees.")
    return west, south, east, north


def selection_area(west: float, south: float, east: float, north: float) -> dict:
    """Full and inside-boundary acreage for a lon/lat rectangle."""
    boundary = get_boundary()
    rect = densified_box(west, south, east, north)
    full = geodesic_acres(rect)

    if boundary.prepared_wgs84.contains(rect):
        relation, inside = "inside", full
    elif not boundary.prepared_wgs84.intersects(rect):
        relation, inside = "outside", 0.0
    else:
        inside = geodesic_acres(rect.intersection(boundary.geom_wgs84))
        # Guard against floating-point noise; the intersection is a subset of the rectangle.
        inside = min(inside, full)
        relation = "partial" if inside > 0 else "outside"

    return {
        "rectangle": {"west": west, "south": south, "east": east, "north": north},
        "full_acres": full,
        "inside_acres": inside,
        "outside_acres": full - inside,
        "inside_fraction": inside / full if full > 0 else 0.0,
        "relation": relation,
        "method": AREA_METHOD,
    }


def _round_coords(obj, ndigits):
    if isinstance(obj, float):
        return round(obj, ndigits)
    if isinstance(obj, list):
        return [_round_coords(v, ndigits) for v in obj]
    if isinstance(obj, dict):
        return {k: _round_coords(v, ndigits) for k, v in obj.items()}
    return obj
