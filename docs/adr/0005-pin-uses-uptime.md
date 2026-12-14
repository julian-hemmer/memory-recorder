# 0005. The pin only knows its uptime; the relay maps it to wall-clock time

- Status: accepted
- Date: 2026-12-14

## Context

Without Wi-Fi the pin has no NTP, and it records before any relay connects, so it cannot timestamp chunks with
the real time.

## Decision

Chunks carry `start_uptime_ms`; Status carries the current `uptime_ms`. The relay computes each chunk's epoch
time from its own clock. A new `boot_id` resets uptime and sequence numbers.

## Consequences

- No clock-setting command and no stale clock after a reboot.
- Crystal drift (~20 ppm) gives under 0.1 s of error per hour of buffering, which is fine for transcripts.
