"""Progress reporting and recovery for local Ollama generation requests."""

import logging
import threading
from time import monotonic
from typing import Any

import requests

from src.config import Settings


_HEARTBEAT_SEC = 15
_INTERRUPTION_SEC = 3 * _HEARTBEAT_SEC


def generate(settings: Settings, payload: dict[str, Any], logger: logging.Logger,
             activity: str) -> dict[str, Any]:
    """Replay a lost generation once after a long gap in the local heartbeat."""
    url = f"{settings.ollama_base_url}/api/generate"
    for attempt in range(2):
        stopped = threading.Event()
        started = last_tick = monotonic()
        longest_gap = 0.0

        def _heartbeat() -> None:
            nonlocal last_tick, longest_gap
            while not stopped.wait(_HEARTBEAT_SEC):
                now = monotonic()
                gap = now - last_tick
                longest_gap = max(longest_gap, gap)
                last_tick = now
                if gap >= _INTERRUPTION_SEC:
                    logger.info("Ollama heartbeat resumed after a %.0fs pause.", gap)
                else:
                    logger.info("%s via %s (%ds elapsed)...", activity, settings.ollama_model, now - started)

        ticker = threading.Thread(target=_heartbeat, daemon=True)
        ticker.start()
        try:
            response = requests.post(url, json=payload, timeout=settings.ollama_timeout_sec)
        except (requests.Timeout, requests.ConnectionError, requests.exceptions.ChunkedEncodingError) as exc:
            # On wake the socket can fail before the heartbeat thread runs again.
            gap = max(longest_gap, monotonic() - last_tick)
            if attempt or gap < _INTERRUPTION_SEC:
                raise
            logger.warning("Ollama %s after a %.0fs heartbeat gap. Retrying the interrupted request once.",
                           type(exc).__name__, gap)
        else:
            response.raise_for_status()
            return response.json()
        finally:
            stopped.set()
            ticker.join()
