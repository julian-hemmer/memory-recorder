# syntax=docker/dockerfile:1
# Targets: api (web + /ingest) and worker (Whisper + LLM pipeline). ARG VARIANT=gpu adds the CUDA 12 libraries.
FROM python:3.12-slim-bookworm AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1 UV_PYTHON_DOWNLOADS=never \
    PATH=/app/.venv/bin:$PATH RECORDER_CONFIG_DIR=/config RECORDER_WEB_DIR=/web
COPY --from=ghcr.io/astral-sh/uv:0.13.13 /uv /usr/local/bin/uv
RUN useradd --create-home --uid 1000 app && mkdir -p /spool /models/whisper && chown -R app /spool /models
WORKDIR /app
COPY pyproject.toml uv.lock ./

FROM base AS api
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY alembic.ini ./
COPY alembic ./alembic
COPY recorder ./recorder
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev
USER app
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && exec uvicorn recorder.api.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'"]

FROM base AS worker
ARG VARIANT=cpu
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra worker $([ "$VARIANT" = gpu ] && echo --extra gpu) --no-install-project
COPY alembic.ini ./
COPY alembic ./alembic
COPY recorder ./recorder
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --extra worker $([ "$VARIANT" = gpu ] && echo --extra gpu)
# where the gpu extra puts cuBLAS / cuDNN (harmless when absent)
ENV LD_LIBRARY_PATH=/app/.venv/lib/python3.12/site-packages/nvidia/cublas/lib:/app/.venv/lib/python3.12/site-packages/nvidia/cudnn/lib \
    HF_HOME=/models/hf
USER app
CMD ["python", "-m", "recorder.worker"]
