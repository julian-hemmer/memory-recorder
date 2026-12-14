# 0002. Send audio over BLE to a relay instead of Wi-Fi to the server

- Status: accepted
- Date: 2026-12-14

## Context

The proof of concept uploaded 1-minute chunks over Wi-Fi straight to the home server. On the ESP32-S3, Wi-Fi
costs 80–120 mA while active plus reconnection time, which does not fit a day on a small battery. Outside, the pin
would depend on a phone hotspot anyway, and a public HTTPS endpoint at home would be needed.

## Decision

The pin only uses BLE. It is a GATT server that buffers chunks and hands them to a **relay** (central), which
forwards them to the server over HTTPS and acknowledges them back only after the server accepted them. The first
relay is a Linux daemon (Python, bleak); a phone app will later implement the same [protocol](../protocol/ble.md).

## Consequences

- Much lower radio power on the pin, no Wi-Fi credentials or TLS on the device.
- The pin's buffer (PSRAM, ~16 min of ADPCM) bounds how long the relay can be away; a microSD buffer can extend it.
- The BLE protocol is a contract between teams and must be versioned.
- The phone relay will need its own buffering when the server is unreachable (encrypted, to keep "no audio at rest").
