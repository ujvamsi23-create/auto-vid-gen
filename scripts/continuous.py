"""Run one existing production job at a time while this Windows session is awake."""
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

import psutil
import requests

from src.config import get_settings
from src.db import HistoryDB
from src.catchup import acquire_pipeline_lock


def readiness(settings, db):
    if db.is_halted():
        return "upload or policy halt, manual review required"
    cooldown_fn = getattr(db, "get_upload_cooldown_remaining", None)
    if callable(cooldown_fn):
        rem = cooldown_fn()
        if isinstance(rem, (int, float)) and rem > 0:
            return f"YouTube daily upload cooldown ({int(rem // 60)}m remaining)"
    if not settings.enable_youtube_upload:
        return "YouTube disabled"
    if shutil.disk_usage(settings.output_dir).free < 3 * 1024**3:
        return "low disk space"
    battery = psutil.sensors_battery()
    if battery and not battery.power_plugged and battery.percent <= 15:
        return "low battery"
    try:
        with socket.create_connection(("www.googleapis.com", 443), timeout=6):
            pass
    except OSError:
        return "network unavailable"
    try:
        response = requests.get("http://127.0.0.1:11434/api/tags", timeout=20)
        response.raise_for_status()
        if settings.ollama_model not in [m["name"] for m in response.json()["models"]]:
            return "production model unavailable"
    except requests.ConnectionError:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", 11434)) != 0:
                exe = Path(os.environ["LOCALAPPDATA"]) / "Programs/Ollama/ollama.exe"
                subprocess.Popen([str(exe), "serve"], creationflags=subprocess.CREATE_NO_WINDOW,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return "waiting for Ollama"
    except requests.RequestException:
        return "Ollama busy"
    return ""


def main():
    settings = get_settings()
    os.chdir(settings.base_dir)
    db = HistoryDB(settings.db_path)
    log = settings.logs_dir / "continuous.log"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s",
                        handlers=[RotatingFileHandler(log, maxBytes=1_000_000, backupCount=3)])
    state = settings.data_dir / "continuous-next.txt"
    if "--check" in sys.argv:
        print(readiness(settings, db) or "ready")
        return
    with acquire_pipeline_lock(settings.data_dir / "continuous.lock", wait_sec=1):
        logging.info("Continuous worker online")
        previous = None
        while True:
            try:
                reason = readiness(settings, db)
                if reason:
                    if reason != previous:
                        logging.info("Paused: %s", reason)
                    previous = reason
                    time.sleep(60)
                    continue
                previous = None
                pending_fn = getattr(db, "get_retryable_uploads", None)
                if callable(pending_fn) and pending_fn():
                    logging.info("Replaying queued pending uploads before generating new videos...")
                    subprocess.run([sys.executable, "main.py", "--replay-pending"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                    continue
                kind = state.read_text().strip() if state.exists() else "short"
                if kind not in {"short", "longform", "clip_short", "clip_long"}:
                    kind = "short"
                logging.info("Starting %s", kind)
                # The existing entry point holds pipeline.lock and records publication receipts.
                result = subprocess.run([sys.executable, "main.py", "--run-once", "--format", kind],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                cycle = ["short", "longform", "clip_short", "clip_long"] if getattr(settings, "clip_farm_enabled", False) else ["short", "longform"]
                next_kind = cycle[(cycle.index(kind) + 1) % len(cycle)] if kind in cycle else "short"
                state.write_text(next_kind)
                logging.info("Finished %s with code %d", kind, result.returncode)
                # Recheck readiness immediately after every job, including failed jobs.
            except Exception as exc:
                # A worker fault (e.g. an inaccessible state file) can prevent launch.
                logging.warning("Worker unavailable: %s", type(exc).__name__)
                time.sleep(60)


if __name__ == "__main__":
    main()
