"""GI PLACE prototype web server (Stages A-D, Step 1 existing conditions, Step 2 bioretention feasibility).

Serves the static Leaflet frontend and a small JSON API backed by the prepared inputs.
Run via start.sh, or:  python -m uvicorn backend.app:app --port 8001
"""
import logging
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import config
from .gis import DataError, SelectionError, load_boundary, parse_rectangle, selection_area
from .layers import LAYERS, layer_overlay, list_layers
from . import inputs, runs, step1, step2

logging.basicConfig(level=logging.INFO, format="%(levelname)s:     [gi_place] %(message)s")
log = logging.getLogger("gi_place")


async def health(request):
    """200 when every input that Steps 1 and 2 need is present, else 503. File names only: no server paths."""
    missing = inputs.missing_required()
    return JSONResponse({
        "status": "unavailable" if missing else "ok",
        "input_dir_found": config.INPUT_DIR.is_dir(),
        "boundary_found": config.boundary_path().is_file(),
        "missing_inputs": missing,
    }, status_code=503 if missing else 200)


async def boundary(request):
    try:
        data = load_boundary()
    except DataError as exc:
        log.error("Boundary unavailable: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=503)
    return JSONResponse({**data["geojson"], "metadata": data["metadata"]})


async def selection_area_api(request):
    """POST {west, south, east, north} in WGS84 degrees -> full and inside-boundary acres."""
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Request body must be JSON."}, status_code=400)
    try:
        rect = parse_rectangle(body)
        # Geometry work is CPU-bound; keep it off the event loop.
        result = await run_in_threadpool(selection_area, *rect)
    except SelectionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except DataError as exc:
        log.error("Selection area unavailable: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=503)
    except Exception:
        log.exception("Selection area calculation failed")
        return JSONResponse({"error": "The area calculation failed on the server. See the server log."}, status_code=500)
    return JSONResponse(result)


async def layers_api(request):
    return JSONResponse(list_layers())


async def layer_aoi_api(request):
    """POST {west, south, east, north} -> the layer clipped to that rectangle ∩ the study boundary."""
    layer_id = request.path_params["layer_id"]
    if layer_id not in LAYERS:
        return JSONResponse({"error": f"Unknown layer '{layer_id}'."}, status_code=404)
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Request body must be JSON."}, status_code=400)
    try:
        rect = parse_rectangle(body)
        result = await run_in_threadpool(_bounded_overlay, layer_id, *rect)
    except runs.Busy as exc:
        return busy(exc)
    except SelectionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except DataError as exc:
        log.error("Layer %s unavailable: %s", layer_id, exc)
        return JSONResponse({"error": str(exc)}, status_code=503)
    except Exception:
        log.exception("Layer %s failed", layer_id)
        return JSONResponse({"error": "Preparing this layer failed on the server. See the server log."}, status_code=500)
    return JSONResponse(result)


def _bounded_overlay(layer_id, *rect):
    with runs.overlay_slot():  # at most runs.OVERLAY_RUNNING at a time, runs.OVERLAY_WAITING queued
        return layer_overlay(layer_id, *rect)


def busy(exc):
    return JSONResponse({"error": str(exc), "busy": True}, status_code=503, headers={"Retry-After": "5"})


def session_of(request) -> str:
    """The caller's session id (X-GI-Session header): mandatory on every run and cancel endpoint. Never logged."""
    return runs.validate_session(request.headers.get("x-gi-session"))


async def _cancel(request, module):
    try:
        session = session_of(request)
        body = await request.json()
        token = runs.validate_token(body.get("run_token") if isinstance(body, dict) else None)
    except ValueError:
        return JSONResponse({"error": "Request body must be JSON."}, status_code=400)
    except runs.InvalidSession as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"cancelled": module.cancel(session, token)})


async def step1_settings_api(request):
    return JSONResponse({"settings": step1.settings_info(), "layers": [
        {k: v for k, v in l.items() if k != "file"} for l in step1.LAYERS], "draw_order": step1.DRAW_ORDER})


async def step1_run_api(request):
    """POST {west, south, east, north, settings: {...}, run_token} with header X-GI-Session
    -> the six Step 1 layers for selection ∩ boundary."""
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Request body must be JSON."}, status_code=400)
    try:
        session = session_of(request)
        token = runs.validate_token(body.get("run_token") if isinstance(body, dict) else None)
        rect = parse_rectangle(body)
        settings = step1.Step1Settings.parse(body.get("settings"))
        result = await run_in_threadpool(step1.run, *rect, settings, session, token)
    except runs.InvalidSession as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except runs.Busy as exc:
        return busy(exc)
    except step1.Superseded:
        return JSONResponse({"error": "This run was replaced by a newer request.", "superseded": True}, status_code=409)
    except SelectionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except DataError as exc:
        log.error("Step 1 unavailable: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=503)
    except Exception:
        log.exception("Step 1 run failed")
        return JSONResponse({"error": "The existing-conditions run failed on the server. See the server log."},
                            status_code=500)
    log.info("Step 1 run %s: %.1f s%s", result["run_id"], result["seconds"], " (cached)" if result["cached"] else "")
    return JSONResponse({**result, "run_token": token})


async def step1_cancel_api(request):
    """POST {run_token} with header X-GI-Session: stop that run if it is this session's current Step 1 run
    (it ends at its next checkpoint or leaves the queue). Never affects other sessions."""
    return await _cancel(request, step1)


async def step2_settings_api(request):
    return JSONResponse(step2.settings_info())


async def step2_run_api(request):
    """POST {west, south, east, north, bmp, settings: {...}, step1: {run_id, settings: {...}}}
    -> feasible locations for one BMP in selection ∩ boundary. BMPs that use residual pervious or riparian
    areas need the current Step 1 run for the same selection and Step 1 settings; at-source BMPs need no
    `step1` (it is ignored)."""
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"error": "Request body must be JSON."}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "Request body must be a JSON object."}, status_code=400)
    try:
        session = session_of(request)
        token = runs.validate_token(body.get("run_token"))
        rect = parse_rectangle(body)
        spec = step2.parse_bmp(body.get("bmp"))
        settings = step2.Step2Settings.parse(body.get("settings"), spec["defaults"])
        s1_settings, s1_run_id = None, None
        if spec["step1"]:
            s1 = body.get("step1")
            if not isinstance(s1, dict) or not s1.get("run_id"):
                raise step2.Step1Mismatch("Run existing conditions for this selection first, then run feasibility.")
            s1_settings, s1_run_id = step1.Step1Settings.parse(s1.get("settings")), s1["run_id"]
        result = await run_in_threadpool(step2.run, *rect, body["bmp"], settings, s1_settings, s1_run_id,
                                         session, token)
    except runs.InvalidSession as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except runs.Busy as exc:
        return busy(exc)
    except (step2.Superseded, step1.Superseded):
        return JSONResponse({"error": "This run was replaced by a newer request.", "superseded": True}, status_code=409)
    except step2.Step1Mismatch as exc:
        return JSONResponse({"error": str(exc), "step1_outdated": True}, status_code=409)
    except SelectionError as exc:
        return JSONResponse({"error": str(exc)}, status_code=422)
    except DataError as exc:
        log.error("Step 2 unavailable: %s", exc)
        return JSONResponse({"error": str(exc)}, status_code=503)
    except Exception:
        log.exception("Step 2 run failed")
        return JSONResponse({"error": "The feasibility run failed on the server. See the server log."}, status_code=500)
    log.info("Step 2 run %s (%s): %.1f s%s", result["run_id"], body["bmp"], result["seconds"],
             " (cached)" if result["cached"] else "")
    return JSONResponse({**result, "run_token": token})


async def step2_cancel_api(request):
    """POST {run_token} with header X-GI-Session: stop that run if it is this session's current Step 2 run.
    Never affects other sessions."""
    return await _cancel(request, step2)


class DevStaticFiles(StaticFiles):
    """Static files that the browser must revalidate, so edits show up without a hard refresh."""

    def file_response(self, *args, **kwargs):
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "no-cache"
        return response


@asynccontextmanager
async def lifespan(app):
    log.info("Input folder: %s", config.INPUT_DIR)
    try:
        meta = load_boundary()["metadata"]
        log.info("Boundary loaded: %s, %s, %.1f acres", meta["source_file"], meta["source_crs"], meta["area_acres"])
    except DataError as exc:
        # Keep serving so the page can show the problem instead of a dead connection.
        log.error("Boundary not loaded at startup: %s", exc)
    yield


app = Starlette(
    routes=[
        Route("/api/health", health),
        Route("/api/boundary", boundary),
        Route("/api/selection/area", selection_area_api, methods=["POST"]),
        Route("/api/layers", layers_api),
        Route("/api/layers/{layer_id}/aoi", layer_aoi_api, methods=["POST"]),
        Route("/api/step1/settings", step1_settings_api),
        Route("/api/step1/run", step1_run_api, methods=["POST"]),
        Route("/api/step1/cancel", step1_cancel_api, methods=["POST"]),
        Route("/api/step2/settings", step2_settings_api),
        Route("/api/step2/run", step2_run_api, methods=["POST"]),
        Route("/api/step2/cancel", step2_cancel_api, methods=["POST"]),
        Mount("/", DevStaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend"),
    ],
    middleware=[Middleware(GZipMiddleware, minimum_size=1024)],
    lifespan=lifespan,
)
