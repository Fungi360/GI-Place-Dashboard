"""Runtime configuration, read from environment variables.

Every setting has a default; override any of them before launching, e.g.
    GI_PLACE_INPUT_DIR=/other/Inputs ./start.sh
"""
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = APP_DIR / "frontend"


def _input_dir() -> Path:
    """GI_PLACE_INPUT_DIR, else data/Inputs in this repository, else Inputs of a GI_Dashboard folder beside it."""
    chosen = os.environ.get("GI_PLACE_INPUT_DIR")
    if chosen:
        return Path(chosen).expanduser()
    in_repo = APP_DIR / "data" / "Inputs"
    beside = APP_DIR.parent / "GI_Dashboard" / "Inputs"
    return beside if beside.is_dir() and not in_repo.is_dir() else in_repo


# Folder of prepared GIS inputs. Read-only: the app never writes here.
INPUT_DIR = _input_dir()
BOUNDARY_FILE = os.environ.get("GI_PLACE_BOUNDARY_FILE", "PROJECT_BOUNDARY.shp")

# Display-only simplification of the boundary outline, in source CRS units
# (US survey feet for EPSG:2882). Area is always computed on the full geometry.
BOUNDARY_SIMPLIFY_TOLERANCE = float(os.environ.get("GI_PLACE_BOUNDARY_SIMPLIFY_FT", "5"))


def boundary_path() -> Path:
    return INPUT_DIR / BOUNDARY_FILE


# Largest riparian or drainage buffer accepted, in feet: a processing limit, not a documented value. Peak memory grows
# with the buffer (measured for the largest selections: 2.3 GiB at 500 ft, 4.0 at 1,000, 4.7 at 5,280).
MAX_BUFFER_FT = float(os.environ.get("GI_PLACE_MAX_BUFFER_FT", "500"))


# Where new Step 1 results are written (clipped GeoTIFFs + summary.json per run). Kept outside the
# data project's Inputs and Outputs, which are never modified. Set GI_PLACE_RESULTS_DIR="" to disable.
_results = os.environ.get("GI_PLACE_RESULTS_DIR", str(APP_DIR / "results"))
RESULTS_DIR = Path(_results).expanduser() if _results else None
