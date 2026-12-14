# relay

Linux BLE central for the memory-recorder pin (see [ADR 0004](../docs/adr/0004-relay-python-bleak.md)). It
downloads audio chunks from the pin over the [BLE protocol](../docs/protocol/ble.md), forwards each one to the
server with the [ingest protocol](../docs/protocol/ingest.md), and acknowledges it to the pin only after the server
accepted it. A phone app will replace it later with the same protocol.

## Use

Needs Linux with BlueZ and a Bluetooth adapter, and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run relay scan            # list nearby pins (by service UUID)
```

Coming next (see the issues labelled `area:relay`): `relay run` (download + forward + ACK, reconnection),
pairing, a systemd user service.

## Layout

| Module | What |
|---|---|
| `protocol.py` | encoding and decoding of everything in `docs/protocol/ble.md`; the reference implementation |
| `fake_pin.py` | an in-memory pin that follows the protocol, to test the relay (and the server) without hardware |
| `ble.py` | bleak (BlueZ) transport |
| `cli.py` | the `relay` command |

## Tests

```bash
uv run pytest
uv run mypy
```
