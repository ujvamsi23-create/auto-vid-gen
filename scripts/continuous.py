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
from src.self_trainer import maybe_run_self_training


def readiness(settings, db, *, upload_only=False):
    if db.is_halted():
        return "upload or policy halt, manual review required"
    if not settings.enable_youtube_upload:
        return "YouTube disabled"
    if not upload_only and shutil.disk_usage(settings.output_dir).free < 3 * 1024**3:
        return "low disk space"
    battery = psutil.sensors_battery()
    if battery and not battery.power_plugged and battery.percent <= 15:
        return "low battery"
    try:
        with socket.create_connection(("www.googleapis.com", 443), timeout=6):
            pass
    except OSError:
        return "network unavailable"
    if upload_only:
        return ""
    max_queued = int(getattr(settings, "max_queued_videos", 6) or 0)
    if max_queued > 0:
        queued_count = db.count_queued_unuploaded_videos()
        if isinstance(queued_count, int) and queued_count >= max_queued:
            return f"upload queue full ({queued_count}/{max_queued} pending)"
    try:
        response = requests.get("http://127.0.0.1:11434/api/tags", timeout=20)
        response.raise_for_status()
        available = [m["name"] for m in response.json()["models"]]
        target = settings.ollama_model
        if target not in available and f"{target}:latest" not in available:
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
        os.environ["AUTOVID_CHILD_RELOAD_YOUTUBE"] = "1"
        next_observation = 0
        previous = None
        while True:
            try:
                if (settings.data_dir / "growth").is_dir() and time.monotonic() >= next_observation:
                    next_observation = time.monotonic() + 900
                    try:
                        from src.growth import record
                        record(db)
                    except Exception as exc:
                        logging.warning("Public view observation unavailable (%s)", type(exc).__name__)
                # Give queued uploads one pass per cycle, even when disk space
                # is too low for a render. A failed replay must not starve generation.
                if (db.get_upload_cooldown_remaining() <= 0
                        and any(Path(item["video_path"]).is_file() for item in db.get_retryable_uploads())
                        and not readiness(settings, db, upload_only=True)):
                    logging.info("Checking queued uploads in release order")
                    subprocess.run([sys.executable, "main.py", "--replay-pending"],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                # Replay can set a manual halt or renew the upload-only limit.
                reason = readiness(settings, db)
                if reason:
                    if reason != previous:
                        logging.info("Paused: %s", reason)
                    previous = reason
                    time.sleep(60)
                    continue
                previous = None
                kind = state.read_text().strip() if state.exists() else "short"
                if kind not in {"short", "longform", "clip_short", "clip_long"}:
                    kind = "short"
                remaining = db.get_upload_cooldown_remaining()
                if remaining > 0:
                    logging.info("Starting %s, queueing for YouTube (upload retry in %dm)", kind, remaining // 60)
                else:
                    logging.info("Starting %s", kind)
                # The existing entry point holds pipeline.lock and records publication receipts.
                result = subprocess.run([sys.executable, "main.py", "--run-once", "--format", kind],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=subprocess.CREATE_NO_WINDOW | subprocess.BELOW_NORMAL_PRIORITY_CLASS)
                cycle = ["short", "longform", "clip_short", "clip_long"] if getattr(settings, "clip_farm_enabled", False) else ["short", "longform"]
                next_kind = cycle[(cycle.index(kind) + 1) % len(cycle)] if kind in cycle else "short"
                state.write_text(next_kind)
                logging.info("Finished %s with code %d", kind, result.returncode)
                maybe_run_self_training(settings, db, logging.getLogger("continuous"))
                # Recheck readiness immediately after every job, including failed jobs.
            except Exception as exc:
                # A worker fault (e.g. an inaccessible state file) can prevent launch.
                logging.warning("Worker unavailable: %s", type(exc).__name__)
                time.sleep(60)


if __name__ == "__main__":
    main()
