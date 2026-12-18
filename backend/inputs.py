"""Which files of the input folder the app reads. Used by /api/health and scripts/stage_inputs.py."""
from __future__ import annotations

from . import config, step1, step2
from .layers import LAYERS

SHAPEFILE_REQUIRED = (".shx", ".dbf", ".prj")   # needed beside every .shp
SHAPEFILE_OPTIONAL = (".cpg", ".qix", ".sbn", ".sbx")


def required_files() -> list[str]:
    """Files without which the boundary, Step 1 or Step 2 cannot work, including shapefile companions."""
    names = {config.BOUNDARY_FILE, *step1.FILES.values(), *step2.FILES.values(),
             *(s["file"] for s in step2.SOURCES.values())}
    out = set(names)
    for name in names:
        if name.endswith(".shp"):
            out |= {name[:-4] + ext for ext in SHAPEFILE_REQUIRED}
    return sorted(out)


def missing_required() -> list[str]:
    return [n for n in required_files() if not (config.INPUT_DIR / n).is_file()]


def used_datasets() -> list[str]:
    """Every dataset present in the input folder that the app can read, required or not (map layers, FEMA)."""
    names = {config.BOUNDARY_FILE, *step1.FILES.values(), *step1.OPTIONAL_FILES.values(), *step2.FILES.values(),
             *(s["file"] for s in step2.SOURCES.values())}
    for spec in LAYERS.values():
        first = next((f for f in spec["files"] if (config.INPUT_DIR / f).is_file()), None)
        if first:
            names.add(first)
    return sorted(n for n in names if (config.INPUT_DIR / n).is_file())
