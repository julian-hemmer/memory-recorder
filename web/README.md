# web

Server-rendered web UI: Jinja templates and HTMX, served by the server (`server/src/recorder/api/`).
[htmx](https://htmx.org) and [Pico CSS](https://picocss.com) are vendored in `static/` so the UI works without
Internet access. The UI is in French; code and comments are in English.

Run it with the server: `cd server && uv run uvicorn recorder.api.main:app --reload`, then open http://localhost:8000.
