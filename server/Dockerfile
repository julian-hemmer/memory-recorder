# Build from the repository root: docker build -f server/Dockerfile .
# Targets: `server` (default: web UI and /ingest) and `worker` (Whisper). VARIANT=gpu adds the CUDA libraries.
# All stages use the same Python image: the virtualenvs built in the first ones run in the others.
# Upgrading Python is a deliberate change (every FROM python line + requires-python), not a Dependabot bump.
FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.15 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv UV_PYTHON_DOWNLOADS=never
WORKDIR /app/server
COPY server/pyproject.toml server/uv.lock server/version.txt server/README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY server/src ./src
RUN uv sync --locked --no-dev --no-editable

FROM build AS build-worker
ARG VARIANT=cpu
RUN uv sync --locked --no-dev --no-editable --extra worker $([ "$VARIANT" = gpu ] && echo "--extra gpu")

FROM python:3.12-slim-bookworm AS worker
# /models keeps the downloaded models; created here so that the volume belongs to the user
RUN useradd --create-home --uid 1000 recorder && install -d -o recorder -g recorder /models
COPY --from=build-worker /app/.venv /app/.venv
COPY server/config /app/server/config
# LD_LIBRARY_PATH: where the gpu extra puts cuBLAS and cuDNN
ENV PATH=/app/.venv/bin:$PATH \
    RECORDER_CONFIG_DIR=/app/server/config \
    HF_HOME=/models \
    LD_LIBRARY_PATH=/app/.venv/lib/python3.12/site-packages/nvidia/cublas/lib:/app/.venv/lib/python3.12/site-packages/nvidia/cudnn/lib \
    PYTHONUNBUFFERED=1
USER recorder
CMD ["python", "-m", "recorder.worker"]

FROM python:3.12-slim-bookworm AS server
RUN useradd --create-home --uid 1000 recorder
COPY --from=build /app/.venv /app/.venv
COPY server/config /app/server/config
COPY server/alembic.ini /app/server/alembic.ini
COPY server/migrations /app/server/migrations
COPY web /app/web
ENV PATH=/app/.venv/bin:$PATH \
    RECORDER_CONFIG_DIR=/app/server/config \
    RECORDER_WEB_DIR=/app/web \
    PYTHONUNBUFFERED=1
USER recorder
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')"
CMD ["uvicorn", "recorder.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
