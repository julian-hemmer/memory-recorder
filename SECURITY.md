# Security policy

This project handles very sensitive data: recordings of people's conversations and voice prints. Please report
anything that could expose them.

## Reporting a vulnerability

Use GitHub's **private vulnerability reporting**: the repository's *Security* tab → *Report a vulnerability*.
Do not open a public issue. You should get an answer within a week.

Useful details: affected component (`firmware`, `relay`, `server`, `web`), version or commit, steps to reproduce,
and what an attacker could read or change.

## In scope

- Anyone other than the owner reading audio, transcripts or voice data: BLE pairing or encryption bypass,
  unauthenticated server endpoints, session or token problems, injection in the web UI.
- Audio written to disk anywhere (pin, relay, server), or kept longer than documented.
- Secrets leaking into logs, crash dumps or the repository.

## Supported versions

Only the latest release of each component (`firmware`, `relay`, `server`) gets fixes during 0.x.
