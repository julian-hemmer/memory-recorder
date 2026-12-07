# TEMPORARY — test run on the home PC (NVIDIA GPU). Delete this file afterwards.

Instructions for Claude on the home PC (i9, 32 GB, Quadro RTX 4000 8 GB). Goal: check that the `home-gpu`
profile works end to end (CUDA Whisper, Ollama on GPU, VRAM handoff), measure speed, and check the
classification and `/ask` results on the same synthetic French corpus that ran on the laptop.
Do not commit anything unless the user asks. Report the results table at the end in the chat.

## 0. Prerequisites

```bash
nvidia-smi                                   # driver OK, 8 GB card visible
docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi   # NVIDIA Container Toolkit OK
docker compose version; ffmpeg -version | head -1; uv --version             # install uv if missing
```

On Windows: run everything inside WSL2 (Docker Desktop with WSL integration) and set `swap=0` under `[wsl2]`
in `%UserProfile%\.wslconfig`, then `wsl --shutdown`.

## 1. Start the stack with the GPU profile

```bash
git pull
make env                                    # creates .env (fails if it already exists: keep the existing one)
make password                               # paste the WEB_PASSWORD_HASH=... line into .env
sed -i 's/^RECORDER_PROFILE=.*/RECORDER_PROFILE=home-gpu/; s/^# COMPOSE_FILE=/COMPOSE_FILE=/' .env
grep -E '^(RECORDER_PROFILE|COMPOSE_FILE)=' .env   # expect home-gpu and compose.yaml:compose.gpu.yaml
make up                                     # builds recorder-worker-gpu
make models                                 # pulls qwen3.5:9b and bge-m3 (~8 GB)
make test                                   # expect: 29 passed
make check-no-audio                         # expect: tmpfs ... noswap, 0 files, swap 0 for api and worker
docker compose logs worker | grep -E "starting|profile"   # expect profile=home-gpu, stt ... on cuda
```

## 2. Generate the synthetic test audio (outside the repo)

```bash
T=~/recorder-test && mkdir -p $T/voices $T/audio && cd $T
uv venv tts && uv pip install --python tts piper-tts numpy
for v in siwis/medium/fr_FR-siwis-medium tom/medium/fr_FR-tom-medium; do n=$(basename $v)
  curl -fsSL -o voices/$n.onnx      https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/$v.onnx
  curl -fsSL -o voices/$n.onnx.json https://huggingface.co/rhasspy/piper-voices/resolve/main/fr/fr_FR/$v.onnx.json
done
```

Save this as `$T/make_dialogues.py` and run `tts/bin/python make_dialogues.py voices audio`
(expected: meeting ≈ 138 s, bar ≈ 113 s, mixed ≈ 115 s):

```python
import sys, wave
from pathlib import Path
import numpy as np
from piper import PiperVoice

VOICES, OUT = Path(sys.argv[1]), Path(sys.argv[2])
A = PiperVoice.load(str(VOICES / "fr_FR-siwis-medium.onnx"))
B = PiperVoice.load(str(VOICES / "fr_FR-tom-medium.onnx"))
SR = A.config.sample_rate
rng = np.random.default_rng(0)
D = {
 "meeting": [
  [(A, "Bon, on commence. L'ordre du jour : le budget du projet Atlas pour le premier trimestre, puis le planning des livraisons."),
   (B, "D'accord. Sur le budget, on a dépensé quatre-vingt mille euros sur les cent vingt mille prévus."),
   (A, "Il faut justifier le dépassement sur l'hébergement auprès du client, sinon il va bloquer la facture."),
   (B, "Je prépare une note pour vendredi, avec le détail des coûts serveurs."),
   (A, "Parfait. Ajoute aussi la comparaison avec le devis initial.")],
  [(B, "Pour le planning, la livraison de la version deux est prévue le quinze janvier."),
   (A, "Marc a dit que l'équipe de test ne sera pas prête avant le vingt."),
   (B, "Alors on fait une réunion cet après-midi à quinze heures avec Marc pour trancher."),
   (A, "D'accord, je lui envoie l'invitation tout de suite.")],
  [(A, "Dernier point, le recrutement du développeur back-end. On a trois candidats sérieux."),
   (B, "Le deuxième entretien technique est jeudi à dix heures, avec Sophie."),
   (A, "Très bien. On fera le point sur les trois profils lundi prochain.")]],
 "bar": [
  [(A, "Alors, ce week-end, vous êtes partis où finalement ?"),
   (B, "On est allés à la montagne avec les enfants, il y avait enfin de la neige."),
   (A, "Génial ! Léa a fait du ski pour la première fois ?"),
   (B, "Oui, elle a adoré, elle veut déjà y retourner pendant les vacances de février.")],
  [(A, "Et ta mère, elle va mieux depuis son opération ?"),
   (B, "Oui, elle sort de l'hôpital mardi, on va l'aider à se réinstaller chez elle."),
   (A, "Tu me diras si tu as besoin d'un coup de main, j'ai une voiture cette semaine.")],
  [(B, "On se fait un restaurant samedi soir ? Il y a un nouveau thaï près de la gare."),
   (A, "Avec plaisir. Vingt heures, ça vous va ? Je réserve pour quatre.")]],
 "mixed": [
  [(A, "Salut ! Tu as passé un bon week-end ?"),
   (B, "Oui, on a fêté l'anniversaire de mon fils, il a eu dix ans, la maison était pleine d'enfants."),
   (A, "Ah, ça devait être sportif ! Et le gâteau, c'est toi qui l'as fait ?")],
  [(B, "Bon, sans vouloir parler boulot, tu as vu le mail du directeur sur la réorganisation ?"),
   (A, "Oui, notre équipe passe sous la direction commerciale à partir de mars."),
   (B, "Ça va changer nos objectifs trimestriels et la façon dont on chiffre les devis clients."),
   (A, "Il faudra en parler au comité de pilotage, le budget de formation n'est pas prévu.")],
  [(A, "Allez, on arrête avec le travail. Qui veut une autre bière ?"),
   (B, "Moi ! Et après on regarde le match chez toi ?")]],
}
speak = lambda v, t: np.frombuffer(b"".join(c.audio_int16_bytes for c in v.synthesize(t)), dtype=np.int16)
noise = lambda s: rng.normal(0, 60, int(s * SR)).astype(np.int16)
for name, blocks in D.items():
    parts = [noise(1.0)]
    for i, block in enumerate(blocks):
        if i: parts.append(noise(25.0))
        for v, t in block: parts += [speak(v, t), noise(0.6)]
    a = np.concatenate(parts)
    with wave.open(str(OUT / f"{name}.wav"), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(SR); w.writeframes(a.tobytes())
    print(name, f"{len(a) / SR:.0f}s")
```

## 3. Send the corpus and wait for processing

```bash
cd <repo>
make send FILE=$HOME/recorder-test/audio/meeting.wav SCENARIO=work     START=2026-12-08T10:00
make send FILE=$HOME/recorder-test/audio/mixed.wav   SCENARIO=mixed    START=2026-12-08T12:30
make send FILE=$HOME/recorder-test/audio/bar.wav     SCENARIO=personal START=2026-12-08T19:00
q() { docker compose exec -T db psql -U recorder -d recorder -tAc "$1"; }
# in another terminal while it runs: watch -n 2 nvidia-smi   (VRAM must stay < 8 GB, no OOM)
until [ "$(q "select count(*) from windows where status='done'")" = 3 ] && \
      [ "$(q "select count(*) from segments s where s.summary is null or s.type is null or not exists (select 1 from text_embeddings t where t.segment_id=s.id)")" = 0 ]; do sleep 10; done
docker compose logs worker | grep -E "loaded|unloaded|window .* done|failed|Error|CUDA"
```

Expect: Whisper "loaded on cuda", alternating "whisper unloaded" / "ollama unloaded" (GPU handoff), 3 windows done,
no CUDA out-of-memory error.

## 4. Collect results

```bash
docker compose exec -T db psql -U recorder -d recorder \
 -c "select r.scenario, to_char(s.start_at at time zone 'Europe/Paris','HH24:MI') t, s.type, round(s.type_confidence::numeric,2) conf, left(s.text,80) from segments s join recordings r on r.id=s.recording_id order by s.start_at" \
 -c "select what, when_text, when_at at time zone 'Europe/Paris' local_time from events order by 3" \
 -c "select id, audio_s, timings->>'stt_s' stt_s, timings->>'rtf' rtf from windows order by id"

docker compose exec -T worker python - <<'EOF'
from datetime import datetime
from zoneinfo import ZoneInfo
from recorder.config import get_settings
from recorder.db import session_scope
from recorder.pipeline.llm import Ollama
from recorder import retrieval
s = get_settings()
llm = Ollama(s.llm.base_url, s.llm.timeout_s, s.llm.keep_alive)
now = datetime(2026, 12, 8, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
for q in ["À quelle heure est la réunion de cet après-midi ?",
          "Qu'a dit Marc sur le planning ?",
          "À quelle heure est le restaurant samedi ?"]:
    with session_scope() as db:
        r = retrieval.ask(db, llm, s, q, now, now)
    print(q, "->", r.answer, [c.when for c in r.citations], f"{r.latency_ms / 1000:.1f}s", r.error or "")
EOF

make bench-stt FILE=$HOME/recorder-test/audio/meeting.wav ARGS="--models small,medium,large-v3-turbo"
make bench-llm ARGS="--n 5"
make check-no-audio
```

## 5. What to report

| Check | Expected | Laptop reference |
|---|---|---|
| `make test` | 29 passed | 29 passed |
| Whisper device | cuda, int8_float16 | cpu int8 |
| Window RTF (after model load) | well under 0.1 | ≈ 0.1 (first window 0.57 incl. load) |
| Segments / labels | ~7; meeting all work, bar all personal, mixed personal → work | 7/7 as expected |
| Event "réunion avec Marc" | 2026-12-08 15:00 | 15:00 ✔ |
| Event "restaurant samedi, vingt heures" | 2026-12-19 20:00 | **19:00 ✘ — check `when_text`; if the time is right in the text, the model or the timezone handling is wrong** |
| `/ask` réunion cet après-midi | "15 h", cites the meeting segment | not measured |
| `/ask` Marc / planning | test team not ready before the 20th, cites the segment | not measured |
| bench-llm latency (classify / summarize) | a few seconds each | not measured |
| VRAM peak / OOM | < 8 GB, no OOM | n/a |
| check-no-audio | noswap, 0 files, swap 0 | ✔ |

Also note any error in `docker compose logs worker`, and fill the benchmark comment lines in
`config/profiles/home-gpu.yaml` (do not commit unless the user asks).

When done: `docker compose down`, and the user deletes this file.
