"""Chaptered long-form documentary script generator grounded in scraped public facts."""

from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any

import requests

from src.config import Settings
from src.db import HistoryDB
from src.news_scraper import NewsDossier, PublicNewsScraper
from src.safety_filter import SafetyPolicyError, validate_package_safety
from src.script_gen import _extract_json_object


LONGFORM_SYSTEM_PROMPT = """You are a neutral, advertiser-friendly documentary writer covering global geography, trade, diplomacy, and verifiable history.
Maintain strict editorial balance. Never take partisan sides, never accuse named individuals or groups of crimes, never include graphic violence, hate, or unverified claims, and never copy source sentences verbatim.
Paraphrase all verified facts into original educational English prose suitable for a broad 16:9 YouTube audience.
Output ONLY valid JSON matching the requested schema."""


class LongformScriptGenerator:
    """Generates chaptered 16:9 documentary scripts from scraped public news/history dossiers."""

    def __init__(self, settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
        self.settings = settings
        self.db = db
        self.logger = logger
        self.scraper = PublicNewsScraper(settings, db, logger)

    def _call_ollama_json(self, prompt: str, schema: dict[str, Any], num_predict: int = 550) -> dict[str, Any]:
        url = f"{self.settings.ollama_base_url}/api/generate"
        payload: dict[str, Any] = {
            "model": self.settings.ollama_model,
            "system": LONGFORM_SYSTEM_PROMPT,
            "prompt": prompt,
            "stream": False,
            "format": schema,
            "keep_alive": "2m",
            "options": {
                "temperature": 0.45,
                "num_ctx": 3072,
                "num_predict": num_predict,
            },
        }
        if self.settings.ollama_model.lower().startswith("qwen3"):
            payload["think"] = False

        done_event = threading.Event()
        started = time.monotonic()

        def _heartbeat() -> None:
            while not done_event.wait(15.0):
                elapsed = int(time.monotonic() - started)
                self.logger.info("Generating long-form segment via %s (%ds elapsed)...", self.settings.ollama_model, elapsed)

        ticker = threading.Thread(target=_heartbeat, daemon=True)
        ticker.start()
        try:
            resp = requests.post(url, json=payload, timeout=self.settings.ollama_timeout_sec)
        finally:
            done_event.set()
            ticker.join(timeout=0.5)
        resp.raise_for_status()
        data = resp.json()
        return _extract_json_object(data["response"])

    def _release_ollama(self) -> None:
        try:
            requests.post(
                f"{self.settings.ollama_base_url}/api/generate",
                json={"model": self.settings.ollama_model, "keep_alive": 0},
                timeout=5,
            )
        except Exception:
            pass

    def _generate_outline(self, dossier: NewsDossier, chapter_count: int) -> dict[str, Any]:
        facts_block = "\n".join(f"- {f[:380]}" for f in dossier.summary_facts[:8])
        schema = {
            "type": "object",
            "required": ["title", "description", "hashtags", "chapters"],
            "properties": {
                "title": {"type": "string"},
                "description": {"type": "string"},
                "hashtags": {"type": "array", "minItems": 2, "maxItems": 6, "items": {"type": "string"}},
                "chapters": {
                    "type": "array",
                    "minItems": chapter_count,
                    "maxItems": chapter_count,
                    "items": {
                        "type": "object",
                        "required": ["chapter_number", "chapter_title", "focus_angle"],
                        "properties": {
                            "chapter_number": {"type": "integer"},
                            "chapter_title": {"type": "string"},
                            "focus_angle": {"type": "string"},
                        },
                    },
                },
            },
        }
        prompt = f"""Design a {chapter_count}-chapter YouTube documentary outline (16:9 long-form) based ONLY on these verified public facts:
Headline: {dossier.headline}
Category: {dossier.category}
Region: {dossier.region_hint}
Source: {dossier.source_name} ({dossier.published_at})
Facts:
{facts_block}

Rules:
- Chapter 1 must open with the immediate hook/stakes and why this matters globally today.
- Middle chapters must cover historical context, key actors/geography, and geopolitical/economic ripple effects.
- Final chapter must summarize what to watch next without fabricating predictions.
- Keep title compelling and under 75 characters. Hashtags must start with # without spaces.
Return JSON strictly matching the schema."""
        return self._call_ollama_json(prompt, schema=schema, num_predict=650)

    def _generate_chapter_body(
        self,
        dossier: NewsDossier,
        outline_title: str,
        chapter_num: int,
        total_chapters: int,
        chapter_meta: dict[str, Any],
        previous_summary: str,
    ) -> dict[str, Any]:
        facts_block = "\n".join(f"- {f[:350]}" for f in dossier.summary_facts[:6])
        schema = {
            "type": "object",
            "required": ["narration", "on_screen_bullets", "region_label"],
            "properties": {
                "narration": {"type": "string"},
                "on_screen_bullets": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string"}},
                "region_label": {"type": "string"},
            },
        }
        prompt = f"""Write Chapter {chapter_num} of {total_chapters} for the documentary "{outline_title}".
Chapter Title: {chapter_meta['chapter_title']}
Chapter Focus: {chapter_meta['focus_angle']}
Previous Chapter Recap: {previous_summary or 'Opening chapter'}

Verified Source Facts ({dossier.source_name}, {dossier.published_at}):
{facts_block}

Requirements:
- Write 115 to 150 words of smooth, authoritative spoken narration (short clear sentences, zero stage directions, zero invented numbers).
- Provide 2 to 3 concise on-screen fact bullets (under 10 words each) directly grounded in the facts above.
- Provide a short 1-3 word uppercase region/context label (e.g., "{dossier.region_hint}" or "HISTORICAL CONTEXT").
Return JSON strictly matching the schema."""
        return self._call_ollama_json(prompt, schema=schema, num_predict=420)

    def generate_longform_package(self, run_id: str, prefer_category: str = "auto") -> dict[str, Any]:
        """Scrape a fresh public dossier and generate a multi-chapter documentary package."""
        dossier = self.scraper.gather_dossier(prefer_category=prefer_category)
        chapter_count = max(3, self.settings.longform_chapters)

        try:
            self.logger.info("Generating %d-chapter outline for '%s'...", chapter_count, dossier.headline)
            outline = self._generate_outline(dossier, chapter_count)

            cleaned_tags: list[str] = []
            for tag in outline.get("hashtags", []):
                tok = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
                if tok:
                    cleaned_tags.append(f"#{tok[:40]}")
            if not cleaned_tags:
                cleaned_tags = ["#geopolitics", "#history", "#documentary"]

            chapters_out: list[dict[str, Any]] = []
            prev_recap = ""
            raw_chapters = outline["chapters"][:chapter_count]
            for idx, ch_meta in enumerate(raw_chapters, start=1):
                self.logger.info("Writing chapter %d/%d: %s", idx, chapter_count, ch_meta["chapter_title"])
                body = self._generate_chapter_body(
                    dossier=dossier,
                    outline_title=str(outline["title"]),
                    chapter_num=idx,
                    total_chapters=chapter_count,
                    chapter_meta=ch_meta,
                    previous_summary=prev_recap,
                )
                narration_text = " ".join(str(body["narration"]).split())
                bullets = [str(b).strip()[:90] for b in body.get("on_screen_bullets", []) if str(b).strip()][:3]
                if not bullets:
                    bullets = [ch_meta["chapter_title"]]
                chapters_out.append(
                    {
                        "chapter_number": idx,
                        "chapter_title": str(ch_meta["chapter_title"]).strip(),
                        "region_label": str(body.get("region_label") or dossier.region_hint).strip().upper()[:28],
                        "narration": narration_text,
                        "on_screen_bullets": bullets,
                    }
                )
                prev_recap = narration_text[:220]
        finally:
            self._release_ollama()

        full_narration = " ".join(ch["narration"] for ch in chapters_out)
        package: dict[str, Any] = {
            "format": "16:9",
            "genre": dossier.category,
            "topic": dossier.topic,
            "title": str(outline["title"]).strip()[:85],
            "description": str(outline["description"]).strip(),
            "hashtags": cleaned_tags[:6],
            "source_name": dossier.source_name,
            "source_url": dossier.source_url,
            "published_at": dossier.published_at,
            "region_hint": dossier.region_hint,
            "narration": full_narration,
            "chapters": chapters_out,
        }
        try:
            validate_package_safety(package, source_facts=dossier.summary_facts)
        except SafetyPolicyError as exc:
            self.logger.warning("Long-form package blocked by safety filter (%s); retrying with history dossier.", exc)
            if prefer_category != "history":
                return self.generate_longform_package(run_id, prefer_category="history")
            raise
        self.db.reserve_episode(run_id, package)
        self.logger.info(
            "Reserved long-form documentary '%s' (%d chapters, %d words)",
            package["title"],
            len(chapters_out),
            len(full_narration.split()),
        )
        return package
