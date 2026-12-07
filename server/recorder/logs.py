import logging


def setup() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # one INFO line per HTTP request (Ollama calls, model downloads) drowns the pipeline's own logs
    for name in ("httpx", "httpx2", "httpcore", "huggingface_hub", "faster_whisper"):
        logging.getLogger(name).setLevel(logging.WARNING)
