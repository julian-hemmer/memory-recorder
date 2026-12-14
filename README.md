# memory-recorder

A wearable pin records your day and trickles the audio over Bluetooth Low Energy to a relay (a Linux daemon for
now, a phone app later), which forwards it to your own PC. The PC transcribes it with Whisper, separates and
recognises speakers, summarises conversations and lets you search and ask questions about your days.
Everything runs on hardware you own; raw audio is deleted as soon as it is transcribed.

```
pin (XIAO ESP32-S3 Sense)  ──BLE──▶  relay (Linux, later phone)  ──HTTPS──▶  server (PC) + web UI
 capture · ADPCM · buffer             download · forward · ACK              Whisper · speakers · summaries · search
```

> **Status:** early development (v1 restart, December 2026). Nothing is usable end to end yet; see
> [docs/ROADMAP.md](docs/ROADMAP.md). The earlier Wi-Fi proof of concept is kept on the `archive/poc-v0` branch.

## Repository

| Folder | What | Stack |
|---|---|---|
| [`firmware/`](firmware/) | the pin: capture, encoding, buffering, BLE GATT server, power management | C, ESP-IDF, NimBLE |
| [`relay/`](relay/) | Linux BLE central: pulls audio chunks from the pin and forwards them to the server | Python, bleak |
| [`server/`](server/) | ingest, transcription, diarisation, voice recognition, summaries, search | Python, FastAPI |
| [`web/`](web/) | web UI served by the server | Jinja, HTMX |
| [`docs/`](docs/) | [architecture](docs/architecture.md), [BLE protocol](docs/protocol/ble.md), [ingest protocol](docs/protocol/ingest.md), [hardware](docs/hardware.md), [power](docs/power.md), [decisions](docs/adr/) | |

The two protocol documents are the contracts between the parts: firmware, relay and server can be developed in
parallel against them (the relay ships a fake pin for that).

## Quick start (developers)

```bash
# firmware: build in the pinned ESP-IDF container, then flash over USB-C
cd firmware && docker run --rm -v "$PWD":/project -w /project espressif/idf:v6.1.1 idf.py set-target esp32s3 build

# relay: list nearby pins
cd relay && uv sync && uv run relay scan

# server: run the tests, then the dev server on http://localhost:8000
cd server && uv sync && uv run pytest && uv run uvicorn recorder.api.main:app --reload
```

Details in each folder's README and in [CONTRIBUTING.md](CONTRIBUTING.md).

## Privacy and the law

This project records people. Before using it:

- **Get consent.** In France, recording someone's private words without their consent is an offence (Code pénal,
  art. 226-1), and voice data identifying people is personal data under the GDPR. Most countries have similar rules.
  Tell the people around you, and only give a name to a voice when that person agreed.
- **Nothing leaves your machines.** No cloud service is involved: Whisper, the diarisation models and the LLM run
  on your PC.
- **No audio at rest.** Audio lives in the pin's RAM, the relay's RAM and the server's RAM-only spool until it is
  transcribed, then it is deleted. Only text and voice embeddings (not voice recordings) are stored.
- You can delete any conversation, time range or person (with their voice embeddings) from the web UI.

Never commit recordings, transcripts or voice data to this repository, not even in tests.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) (branches, Conventional Commits, CI, how to pick an issue) and the
[Code of Conduct](CODE_OF_CONDUCT.md). Report security problems privately: see [SECURITY.md](SECURITY.md).

## License

[MIT](LICENSE).

---

### En bref (français)

Un pin enregistre ta journée et envoie l'audio petit à petit en Bluetooth Low Energy à un relais (un service
Linux pour l'instant, une app téléphone plus tard), qui le transmet à ton PC. Le PC transcrit avec Whisper,
sépare les voix et reconnaît les personnes (les noms sont proposés automatiquement, par exemple quand quelqu'un
dit « Salut Marc », et tu les confirmes), résume les conversations et permet de chercher ou de poser des
questions sur tes journées. Tout reste chez toi et l'audio est supprimé dès qu'il est transcrit. Enregistrer des
gens sans leur accord est interdit : préviens toujours les personnes autour de toi.
