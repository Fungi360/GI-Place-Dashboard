# GI PLACE dashboard for Cloud Run (linux/amd64). Inputs come from a separate, dated data image (Dockerfile.data):
#   docker build --platform linux/amd64 --build-arg INPUTS_IMAGE=<data image> -t gi-place .
ARG INPUTS_IMAGE
FROM ${INPUTS_IMAGE} AS inputs

FROM python:3.11-slim
# libexpat1: needed by the GDAL bundled in the rasterio/pyogrio wheels, absent from slim images.
RUN apt-get update && apt-get install -y --no-install-recommends libexpat1 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.lock .
RUN pip install --no-cache-dir -r requirements.lock

# Before the code, so code changes reuse this layer.
COPY --from=inputs /data /data

COPY backend/ backend/
COPY frontend/ frontend/
RUN chmod -R a+rX /app

# GI_PLACE_RESULTS_DIR="": runs are not saved. The container disk is memory, is lost on restart, and /app is read-only
# for the app's user.
ENV GI_PLACE_INPUT_DIR=/data/Inputs \
    GI_PLACE_RESULTS_DIR="" \
    GDAL_CACHEMAX=256 \
    MPLCONFIGDIR=/tmp/matplotlib \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN useradd --create-home --uid 10001 app
USER app

# One worker: sessions, queues and caches live in this process. Cloud Run sets PORT.
CMD ["sh", "-c", "exec python -m uvicorn backend.app:app --host 0.0.0.0 --port ${PORT:-8080} --workers 1"]
