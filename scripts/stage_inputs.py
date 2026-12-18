#!/usr/bin/env python3
"""Copy only the input files the app reads into a new folder, ready to build the data image (README, Hosting).

    .venv/bin/python scripts/stage_inputs.py /path/outside/repo/gi-inputs --recompress

Creates <out>/Inputs, <out>/manifest.json (sizes and SHA-256) and <out>/Dockerfile. The input folder is only read.
NAIP imagery (about 6 GB, one optional map layer) is left out unless --with-naip is given.
--recompress rewrites the large float rasters losslessly; every pixel and the georeferencing are compared afterwards.
"""
import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

import numpy as np
import rasterio

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
from backend import config, inputs  # noqa: E402


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 22):
            h.update(chunk)
    return h.hexdigest()


def companions(name: str) -> list[str]:
    if not name.endswith(".shp"):
        return [name]
    exts = inputs.SHAPEFILE_REQUIRED + inputs.SHAPEFILE_OPTIONAL
    return [name] + [name[:-4] + e for e in exts if (config.INPUT_DIR / (name[:-4] + e)).is_file()]


def recompress(src: Path, dst: Path) -> bool:
    """Write a smaller lossless copy of a single-band float32 raster. False: not such a raster, or not smaller."""
    with rasterio.open(src) as a:
        if a.count != 1 or a.dtypes[0] != "float32":
            return False
        data, profile, tags, band_tags = a.read(1), dict(a.profile), a.tags(), a.tags(1)
    profile.update(driver="GTiff", compress="deflate", predictor=3, tiled=True, blockxsize=256, blockysize=256)
    with rasterio.open(dst, "w", **profile) as b:
        b.write(data, 1)
        b.update_tags(**tags)
        b.update_tags(1, **band_tags)
    with rasterio.open(src) as a, rasterio.open(dst) as b:
        same = (a.crs == b.crs and a.transform == b.transform and a.shape == b.shape and a.nodata == b.nodata
                and np.array_equal(data, b.read(1), equal_nan=True))
    if not same:
        raise SystemExit(f"{src.name}: the recompressed copy differs from the original. Stopped.")
    if dst.stat().st_size >= src.stat().st_size:
        dst.unlink()
        return False
    return True


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path, help="new or empty folder outside this repository and the input folder")
    ap.add_argument("--recompress", action="store_true")
    ap.add_argument("--with-naip", action="store_true")
    args = ap.parse_args()

    out, source = args.out.expanduser().resolve(), config.INPUT_DIR.resolve()
    for folder, what in ((REPO, "this repository"), (source, "the input folder")):
        if out == folder or folder in out.parents:
            ap.error(f"the output folder must be outside {what}")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        ap.error("the output folder must be new or empty")
    missing = inputs.missing_required()
    if missing:
        ap.error("required inputs are missing: " + ", ".join(missing))

    entries = []
    for dataset in inputs.used_datasets():
        if dataset.startswith("GeoAI/") and not args.with_naip:
            print(f"skipped  {dataset} (use --with-naip to include it)")
            continue
        for name in companions(dataset):
            src, dst = source / name, out / "Inputs" / name
            dst.parent.mkdir(parents=True, exist_ok=True)
            changed = args.recompress and name.endswith(".tif") and recompress(src, dst)
            if not changed:
                shutil.copyfile(src, dst)
            dst.chmod(0o644)  # the container reads these as a non-root user
            entries.append({"file": name, "bytes": dst.stat().st_size, "sha256": sha256(dst),
                            "source_bytes": src.stat().st_size, "source_sha256": sha256(src),
                            "recompressed": changed})
            if not changed and entries[-1]["sha256"] != entries[-1]["source_sha256"]:
                raise SystemExit(f"{name}: the copy differs from the original. Stopped.")
            print(f"{'smaller ' if changed else 'copied  '} {name}  {dst.stat().st_size / 1e6:,.1f} MB")
    for folder in [out / "Inputs", *(p for p in (out / "Inputs").rglob("*") if p.is_dir())]:
        folder.chmod(0o755)
    (out / "manifest.json").write_text(json.dumps({"files": entries}, indent=2) + "\n")
    (out / "manifest.json").chmod(0o644)
    shutil.copyfile(REPO / "Dockerfile.data", out / "Dockerfile")
    print(f"\n{len(entries)} files, {sum(e['bytes'] for e in entries) / 1e9:.2f} GB in {out}")


if __name__ == "__main__":
    main()
