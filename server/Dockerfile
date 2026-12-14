# Build from the repository root: docker build -f server/Dockerfile .
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim AS build
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /app/server
COPY server/pyproject.toml server/uv.lock server/version.txt server/README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY server/src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.15-slim-bookworm
RUN useradd --create-home --uid 1000 recorder
COPY --from=build /app/.venv /app/.venv
COPY server/config /app/server/config
COPY web /app/web
ENV PATH=/app/.venv/bin:$PATH \
    RECORDER_CONFIG_DIR=/app/server/config \
    RECORDER_WEB_DIR=/app/web \
    PYTHONUNBUFFERED=1
USER recorder
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')"
CMD ["uvicorn", "recorder.api.main:app", "--host", "0.0.0.0", "--port", "8000"]
