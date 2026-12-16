"""Webhook notification dispatcher for Slack, Discord, and generic JSON webhooks."""

from __future__ import annotations

import logging
from typing import Any

import requests

from src.config import Settings


class Notifier:
    """Sends concise status and failure alerts to a configured webhook URL."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def send(self, title: str, message: str, level: str = "info", extra: dict[str, Any] | None = None) -> None:
        """Deliver alert without raising exceptions that would mask pipeline results."""
        url = self.settings.alert_webhook_url
        if not url:
            return

        prefix = {"info": "[INFO]", "warning": "[WARN]", "error": "[ALERT]"}.get(level, "[INFO]")
        body_text = f"{prefix} **{title}**\n{message}"
        if extra:
            details = "\n".join(f"- `{k}`: {v}" for k, v in extra.items() if v is not None)
            if details:
                body_text += f"\n{details}"

        # Compatible with both Discord (`content`) and Slack (`text`) incoming webhooks.
        payload = {"content": body_text, "text": body_text}
        try:
            resp = requests.post(url, json=payload, timeout=10)
            resp.raise_for_status()
        except Exception as exc:
            self.logger.warning("Failed to dispatch webhook notification: %s", exc)
