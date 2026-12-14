# 0001. One repository, Conventional Commits, squash merges, one version per component

- Status: accepted
- Date: 2026-12-14

## Context

The project has three parts that change together (firmware, relay, server + web) and are bound by two protocols.
Several people will work on different parts at the same time, and the repository is public.

## Decision

- One repository with a folder per component. The protocols live in `docs/protocol/` next to their implementations,
  so a protocol change and its implementations can land in one PR.
- Trunk-based development on a protected `main`, short-lived branches `<type>/<issue>-<desc>`, squash merges.
- Conventional Commits, checked on the PR title (the squash commit message).
- release-please in monorepo mode: each component has its own version (`version.txt`), changelog and tag
  (`firmware-v0.2.0`, `server-v0.3.1`…).
- One CI workflow that runs only the jobs for the folders a PR touches, plus a `ci-ok` job that is the single
  required check (path-filtered required checks would block PRs that skip them).
- Decisions that are hard to reverse are recorded as ADRs in `docs/adr/`.

## Consequences

- Contributors only need the toolchain of the part they work on.
- The changelog is generated from PR titles, so titles must describe the change for users.
- Release PRs opened with the default `GITHUB_TOKEN` do not trigger CI; a `RELEASE_PLEASE_TOKEN` secret (a fine-grained
  token or a GitHub App token) fixes that when needed.
