# 0004. Write the Linux relay in Python with bleak

- Status: accepted
- Date: 2026-12-14

## Context

The relay must talk BLE to the pin through BlueZ, forward chunks over HTTPS, and be easy to work on for people who
also work on the server (Python). It is temporary: a phone app will take over.

## Decision

Python 3.12, [bleak](https://github.com/hbldh/bleak) (asyncio, BlueZ over D-Bus) and httpx, managed with uv, run as a
systemd user service. The protocol encoding and an in-memory **fake pin** live in the relay package, so the relay and
the server can be tested without hardware.

## Consequences

- Same language and tooling as the server.
- `relay/src/relay/protocol.py` is also the executable reference of the BLE protocol for the firmware and phone teams.
