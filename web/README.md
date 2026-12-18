# web

Server-rendered web UI: Jinja templates and HTMX, served by the server (`server/src/recorder/api/`).
[htmx](https://htmx.org) and [Pico CSS](https://picocss.com) are vendored in `static/` so the UI works without
Internet access. The UI is in French; code and comments are in English.

Run it with the server: `cd server && uv run uvicorn recorder.api.main:app --reload`, then open http://localhost:8000.

## Pages

| URL | Template | Shows |
|---|---|---|
| `/login` (POST: log in), `/logout` (POST) | `login.html` | the password form; every other page redirects here without a session ([server/README.md](../server/README.md#web-ui-login)) |
| `/devices` (POST `/devices/{id}/mute`, `/devices/{id}/sleep`) | `devices.html` | whether the pin is recording and in touch (last seen, battery, buffer, dropped chunks), a mute toggle and "sleep until HH:MM"; the relay passes both on with the next `/ingest` answer |
| `/`, `/?day=2026-12-16` | `day.html` | the conversations of a day (today by default), with a day picker |
| `/conversations/{id}` | `conversation.html` | the transcript of one conversation, each line with who said it (`?`: nobody recognised) |
| `/voices` | `voices.html` | the people the system recognises, the owner ("Moi") first, with their latest lines |
| `/voices/{id}` (POST `…/name`, `…/consent`, `…/merge`, `…/delete`, `…/suggestion`) | `voice.html` | one voice: name it, record consent with its date, merge another voice into it, delete it (its lines stay, without a name); a name heard in conversations is suggested, with where it was said, and only given if confirmed |

The server always sends complete pages: links and forms work without JavaScript. With it, the `hx-*` attributes on
`<body>` (`base.html`) make every link and form swap only the `<main>`, and the pages of today reload their content
every minute (`_refresh.html`). So a new page needs nothing special, as long as its content is in `<main>`, and that
includes error pages.

Transcripts must not stay in the browser: pages are sent with `Cache-Control: no-store`, and htmx's history cache
(`localStorage`) is turned off.
