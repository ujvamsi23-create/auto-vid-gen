"""Chaptered long-form documentary script generator grounded in scraped public facts."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import asdict
from typing import Any, Callable

import requests

from src.config import Settings
from src.db import HistoryDB
from src.news_scraper import NewsDossier, PublicNewsScraper
from src.ollama_client import generate as generate_ollama
from src.safety_filter import SafetyPolicyError, validate_package_safety
from src.script_gen import _extract_json_object


class SegmentError(ValueError):
    """The model did not finish a usable outline or chapter."""


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _check_outline(outline: dict, count: int) -> None:
    chapters = outline.get("chapters")
    if not (_text(outline.get("title")) and _text(outline.get("description"))
            and isinstance(outline.get("hashtags", []), list)
            and isinstance(chapters, list) and len(chapters) == count
            and all(isinstance(c, dict) and _text(c.get("chapter_title"))
                    and _text(c.get("focus_angle")) for c in chapters)):
        raise SegmentError("Incomplete documentary outline")


LONGFORM_SYSTEM_PROMPT = """You are a neutral, advertiser-friendly documentary writer covering global geography, trade, diplomacy, and verifiable history.
Maintain strict editorial balance. Never take partisan sides, never accuse named individuals or groups of crimes, never include graphic violence, hate, or unverified claims, and never copy source sentences verbatim.
Paraphrase all verified facts into original educational English prose suitable for a broad 16:9 YouTube audience.
Keep all narration and on-screen text free of links, hashtags, credits, file names, IDs and production instructions. End with the story.
Output ONLY valid JSON matching the requested schema."""


class LongformScriptGenerator:
    """Generates chaptered 16:9 documentary scripts from scraped public news/history dossiers."""

    def __init__(self, settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
        self.settings = settings
        self.db = db
        self.logger = logger
        self.scraper = PublicNewsScraper(settings, db, logger)

    def _call_ollama_json(self, prompt: str, schema: dict[str, Any], num_predict: int = 550) -> dict[str, Any]:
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

        data = generate_ollama(self.settings, payload, self.logger, "Generating long-form segment")
        if not isinstance(data, dict) or not _text(data.get("response")):
            raise SegmentError("Missing Ollama response")
        if data.get("done_reason") == "length" or data.get("done") is False:
            raise SegmentError("Ollama stopped before completing the JSON")
        result = _extract_json_object(data["response"])
        if not isinstance(result, dict):
            raise SegmentError("Expected a JSON object")
        return result

    def _retry_segment(self, name: str, generate: Callable[[int], dict]) -> dict:
        for attempt in range(3):
            try:
                return generate(attempt)
            except (requests.Timeout, requests.ConnectionError, requests.HTTPError,
                    requests.exceptions.ChunkedEncodingError, json.JSONDecodeError,
                    SegmentError, SafetyPolicyError) as exc:
                status = exc.response.status_code if isinstance(exc, requests.HTTPError) and exc.response is not None else None
                if isinstance(exc, requests.HTTPError) and status not in {408, 429, 500, 502, 503, 504}:
                    raise
                if attempt == 2:
                    self.logger.error("%s failed after 3 attempts", name)
                    raise
                delay = 5 * (2 ** attempt)
                self.logger.warning("Retrying %s only in %ds (%s, attempt %d/3)",
                                    name, delay, status or type(exc).__name__, attempt + 2)
                time.sleep(delay)

    def _save_draft(self, draft: dict | None) -> None:
        # The existing pipeline lock serializes writers across scheduled and manual jobs.
        with self.db._connect() as conn:
            if draft is None:
                conn.execute("DELETE FROM pipeline_state WHERE key='longform_draft_v1'")
            else:
                conn.execute("INSERT OR REPLACE INTO pipeline_state(key,value,updated_at) "
                             "VALUES('longform_draft_v1',?,CURRENT_TIMESTAMP)",
                             (json.dumps(draft),))

    def _load_draft(self, count: int, category: str) -> dict | None:
        with self.db._connect() as conn:
            row = conn.execute("SELECT value FROM pipeline_state WHERE key='longform_draft_v1'").fetchone()
        if not row:
            return None
        try:
            draft = json.loads(row[0])
            dossier = NewsDossier(**draft["dossier"])
            outline, chapters = draft["outline"], draft["chapters"]
            _check_outline(outline, count)
            if (draft["category"] == category and draft["model"] == self.settings.ollama_model
                    and 0 <= time.time() - draft["created"] < 86400
                    and not self.db.is_duplicate_topic(dossier.topic)
                    and isinstance(chapters, list) and len(chapters) <= count
                    and all(c["chapter_number"] == i and _text(c["narration"])
                            and c["chapter_title"] == outline["chapters"][i-1]["chapter_title"].strip()
                            and _text(c["region_label"]) and isinstance(c["on_screen_bullets"], list)
                            for i, c in enumerate(chapters, 1))):
                return draft
        except (TypeError, KeyError, ValueError, AttributeError):
            self.logger.warning("Discarding unreadable documentary draft")
        self._save_draft(None)
        return None

    def _release_ollama(self) -> None:
        try:
            requests.post(
                f"{self.settings.ollama_base_url}/api/generate",
                json={"model": self.settings.ollama_model, "keep_alive": 0},
                timeout=5,
            )
        except Exception:
            pass

    def _generate_outline(self, dossier: NewsDossier, chapter_count: int, attempt: int = 0) -> dict[str, Any]:
        facts_block = "\n".join(f"- {f[:380]}" for f in dossier.summary_facts[:8])
        def short_text(limit: int) -> dict[str, Any]:
            return {"type": "string", "minLength": 1, "maxLength": limit}

        schema = {
            "type": "object",
            "additionalProperties": False,
            "required": ["title", "description", "hashtags", "chapters"],
            "properties": {
                "title": short_text(75),
                "description": short_text(220),
                "hashtags": {"type": "array", "minItems": 2, "maxItems": 4, "items": short_text(32)},
                "visual_scene": {
                    "type": "string",
                    "enum": ["orbital_cosmos", "kinetic_monolith", "ocean_horizon", "neural_lattice", "terrain_grid"],
                },
                "camera_motion": {
                    "type": "string",
                    "enum": ["slow_orbit", "dolly_push", "flyover"],
                },
                "chapters": {
                    "type": "array",
                    "minItems": chapter_count,
                    "maxItems": chapter_count,
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["chapter_title", "focus_angle"],
                        "properties": {
                            "chapter_title": short_text(55),
                            "focus_angle": short_text(110),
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

Write only an outline. Give the film a short title and a one-sentence description.
Open with a specific question, develop a different factual detail in each chapter, then answer the question.
For each chapter write a 2-5 word heading and one focus sentence under 15 words. Do not write narration.
Do not invent events, numbers, consequences or predictions. Return only the requested JSON."""
        if attempt:
            # A local model can loop in a nested array until the token cap. Give
            # each chapter a fixed slot on retry, without optional production hints.
            slots = {"title": short_text(75), "description": short_text(140)}
            for i in range(1, chapter_count + 1):
                slots[f"heading_{i}"] = short_text(45)
                slots[f"focus_{i}"] = short_text(85)
            schema = {"type": "object", "additionalProperties": False,
                      "properties": slots, "required": list(slots)}
            prompt += "\nUse flat heading_1, focus_1, heading_2, focus_2 fields and continue in order."
        else:
            prompt += "\nUse a chapters array of chapter_title and focus_angle pairs. Include 2-4 relevant hashtags."
        outline = self._call_ollama_json(prompt, schema=schema, num_predict=200 + 80 * chapter_count)
        if attempt:
            outline = {
                "title": outline.get("title"), "description": outline.get("description"),
                "hashtags": [f"#{dossier.category}", "#documentary"],
                "chapters": [{"chapter_title": outline.get(f"heading_{i}"),
                              "focus_angle": outline.get(f"focus_{i}")}
                             for i in range(1, chapter_count + 1)],
            }
        _check_outline(outline, chapter_count)
        for i, chapter in enumerate(outline["chapters"], 1):
            chapter["chapter_number"] = i
        return outline

    def _generate_chapter_body(
        self,
        dossier: NewsDossier,
        outline_title: str,
        chapter_num: int,
        total_chapters: int,
        chapter_meta: dict[str, Any],
        previous_summary: str,
        attempt: int = 0,
    ) -> dict[str, Any]:
        facts_block = "\n".join(f"- {f[:350]}" for f in dossier.summary_facts[:6])
        schema = {
            "type": "object",
            "required": ["narration", "on_screen_bullets", "region_label", "subject"],
            "properties": {
                "narration": {"type": "string"},
                "on_screen_bullets": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string"}},
                "region_label": {"type": "string"},
                "subject": {"type": "string"},
            },
        }
        prompt = f"""Write Chapter {chapter_num} of {total_chapters} for the documentary "{outline_title}".
Chapter Title: {chapter_meta['chapter_title']}
Chapter Focus: {chapter_meta['focus_angle']}
Previous Chapter Recap: {previous_summary or 'Opening chapter'}

Verified Source Facts ({dossier.source_name}, {dossier.published_at}):
{facts_block}

Requirements:
- Write 115 to 150 spoken words. Explain one concrete detail at a time to a curious listener. Use contractions, varied sentences and pauses. No stage directions, invented quotes, repetition, or unsupported numbers.
- Open with a question the available facts can answer. Close with a clear payoff or a transition to the next chapter. Avoid generic subscription requests.
- For subject, choose a specific place, physical object or landmark named in this chapter for a photo search. Use two to four words.
- Provide 2 to 3 concise on-screen fact bullets (under 10 words each) directly grounded in the facts above.
- Provide a short 1-3 word uppercase region/context label (e.g., "{dossier.region_hint}" or "HISTORICAL CONTEXT").
Return JSON strictly matching the schema."""
        if attempt:
            prompt += "\nUse fresh wording, no copied phrases, and finish the entire JSON object."
        return self._call_ollama_json(prompt, schema=schema, num_predict=420 if not attempt else 640)

    def _chapter(self, dossier: NewsDossier, outline: dict[str, Any],
                 chapters: list[dict[str, Any]], attempt: int) -> dict[str, Any]:
        idx = len(chapters) + 1
        meta = outline["chapters"][idx-1]
        body = self._generate_chapter_body(
            dossier=dossier, outline_title=outline["title"], chapter_num=idx,
            total_chapters=len(outline["chapters"]), chapter_meta=meta,
            previous_summary=chapters[-1]["narration"][:220] if chapters else "", attempt=attempt,
        )
        bullets = body.get("on_screen_bullets")
        if not (_text(body.get("narration")) and _text(body.get("region_label"))
                and isinstance(bullets, list) and 2 <= len(bullets) <= 3 and all(map(_text, bullets))):
            raise SegmentError("Incomplete chapter")
        chapter = {
            "chapter_number": idx, "chapter_title": meta["chapter_title"].strip(),
            "region_label": body["region_label"].strip().upper()[:28],
            "narration": " ".join(body["narration"].split()),
            "on_screen_bullets": [b.strip()[:90] for b in bullets],
        }
        if _text(body.get("subject")):
            chapter["subject"] = " ".join(body["subject"].split()[:4])
        candidate = chapters + [chapter]
        validate_package_safety({"chapters": candidate, "narration": " ".join(c["narration"] for c in candidate)},
                                source_facts=dossier.summary_facts)
        return chapter

    def generate_longform_package(self, run_id: str, prefer_category: str = "auto") -> dict[str, Any]:
        """Continue an eligible draft or start a fresh documentary under the pipeline lock."""
        chapter_count = max(3, self.settings.longform_chapters)
        draft = self._load_draft(chapter_count, prefer_category)
        if draft:
            dossier = NewsDossier(**draft["dossier"])
            self.logger.info("Resuming documentary with %d completed chapters", len(draft["chapters"]))
        else:
            try:
                dossier = self.scraper.gather_dossier(prefer_category=prefer_category)
            except (requests.RequestException, RuntimeError):
                self.logger.warning("Retrying dossier collection in 5s")
                time.sleep(5)
                dossier = self.scraper.gather_dossier(prefer_category=prefer_category)
        try:
            if not draft:
                self.logger.info("Generating %d-chapter outline for '%s'...", chapter_count, dossier.headline)
                outline = self._retry_segment("outline", lambda n: self._generate_outline(dossier, chapter_count, n))
                draft = dict(dossier=asdict(dossier), outline=outline, chapters=[], category=prefer_category,
                             created=time.time(), model=self.settings.ollama_model)
                self._save_draft(draft)
            outline = draft["outline"]
            try:
                validate_package_safety({**outline, "topic": dossier.topic})
            except SafetyPolicyError:
                self.db.deferred_documentaries(draft)
                raise

            cleaned_tags: list[str] = []
            for tag in outline.get("hashtags", []):
                tok = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
                if tok:
                    cleaned_tags.append(f"#{tok[:40]}")
            if not cleaned_tags:
                cleaned_tags = ["#geopolitics", "#history", "#documentary"]

            chapters_out = draft["chapters"]
            while len(chapters_out) < chapter_count:
                idx = len(chapters_out) + 1
                ch_meta = outline["chapters"][idx-1]
                self.logger.info("Writing chapter %d/%d: %s", idx, chapter_count, ch_meta["chapter_title"])
                try:
                    chapter = self._retry_segment(f"chapter {idx}/{chapter_count}",
                                                  lambda n: self._chapter(dossier, outline, chapters_out, n))
                except SafetyPolicyError:
                    # A repeatedly rejected topic must not occupy every future slot.
                    # Give partially written scripts one more cycle at this chapter.
                    if not chapters_out or draft.get("blocked_chapter") == idx:
                        self.db.deferred_documentaries(draft)
                        self.logger.warning("Deferred documentary for 24 hours after chapter %d failed review", idx)
                    else:
                        draft["blocked_chapter"] = idx
                        self._save_draft(draft)
                    raise
                chapters_out.append(chapter)
                self._save_draft(draft)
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
            "visual_scene": str(outline.get("visual_scene") or "").strip().lower(),
            "camera_motion": str(outline.get("camera_motion") or "flyover").strip().lower(),
            "source_name": dossier.source_name,
            "source_url": dossier.source_url,
            "published_at": dossier.published_at,
            "region_hint": dossier.region_hint,
            "narration": full_narration,
            "chapters": chapters_out,
        }
        try:
            validate_package_safety(package, source_facts=dossier.summary_facts)
        except SafetyPolicyError:
            self.db.deferred_documentaries(draft)
            raise
        self.db.reserve_episode(run_id, package)
        self._save_draft(None)
        self.logger.info(
            "Reserved long-form documentary '%s' (%d chapters, %d words)",
            package["title"],
            len(chapters_out),
            len(full_narration.split()),
        )
        return package
