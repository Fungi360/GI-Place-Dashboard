"""Where the notebook reference outputs are. Not versioned; tests that need them are skipped without them."""
import os

from backend import config

# The isolated notebook reproduction for the current inputs (README, "Input datasets"): GI_PLACE_REFERENCE_DIR, else
# data/reference in this repository, else the verification folder beside it.
_in_repo = config.APP_DIR / "data" / "reference"
_beside = config.APP_DIR.parent / "Step2_reference_verification_20261117"
REFERENCE_DIR = os.environ.get("GI_PLACE_REFERENCE_DIR") or str(
    _beside if _beside.is_dir() and not _in_repo.is_dir() else _in_repo)
STEP1_LAYERS = os.path.join(REFERENCE_DIR, "step1_layers_alt_onedrive_soils")
STEP2_OUTPUTS = os.path.join(REFERENCE_DIR, "step2", "alt_onedrive_soils")
