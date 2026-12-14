# Roadmap

Generated from the GitHub issues at the v1 restart (2026-12-14). The issues are the source of truth:
this page is the overview. Each area can move in parallel once the protocols (`docs/protocol/`) are agreed;
the relay's fake pin and `relay send` let the server work without hardware.

## Milestones

| | Goal |
|---|---|
| **M1 · End to end on USB power** | Pin → BLE → relay → server → transcript visible in the web UI, board powered over USB-C. |
| **M2 · Speakers** | Diarisation, persistent voices, manual naming, BLE security. |
| **M3 · Names, summaries, search** | Automatic name suggestions, summaries and events, hybrid search and /ask. |
| **M4 · Power and battery** | Battery soldered, current measured, codec chosen, a full day on battery. |
| **M5 · Phone relay** | A phone app replaces the Linux relay with the same BLE protocol. |

M0 (repository, conventions, CI, protocol drafts, skeletons that build) is the initial commit.

## Firmware

| Issue | Milestone | Title |
|---|---|---|
| #1 | M1 | feat(firmware): bring-up check on the board 🔌 |
| #2 | M1 | feat(firmware): capture PDM audio at 16 kHz 🔌 |
| #3 | M1 | feat(firmware): encode to ADPCM and cut 10 s chunks |
| #4 | M1 | feat(firmware): PSRAM chunk ring buffer with ACK |
| #5 | M1 | feat(firmware): GATT service: Status, Control, Data |
| #6 | M1 | feat(firmware): dump audio over USB for listening tests |
| #7 | M2 | feat(firmware): LE Secure Connections bonding and pairing window |
| #8 | M4 | feat(firmware): mute and deep sleep |
| #9 | M4 | feat(firmware): measure battery voltage 🔌 |
| #10 | M4 | perf(firmware): measure and reduce power consumption 🔌 |
| #11 | M4 | perf(firmware): evaluate Opus against ADPCM |

## Linux relay

| Issue | Milestone | Title |
|---|---|---|
| #12 | M1 | feat(relay): pin session over BLE (GET, reassemble, ACK) |
| #13 | M1 | feat(relay): forward chunks to the server and ACK after 200 |
| #14 | M1 | feat(relay): `relay run` with a config file and reconnection |
| #15 | M1 | feat(relay): systemd user service |
| #16 | M2 | feat(relay): `relay pair` command |
| #17 | M1 | feat(relay): `relay send FILE` to test the server without a pin |

## Server

| Issue | Milestone | Title |
|---|---|---|
| #18 | M1 | feat(server): database schema and migrations |
| #19 | M1 | feat(server): POST /ingest |
| #20 | M1 | feat(server): transcription worker (windows + Whisper) |
| #21 | M1 | feat(server): split transcripts into conversations |
| #22 | M2 | feat(server): speaker diarisation |
| #23 | M2 | feat(server): persistent voices |
| #24 | M2 | feat(server): enroll the owner's voice |
| #25 | M3 | feat(server): suggest names for voices |
| #26 | M3 | feat(server): summaries and dated events |
| #27 | M3 | feat(server): hybrid search and /ask |
| #28 | M3 | perf(server): benchmark on the home GPU 🔌 |

## Web UI

| Issue | Milestone | Title |
|---|---|---|
| #29 | M1 | feat(web): login |
| #30 | M1 | feat(web): timeline of the day |
| #31 | M1 | feat(web): device page |
| #32 | M2 | feat(web): voices page |
| #33 | M3 | feat(web): search and ask pages |
| #34 | M3 | feat(web): delete a conversation or a time range |

## Phone relay

| Issue | Milestone | Title |
|---|---|---|
| #35 | M5 | docs: choose the phone relay stack (ADR) |
| #36 | M5 | feat(phone): phone relay MVP |

🔌 needs the physical pin (`blocked:hardware`).

## Critical path to M1

pin: #2 capture → #3 chunks → #4 buffer → #5 GATT  ·  relay: #12 session → #13 forward → #14 run  ·  server: #18 schema → #19 ingest → #20 transcription → #21 conversations  ·  web: #29 login, #30 timeline
