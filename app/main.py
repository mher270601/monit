import logging
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from . import bot, pipeline
from .config import IMAGE_DIR, load_config
from .db import init_db
from .llm import LLM

log = logging.getLogger("monit")


def serve_images(port: int = 8080):
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    handler = partial(SimpleHTTPRequestHandler, directory=str(IMAGE_DIR))
    ThreadingHTTPServer(("0.0.0.0", port), handler).serve_forever()


def schedule_forever(cfg):
    while True:
        try:
            from .scheduling import publish_due_posts

            for story_id, results in publish_due_posts(cfg):
                summary = "\n".join(f"{platform}: {result}" for platform, result in results.items())
                bot.notify_admins(f"Story {story_id} — scheduled publication results\n{summary}")
        except Exception:
            log.exception("scheduled publishing cycle failed")
        time.sleep(15)


def run():
    cfg = load_config()
    init_db()
    llm = LLM(cfg.llm_model, cfg.max_llm_requests_per_day)
    threading.Thread(target=bot.poll_forever, args=(cfg,), daemon=True).start()
    threading.Thread(target=serve_images, daemon=True).start()
    threading.Thread(target=schedule_forever, args=(cfg,), daemon=True).start()
    while True:
        started = time.time()
        try:
            pipeline.cycle(cfg, llm)
        except Exception:
            log.exception("cycle failed")
        time.sleep(max(30, cfg.interval_minutes * 60 - (time.time() - started)))


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # request URLs can contain tokens
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    try:
        cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
        if cmd == "tg-login":
            from .ingest.telegram import login

            login()
        elif cmd == "x-login":
            from .x_oauth import login

            login()
        elif cmd == "meta-setup":
            from .meta_setup import run as meta_setup

            meta_setup(sys.argv[2] if len(sys.argv) > 2 else None)
        elif cmd == "once":
            cfg = load_config()
            init_db()
            pipeline.cycle(cfg, LLM(cfg.llm_model, cfg.max_llm_requests_per_day))
        else:
            run()
    except KeyboardInterrupt:
        log.info("Interrupted; shutting down.")


if __name__ == "__main__":
    main()
