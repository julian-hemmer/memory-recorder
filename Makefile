# Common tasks. Variables: FILE, SCENARIO, START, NAME, ARGS.
SHELL := /bin/bash
UV ?= $(shell command -v uv 2>/dev/null || echo server/.venv/bin/uv)
DC := docker compose
LLM_MODELS ?= qwen3.5:9b bge-m3

.PHONY: help env up up-gpu down logs ps models ollama-seed password send reclassify stats bench-stt bench-llm \
        test caddy-ca db-dump db-restore check-no-audio

help:
	@grep -E '^[a-z-]+:.*## ' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-16s %s\n", $$1, $$2}'

env: ## create .env with random secrets (does not overwrite)
	@test ! -e .env || { echo ".env already exists"; exit 1; }
	@sed -e "s/^POSTGRES_PASSWORD=.*/POSTGRES_PASSWORD=$$(openssl rand -hex 16)/" \
	     -e "s/^SESSION_SECRET=.*/SESSION_SECRET=$$(openssl rand -hex 32)/" \
	     -e "s/^DEVICE_TOKENS=.*/DEVICE_TOKENS=pc-wav:$$(openssl rand -hex 24),pin-01:$$(openssl rand -hex 24)/" \
	     .env.example > .env && chmod 600 .env && echo "wrote .env — now run: make password"

up: ## build and start (laptop / CPU)
	$(DC) up -d --build

up-gpu: ## build and start on the home PC (NVIDIA GPU)
	$(DC) -f compose.yaml -f compose.gpu.yaml up -d --build

down: ## stop everything (the spool is RAM: pending audio is lost)
	$(DC) down

logs: ## follow api + worker logs
	$(DC) logs -f --tail 100 api worker

ps:
	$(DC) ps

models: ## pull the LLM and embedding models into the ollama container
	for m in $(LLM_MODELS); do $(DC) exec ollama ollama pull $$m; done

ollama-seed: ## copy models already pulled by a host Ollama into the container volume (saves downloads)
	$(DC) stop ollama
	docker run --rm -v recorder_ollama:/dst -v $${OLLAMA_MODELS_DIR:-/usr/share/ollama/.ollama/models}:/src:ro \
	  alpine sh -c 'mkdir -p /dst/models && cp -a /src/. /dst/models/'
	$(DC) start ollama

password: ## print a WEB_PASSWORD_HASH line for .env
	@$(DC) run --rm --no-deps -it api recorder hash-password

send: ## upload a recording: make send FILE=meeting.m4a SCENARIO=work [START=2026-12-08T10:00] [ARGS=--replace]
	@source <(grep -E '^(DEVICE_TOKENS|HTTPS_PORT|RECORDER_SITE)=' .env); \
	export RECORDER_TOKEN=$$(tr ',' '\n' <<<"$$DEVICE_TOKENS" | sed -n 's/^pc-wav://p'); \
	test -f caddy-root.crt || $(MAKE) -s caddy-ca; \
	$(UV) run tools/send_wav.py "$(FILE)" --server https://$${RECORDER_SITE:-localhost}:$${HTTPS_PORT:-8443} \
	  --cacert caddy-root.crt $(if $(SCENARIO),--scenario $(SCENARIO)) $(if $(START),--start $(START)) $(ARGS)

reclassify: ## new classification run: make reclassify NAME="v2 définitions" [ARGS="--labeled-only --activate"]
	$(DC) exec worker recorder reclassify --name "$(NAME)" $(ARGS)

stats: ## print accuracy of the active run
	$(DC) exec worker recorder stats $(ARGS)

bench-stt: ## time Whisper models: make bench-stt FILE=sample.m4a [ARGS="--models small,large-v3-turbo"]
	ffmpeg -nostdin -v error -i "$(FILE)" -f s16le -ac 1 -ar 16000 - | $(DC) exec -T worker recorder bench-stt - $(ARGS)

bench-llm: ## time classify + summarize on stored segments
	$(DC) exec worker recorder bench-llm $(ARGS)

test: ## unit + pipeline tests (starts a throwaway Postgres on 127.0.0.1:55432 unless TEST_DATABASE_URL is set)
	@if [ -z "$$TEST_DATABASE_URL" ]; then \
	  docker rm -f recorder-pg-test >/dev/null 2>&1; \
	  docker run -d --rm --name recorder-pg-test -e POSTGRES_USER=recorder -e POSTGRES_PASSWORD=recorder \
	    -e POSTGRES_DB=recorder -p 127.0.0.1:55432:5432 pgvector/pgvector:pg17 >/dev/null; \
	  until docker exec recorder-pg-test pg_isready -h 127.0.0.1 -U recorder -q; do sleep 1; done; \
	fi; \
	cd server && $(abspath $(UV)) run --group dev pytest -q; status=$$?; \
	docker rm -f recorder-pg-test >/dev/null 2>&1; exit $$status

caddy-ca: ## export Caddy's local root certificate (for send_wav.py / browsers)
	$(DC) cp caddy:/data/caddy/pki/authorities/local/root.crt caddy-root.crt

db-dump: ## dump the database (text and labels only: there is no audio in it)
	mkdir -p backups && $(DC) exec -T db pg_dump -U recorder -Fc recorder > backups/recorder-$$(date +%Y%m%d-%H%M).dump

db-restore: ## restore a dump: make db-restore FILE=backups/x.dump
	$(DC) exec -T db pg_restore -U recorder -d recorder --clean --if-exists < "$(FILE)"

check-no-audio: ## verify the RAM-only guarantees
	@echo "spool mount (want tmpfs + noswap):"; $(DC) exec api sh -c 'grep " /spool " /proc/mounts'
	@echo "spool content:"; $(DC) exec api sh -c 'find /spool -type f | wc -l'
	@echo "swap allowed (want 0):"; for s in api worker; do echo -n "  $$s: "; $(DC) exec $$s cat /sys/fs/cgroup/memory.swap.max; done
	@echo "audio-like files in container layers (want none):"; for s in api worker; do \
	  docker diff $$($(DC) ps -q $$s) | grep -Ei '\.(bin|wav|pcm|raw)$$' || echo "  $$s: none"; done
