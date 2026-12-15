# Contributing

Thanks for helping! This page explains how work is organised, how to name branches and commits, and what CI checks.
Code, comments, docs, issues and commit messages are written in English.

## Pick something to work on

- Work is tracked in [GitHub issues](../../issues), grouped by milestone (M1 … M5, see [docs/ROADMAP.md](docs/ROADMAP.md))
  and labelled by area: `area:firmware`, `area:relay`, `area:server`, `area:web`, `area:protocol`, `area:docs`, `area:ci`.
- `good first issue` marks small, self-contained tasks. `blocked:hardware` needs the physical pin.
- Comment on the issue (or assign yourself) before starting so two people don't do the same thing.
- The protocols in [docs/protocol/](docs/protocol/) are the contracts between areas. Changing one needs a PR labelled
  `area:protocol` that updates the document, its implementations on both sides (or opens issues for them), and
  bumps the protocol version if old peers would break.
- A significant design choice gets an Architecture Decision Record: copy [docs/adr/0000-template.md](docs/adr/0000-template.md).

## Branches

Trunk-based development: `main` is always releasable and protected. Every change goes through a pull request.

```
<type>/<issue number>-<short-description>
feat/12-pdm-capture
fix/31-relay-reconnect
docs/40-power-measurements
```

`<type>` is one of the commit types below. Keep branches short-lived (days, not weeks); rebase on `main` when needed.

## Commits and pull requests: Conventional Commits

```
<type>(<scope>): <description in the imperative, lower case, no final dot>

feat(firmware): capture PDM audio at 16 kHz
fix(relay): resume download after a disconnect
docs(protocol): describe the ACK error codes
```

- **types**: `feat`, `fix`, `perf`, `refactor`, `test`, `docs`, `build`, `ci`, `chore`, `revert`
- **scopes**: `firmware`, `relay`, `server`, `web`, `phone`, `protocol`, `docs`, `ci`, `deps`, `release` (optional but encouraged)
- Breaking change: `feat(protocol)!: …` and a `BREAKING CHANGE:` paragraph in the PR description.

PRs are **squash-merged**, so the **PR title** becomes the commit on `main`: CI checks that it follows the format.
Commits inside your branch can be anything. Link the issue in the PR description (`Closes #12`).

Releases are automatic: [release-please](https://github.com/googleapis/release-please) reads the commits on `main`
and opens a release PR per component (`firmware`, `relay`, `server`) with its version bump and changelog.
`feat` bumps the minor version, `fix`/`perf` the patch version, `!` the major version (minor while in 0.x).

## Reviews

- `main` requires a PR, green CI and one approving review (the maintainer may merge their own PRs while the team is small).
- Keep PRs small and focused on one issue. Explain *why* in the description; the diff shows *what*.
- Hardware changes: say which board you tested on and paste the relevant log lines or measurements.

## Development setup

Install [pre-commit](https://pre-commit.com) once, then enable it in your clone. It runs formatters, linters and
a secret scanner before each commit (CI runs the same hooks):

```bash
pipx install pre-commit   # or: uv tool install pre-commit
pre-commit install
```

| Area | Tools | Commands |
|---|---|---|
| firmware | Docker (or ESP-IDF v6.1.1 installed locally), gcc for host tests | see [firmware/README.md](firmware/README.md) |
| relay | [uv](https://docs.astral.sh/uv/), BlueZ (Linux), ffmpeg (`relay send`) | `cd relay && uv sync && uv run pytest && uv run mypy` |
| server | uv, gcc (one test compiles the firmware encoder) | `cd server && uv sync && uv run pytest && uv run mypy` |

## What CI checks (`.github/workflows/`)

- `ci.yml`: pre-commit hooks (ruff, clang-format, whitespace…), secret scan of the whole history (gitleaks),
  and, only for the areas the PR touches: firmware build in `espressif/idf:v6.1.1` + host C tests, relay and
  server `mypy` + `pytest`. The `ci-ok` job sums them up; it is the required check.
- `pr-title.yml`: the PR title follows Conventional Commits (re-run when the title is edited).
- `release.yml`: release-please, then firmware binaries attached to the GitHub release and the server image pushed
  to GHCR.

Actions are pinned to a commit SHA with the version in a comment (`uses: owner/action@<sha> # v1.2.3`), so a
moved tag cannot inject code into our workflows. Dependabot updates the SHA and the comment together.

## Privacy rules for contributors

Never commit audio, transcripts, voice embeddings or anything recorded from real people, not even in tests or
issues. Test data must be synthetic (generated signals, TTS). Secrets live in `.env` (gitignored).
