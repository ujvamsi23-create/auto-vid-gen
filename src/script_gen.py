"""Local LLM ideation and script generation using Ollama + SQLite deduplication."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from src.config import Settings
from src.db import HistoryDB, normalize_topic
from src.ollama_client import generate as generate_ollama
from src.safety_filter import SafetyPolicyError, validate_package_safety
from src.seed_ingestor import SeedIngestor


SYSTEM_PROMPT = """You are an autonomous cinematic showrunner producing original, high-retention vertical shorts.
Keep all speech and on-screen text free of links, hashtags, credits, file names, IDs and production instructions. End with the story.
Invent fresh premises with vivid spoken rhythm, concrete opening hooks, and zero filler. Avoid copyrighted characters, invented quotes, and cliché openers.
Output ONLY valid JSON matching the requested schema."""


GENRE_PROFILES: dict[str, tuple[str, str]] = {
    "sci-fi": (
        "Original Sci-Fi Micro-Story",
        "Open mid-crisis or with an eerie futuristic discovery. Build suspense quickly with vivid sensory imagery and land an unforgettable twist.",
    ),
    "mystery": (
        "Dark Mystery & Unexplained Enigmas",
        "Open with a chilling real-world anomaly or historical riddle. Layer intriguing clues cleanly and leave the viewer stunned.",
    ),
    "history": (
        "Hidden History & Forgotten Inventions",
        "Open with a shocking forgotten moment or bizarre ancient breakthrough. Reveal why it secretly shaped today's world.",
    ),
    "cosmos": (
        "Mind-Bending Cosmos & Physics",
        "Open with a vivid observation grounded in established physics. Keep the title and hook factual. "
        "Explain one observable phenomenon and how we know what causes it.",
    ),
    "future-tech": (
        "Future Tech & AI Paradoxes",
        "Open with a surprising real-world AI or engineering paradox. Reveal how the hidden mechanism works without dry jargon.",
    ),
    "psychology": (
        "Human Psychology & Brain Glitches",
        "Open by calling out a relatable cognitive bias or split-second mental trap. Prove it with a quick mental test the viewer feels instantly.",
    ),
}

GENRE_ANGLES: dict[str, tuple[str, ...]] = {
    "sci-fi": (
        "deep-ocean research station anomaly",
        "orbital elevator counterweight failure",
        "subsurface glacier biosphere probe",
        "lunar lava tube acoustic echo",
        "cryogenic seed vault awakening",
        "solar sail navigation drift",
    ),
    "mystery": (
        "vanished polar weather expedition",
        "centuries-old bronze mechanism recovered at sea",
        "unexplained acoustic hum inside desert canyons",
        "forgotten Cold War atmospheric balloon payload",
        "deep cave crystal growth anomaly",
        "chartmaker island error that fooled explorers",
    ),
    "history": (
        "ancient hydraulic water clock engineering",
        "Silk Road desert wind-catcher cooling towers",
        "polynesian stick-chart wave navigation",
        "medieval movable type metallurgy",
        "ancient dry-stone earthquake proofing",
        "19th-century mechanical tide predictor",
    ),
    "cosmos": (
        "tidal locking around red dwarf stars",
        "rogue planets drifting without a sun",
        "neutron star crust starquakes",
        "planetary rings forming inside Roche limits",
        "gravitational lensing Einstein crosses",
        "diamond rain deep inside ice giants",
    ),
    "future-tech": (
        "photonic chips computing with laser pulses",
        "aerogel thermal shielding on spacecraft",
        "biomimetic robotics inspired by octopus skin",
        "solid-state radiative sky cooling materials",
        "ultrasonic levitation assembly lines",
        "self-healing microbial concrete",
    ),
    "psychology": (
        "chronostasis stopped-clock optical illusion",
        "spatial landmark memory palace compression",
        "auditory Shepard tone endless pitch illusion",
        "choice overload paralysis in menus",
        "Tetris effect dream pattern carryover",
        "cocktail-party selective hearing filter",
    ),
}


def _example(index: int) -> str:
    """Compute an illustrative result locally. Rotate subjects before varying inputs."""
    cycle, kind = divmod(index, 10)
    n = 8 + cycle % 8
    return (
        f"An unsigned {n} bit integer has {2**n} possible values, including zero.",
        f"A raw square image with {n} pixels per side and three bytes per pixel occupies {n*n*3} bytes before headers or padding.",
        f"A complete undirected network of {n} devices needs {n*(n-1)//2} links, one per pair.",
        f"With equal cost accesses, {n} hits in 20 cache lookups give a hit rate of {n*5} percent.",
        f"A file containing {n} million bytes takes {n} seconds to send at eight million bits per second without overhead.",
        f"An uncompressed mono recording at 16000 samples per second and two bytes per sample needs {n*32000} bytes for {n} seconds without headers.",
        f"A square {n} by {n} input with a three by three convolution, unit stride, no padding and unit dilation gives {n-2} positions per side.",
        f"A circular buffer of {n} slots numbered from zero advances from slot {n-1} to slot 0 by taking the remainder after division by {n}.",
        f"A stack receives the integers 1 through {n} in order. Two pops return {n} then {n-1}.",
        f"A binary tree with {n} levels and every level filled has {2**n-1} nodes including the root.",
    )[kind]


def _shingles(text: str) -> set[tuple[str, ...]]:
    words = normalize_topic(text).split()
    return set(zip(words, words[1:], words[2:], words[3:]))


def _reused_narration(db: HistoryDB, narration: str) -> bool:
    candidate = _shingles(narration)
    with db._connect() as conn:
        for row in conn.execute("SELECT script_json FROM episodes ORDER BY id DESC LIMIT 200"):
            previous = _shingles(json.loads(row[0]).get("narration", ""))
            if previous and len(candidate & previous) >= 0.65 * min(len(candidate), len(previous)):
                return True
    return False


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    """Parse JSON cleanly even if the local LLM wraps output in markdown fences."""
    cleaned = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*\})\s*```", cleaned, flags=re.DOTALL)
    if fence_match:
        cleaned = fence_match.group(1)
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def _validate_lunar_claims(package: dict[str, Any]) -> None:
    """Reject recurring impact and phase misconceptions before they reach speech."""
    text = " ".join(package[k] for k in ("topic", "title", "description", "narration")).lower()
    if not re.search(r"\b(?:moon|lunar)\b", text):
        return
    if "crater" in text and re.search(
        r"\bgentl[ey]\b|\b(?:forever|eternally|never fade|untouched by time)\b", text
    ):
        raise ValueError("Lunar impacts are energetic. Craters slowly change and newer impacts can erase them.")
    if re.search(r"(?:phases?.{0,30}(?:caused by|due to).{0,12}earth.s shadow|earth.s shadow (?:makes|causes) .{0,15}phases?)", text):
        raise ValueError("Ordinary lunar phases depend on how much of the sunlit side we see.")


def _validate_starlight_claims(package: dict[str, Any]) -> None:
    """Catch common light-travel mixups in factual Shorts before reserving a topic."""
    text = " ".join(package[key] for key in ("topic", "title", "description", "narration"))
    text = " ".join(text.lower().split())
    if not re.search(r"\b(?:supernova[es]?|stars?|stellar|light[- ]years?)\b", text):
        return
    if re.search(
        r"\b(?:star)?light (?:arrives?|reach(?:es)? (?:us|earth)) (?:\w+ ){0,3}before "
        r"(?:the |a |its )?(?:event happens|star (?:dies|explodes)|supernova occurs)\b",
        text,
    ):
        raise ValueError("Light from an event reaches us after it happens. Correct the title, premise and narration.")
    if not re.search(r"\b(?:supernova[es]?|light[- ]years?|star (?:explod\w+|died|dies))\b", text):
        return
    if re.search(
        r"\b(?:shock|blast)[- ]?waves? (?:will |would |can )?(?:"
        r"(?:hits?|reach(?:es|ed)?|arrives? (?:at|on)) (?:earth|us) "
        r"(?:today|tonight|now|at the same time as (?:the )?light)"
        r"|(?:travels?|moves?|races?) at (?:the )?speed of light)\b",
        text,
    ):
        raise ValueError("The supernova flash reaching Earth is light. Its shock wave moves much more slowly.")


def _validate_package(pkg: dict[str, Any], expected_scenes: int, seconds: int = 60) -> None:
    """Verify structural completeness and duration constraints."""
    required_top = {"topic", "title", "description", "hashtags", "character_anchor", "narration", "scenes"}
    if not isinstance(pkg, dict):
        raise ValueError("Expected one JSON object")
    missing = required_top - set(pkg.keys())
    if missing:
        raise ValueError(f"LLM output missing keys: {sorted(missing)}")

    for key in required_top - {"scenes", "hashtags"}:
        if not isinstance(pkg[key], str) or not normalize_topic(pkg[key]):
            raise ValueError(f"Expected nonempty text in {key}")
    if len(pkg["title"]) > 100 or len(pkg["description"]) > 1800:
        raise ValueError("Shorten title or description")
    tags = pkg["hashtags"]
    if not isinstance(tags, list) or not 1 <= len(tags) <= 5 or not all(
        isinstance(tag, str) and re.fullmatch(r"#\w{1,40}", tag) for tag in tags
    ):
        raise ValueError("Use one to five #hashtags without spaces")
    scenes = pkg["scenes"]
    if not isinstance(scenes, list) or len(scenes) != expected_scenes:
        raise ValueError(f"Expected exactly {expected_scenes} scenes")

    words = str(pkg["narration"]).split()
    min_words = max(45, int(1.0 * seconds))
    max_words = max(90, int(3.0 * seconds))
    if not min_words <= len(words) <= max_words:
        raise ValueError(f"Narration of {len(words)} words outside target length ({min_words}-{max_words})")
    if len(_shingles(pkg["narration"])) < len(words) * 0.55:
        raise ValueError("Repetitive narration")

    total = 0.0
    seen = set()
    for idx, scene in enumerate(scenes, start=1):
        if not isinstance(scene, dict):
            raise ValueError(f"Expected an object for scene {idx}")
        for key in ("scene_number", "duration_seconds", "visual_prompt", "motion_hint"):
            if key not in scene:
                raise ValueError(f"Scene {idx} missing key '{key}'")
        if type(scene["scene_number"]) is not int or scene["scene_number"] != idx:
            raise ValueError("Number scenes consecutively starting at 1")
        for key in ("visual_prompt", "motion_hint"):
            if not isinstance(scene[key], str) or not scene[key].strip():
                raise ValueError(f"Missing scene {idx} {key}")
        shot = normalize_topic(scene["visual_prompt"])
        if not shot or shot in seen:
            raise ValueError("Use a distinct shot in every scene")
        seen.add(shot)
        dur = scene["duration_seconds"]
        if not isinstance(dur, (float, int)) or not 3.0 <= dur <= 10.0:
            raise ValueError(f"Scene {idx} duration {dur}s outside safe 3-10s bounds")
        total += dur
    if abs(total - seconds) > 0.5:
        raise ValueError(f"Scene durations must sum to {seconds} seconds")


class ScriptGenerator:
    """Generates unique topics, scripts, and visual shot lists via local Ollama."""

    def __init__(self, settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
        self.settings = settings
        self.db = db
        self.logger = logger
        self.seed_ingestor = SeedIngestor(settings, logger)

    def _build_response_schema(self, compact: bool = False) -> dict[str, Any]:
        """Return JSON Schema for Ollama grammar-constrained generation."""
        if compact:
            return {
                "type": "object",
                "required": ["topic", "title", "description", "hashtags", "subject", "narration"],
                "properties": {
                    "topic": {"type": "string"},
                    "title": {"type": "string"},
                    "description": {"type": "string"},
                    "hashtags": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 5,
                        "items": {"type": "string"},
                    },
                    "visual_scene": {
                        "type": "string",
                        "enum": ["orbital_cosmos", "kinetic_monolith", "ocean_horizon", "neural_lattice", "terrain_grid"],
                    },
                    "camera_motion": {
                        "type": "string",
                        "enum": ["slow_orbit", "dolly_push", "flyover"],
                    },
                    "subject": {"type": "string"},
                    "narration": {
                        "type": "array", "minItems": 8, "maxItems": 9,
                        "items": {"type": "string"},
                    },
                },
            }
        count = self.settings.scene_count
        return {
            "type": "object",
            "required": [
                "topic",
                "title",
                "description",
                "hashtags",
                "character_anchor",
                "narration",
                "scenes",
            ],
            "properties": {
                "topic": {"type": "string"},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "hashtags": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 5,
                    "items": {"type": "string"},
                },
                "character_anchor": {"type": "string"},
                "narration": {"type": "string"},
                "scenes": {
                    "type": "array",
                    "minItems": count,
                    "maxItems": count,
                    "items": {
                        "type": "object",
                        "required": [
                            "scene_number",
                            "duration_seconds",
                            "visual_prompt",
                            "motion_hint",
                        ],
                        "properties": {
                            "scene_number": {"type": "integer"},
                            "duration_seconds": {"type": "number"},
                            "visual_prompt": {"type": "string"},
                            "motion_hint": {"type": "string"},
                        },
                    },
                },
            },
        }

    def _call_ollama(self, prompt: str, compact: bool = False) -> str:
        payload = {
            "model": self.settings.ollama_model,
            "system": SYSTEM_PROMPT,
            "prompt": prompt,
            "stream": False,
            "format": self._build_response_schema(compact=compact),
            # Release Ollama VRAM immediately so TTS and Diffusers can load cleanly.
            "keep_alive": 0,
            "options": {
                "temperature": 0.6,
                "num_ctx": 3072,
                "num_predict": 680 if compact else 920,
            },
        }
        if self.settings.ollama_model.lower().startswith("qwen3"):
            payload["think"] = False

        data = generate_ollama(self.settings, payload, self.logger, "Still generating script")
        if "response" not in data:
            raise RuntimeError(f"Unexpected Ollama response payload: {data}")
        return data["response"]

    def _pick_genre(self, index: int) -> tuple[str, str, str]:
        """Rotate genres on multi-genre channels, or honor a fixed CHANNEL_NICHE."""
        niche_clean = self.settings.niche.strip()
        if niche_clean.lower() in {"auto", "multi-genre", "rotating", "all"}:
            configured = [g.strip().lower() for g in self.settings.channel_genres.split(",") if g.strip()]
            valid = [g for g in configured if g in GENRE_PROFILES] or list(GENRE_PROFILES.keys())
            key = valid[index % len(valid)]
            label, direction = GENRE_PROFILES[key]
            return key, label, direction
        return "explainer", niche_clean, "Open with a sharp hook, explain clearly with vivid examples, and land a memorable takeaway."

    def _build_prompt(
        self,
        avoid_topics: list[str],
        inspiration_seeds: list[str] | None = None,
        feedback: str = "",
        compact: bool = False,
        genre_label: str = "",
        genre_direction: str = "",
    ) -> str:
        avoid_block = "\n".join(f"- {t}" for t in avoid_topics[:30]) or "- None yet"
        seeds_block = ""
        if inspiration_seeds:
            formatted_seeds = "\n".join(f"- {s}" for s in inspiration_seeds[:4])
            seeds_block = (
                "\nOptional trending research angles (use ONLY if relevant and original; never copy verbatim):\n"
                f"{formatted_seeds}\n"
            )
        feedback_block = f"\nCorrection required from previous attempt: {feedback}\n" if feedback else ""
        seconds = self.settings.target_duration_sec
        per_scene = round(seconds / self.settings.scene_count, 2)
        active_niche = genre_label or self.settings.niche
        style_note = f"\nStorytelling Direction: {genre_direction}" if genre_direction else ""
        if "cosmos" in active_niche.lower():
            style_note += (
                "\nIf discussing lunar craters, fast impacts excavate rock. No rain or wind erodes "
                "the rims, but later impacts slowly change them. The broad dark plains are basalt. "
                "For phases, explain the visible sunlit portion."
            )
        if compact:
            return f"""Genre: {active_niche} ({self.settings.language}){style_note}
Duration: {seconds}s (~{max(65, int(1.5*seconds))}-{int(2.2*seconds)} spoken words, 8 or 9 sentences).
Write each sentence as a separate array item. Speak to one curious friend. Use contractions.
Vary the rhythm, averaging 12 to 15 words after the hook. Use one concrete example throughout.
Each line must add something new. No headings, numbered lists, or directions for the narrator.
Choose a specific 1 to 3 word subject for a photo search, directly named in the story.
Story structure:
1. Open with a concrete observation in eight words or fewer. Skip greetings, generic setup and "Imagine".
2. Give one clear explanation by sentence three. Use a familiar comparison and one surprising detail.
3. Resolve the opening question. End with a detail that changes what the opening meant. No generic subscription request.
Do not invent discoveries, dates, quotations or sources. Clearly identify fictional premises as fiction.
Use established observations. Never add an unverified number, promise, or absolute claim for drama.
Never promise footage, audio samples, tests or objects the renderer cannot show. No spoken production notes.
Title: name the phenomenon and the puzzle in under 55 characters. Deliver the answer in the narration.
Choose your own visual_scene (orbital_cosmos, kinetic_monolith, ocean_horizon, neural_lattice, terrain_grid) and camera_motion (slow_orbit, dolly_push, flyover) that best fits your story.
{seeds_block}
Do NOT repeat any of these covered topics:
{avoid_block}
{feedback_block}
Return strict JSON:
{{
  "topic": "concise unique topic premise",
  "title": "high-CTR curiosity title under 55 characters",
  "description": "engaging 2-sentence SEO summary",
  "hashtags": ["#shorts", "#storytelling"],
  "visual_scene": "orbital_cosmos",
  "camera_motion": "slow_orbit",
  "subject": "photograph subject",
  "narration": ["opening observation", "context", "explanation", "example", "detail", "comparison", "consequence", "payoff"]
}}"""
        return f"""Create an original short-form video package engineered for high retention and watch-time completion.
Genre / Niche: {active_niche}
Language & Tone: {self.settings.language}, punchy, cinematic, natural spoken rhythm.{style_note}
Target duration: {seconds} seconds across exactly {self.settings.scene_count} distinct scenes ({per_scene}s each).
Narration length: {int(1.8*seconds)} to {int(2.3*seconds)} words total (strictly under {int(2.8*seconds)} words). Open in the first 3 seconds with a sharp curiosity hook and end with a concise question to boost comments.
Maintain strict visual consistency by defining a concise "character_anchor" description (under 15 words), and keep each scene's "visual_prompt" concise (6-12 words describing a distinct camera angle or diagram step; the pipeline prepends character_anchor automatically).
{seeds_block}
Do NOT repeat or closely resemble any of these previously covered topics:
{avoid_block}
{feedback_block}
Return strict JSON with this exact structure:
{{
  "topic": "concise unique topic premise",
  "title": "accurate title under 60 characters",
  "description": "short summary mentioning AI animation",
  "hashtags": ["#shorts", "#animation"],
  "character_anchor": "brief recurring subject, lighting and art style",
  "narration": "complete voiceover script without stage directions",
  "scenes": [
    {{
      "scene_number": 1,
      "duration_seconds": {per_scene},
      "visual_prompt": "concise 6-12 word unique shot/diagram angle (vertical 9:16)",
      "motion_hint": "subtle single-subject or camera motion (e.g. slow push-in)"
    }}
  ]
}}"""

    @staticmethod
    def _normalize_package(package: dict[str, Any], scene_count: int, target_duration: int) -> None:
        """Normalize minor 4B-LLM formatting drift before strict validation."""
        if not isinstance(package, dict):
            return
        lines = package.get("narration")
        if isinstance(lines, list):
            sentences = []
            seen = set()
            for line in lines:
                if not isinstance(line, str) or not normalize_topic(line):
                    raise ValueError("Write complete spoken sentences")
                line = " ".join(line.split())
                key = normalize_topic(line)
                if key in seen or re.search(r"\[|\]|^(?:scene|narrator|hook|voiceover|payoff)\s*:", line.replace("[EXAMPLE]", ""), re.I):
                    raise ValueError("Remove repeated sentences, labels and production directions")
                seen.add(key)
                sentences.append(line if line.endswith((".", "?", "!")) else line + ".")
            package["narration"] = " ".join(sentences)
        tags = package.get("hashtags")
        if isinstance(tags, list):
            cleaned_tags: list[str] = []
            for tag in tags:
                token = re.sub(r"[^A-Za-z0-9_]", "", str(tag).lstrip("#"))
                if token:
                    cleaned_tags.append(f"#{token[:40]}")
            if cleaned_tags:
                package["hashtags"] = cleaned_tags[:5]

        framings = [
            "wide establishing view",
            "step-by-step diagram close-up",
            "isometric system view",
            "tight focal detail shot",
            "overhead blueprint angle",
            "split-screen comparison",
            "high-contrast macro view",
            "progressive state trace",
            "low-angle dramatic reveal",
            "clean summary recap frame",
        ]
        if str(package.get("visual_scene", "")).strip().lower() not in {"orbital_cosmos", "kinetic_monolith", "ocean_horizon", "neural_lattice", "terrain_grid"}:
            from src.studio_gl import pick_scene_for_story
            package["visual_scene"] = pick_scene_for_story(str(package.get("topic") or package.get("title") or ""), str(package.get("genre") or ""))
        if str(package.get("camera_motion", "")).strip().lower() not in {"slow_orbit", "dolly_push", "flyover"}:
            package["camera_motion"] = "slow_orbit"
        if not str(package.get("character_anchor", "")).strip():
            package["character_anchor"] = "clean minimal dark-slate vector diagram with glowing mint highlights"
        if "scenes" not in package or not isinstance(package.get("scenes"), list) or not package["scenes"]:
            per_scene = round(target_duration / scene_count, 2)
            anchor = str(package["character_anchor"]).strip()
            package["scenes"] = [
                {
                    "scene_number": idx,
                    "duration_seconds": (
                        round(target_duration - per_scene * (scene_count - 1), 2)
                        if idx == scene_count
                        else per_scene
                    ),
                    "visual_prompt": f"{anchor}, {framings[(idx - 1) % len(framings)]}",
                    "motion_hint": "subtle push-in",
                }
                for idx in range(1, scene_count + 1)
            ]
        scenes = package.get("scenes")
        if isinstance(scenes, list) and len(scenes) == scene_count:
            seen_shots: set[str] = set()
            total_dur = 0.0
            for idx, scene in enumerate(scenes, start=1):
                if not isinstance(scene, dict):
                    continue
                scene["scene_number"] = idx
                vp = str(scene.get("visual_prompt", "")).strip()
                norm_vp = normalize_topic(vp)
                if vp and norm_vp in seen_shots:
                    vp = f"{vp}, {framings[(idx - 1) % len(framings)]}"
                    scene["visual_prompt"] = vp
                    norm_vp = normalize_topic(vp)
                seen_shots.add(norm_vp)
                if not str(scene.get("motion_hint", "")).strip():
                    scene["motion_hint"] = "subtle push-in"
                dur = scene.get("duration_seconds")
                if isinstance(dur, (int, float)) and 3.0 <= dur <= 10.0:
                    total_dur += float(dur)
                else:
                    total_dur = -1.0
            if total_dur < 0 or abs(total_dur - target_duration) > 0.5:
                per_scene = round(target_duration / scene_count, 2)
                for idx, scene in enumerate(scenes):
                    if isinstance(scene, dict):
                        scene["duration_seconds"] = (
                            round(target_duration - per_scene * (scene_count - 1), 2)
                            if idx == scene_count - 1
                            else per_scene
                        )

    def generate_unique_package(self, run_id: str, max_attempts: int = 4) -> dict[str, Any]:
        """Generate, validate, deduplicate, and persist a new production package."""
        recent_topics = self.db.get_recent_topics(limit=50)
        inspiration_seeds = self.seed_ingestor.fetch_inspiration_seeds(limit_per_feed=3)
        with self.db._connect() as conn:
            index = conn.execute("SELECT count(*) FROM episodes").fetchone()[0]
        genre_key, genre_label, genre_direction = self._pick_genre(index)
        if genre_key in GENRE_ANGLES:
            angles = GENRE_ANGLES[genre_key]
            angle = angles[(index // max(1, len(GENRE_PROFILES))) % len(angles)]
            genre_direction = f"{genre_direction} Fresh subject angle for this episode: {angle}."
        technical = re.search(r"comput|programming|software|coding|algorithm", self.settings.niche, re.I) and (
            "english" in self.settings.language.lower() or self.settings.language.lower() == "en"
        )
        compact = self.settings.renderer == "windows"
        feedback = ""
        safety_rejections = 0

        for attempt in range(1, max_attempts + 1):
            self.logger.info(
                "Generating script via Ollama (%s, genre=%s), attempt %d/%d",
                self.settings.ollama_model,
                genre_key,
                attempt,
                max_attempts,
            )
            prompt = self._build_prompt(
                recent_topics,
                inspiration_seeds=inspiration_seeds if genre_key in {"future-tech", "cosmos", "explainer"} else None,
                feedback=feedback,
                compact=compact,
                genre_label=genre_label,
                genre_direction=genre_direction,
            )
            if technical:
                example = _example(index)
                prompt += (
                    "\nExplain why this worked example gives its result. Include the following "
                    "example in narration by writing [EXAMPLE] once where it should be spoken. "
                    "Show intermediate reasoning through an original visual demonstration. "
                    "Avoid unsupported claims and extra statistics.\n" + example
                )
            try:
                raw_output = self._call_ollama(prompt, compact=compact)
                package = _extract_json_object(raw_output)
                self._normalize_package(package, self.settings.scene_count, self.settings.target_duration_sec)
                if technical and isinstance(package, dict) and isinstance(package.get("narration"), str):
                    package["narration"] = package["narration"].replace("[EXAMPLE]", example)
                _validate_package(package, self.settings.scene_count, self.settings.target_duration_sec)
                if genre_key != "sci-fi":
                    _validate_lunar_claims(package)
                    _validate_starlight_claims(package)
                if technical:
                    if package["narration"].count(example) != 1:
                        raise ValueError("Use [EXAMPLE] exactly once in narration")
                    package["worked_example"] = example
            except Exception as exc:
                self.logger.warning("Script generation/validation failed on attempt %d: %s", attempt, exc)
                feedback = str(exc)
                continue

            topic = str(package["topic"]).strip()
            if self.db.is_duplicate_topic(topic) or _reused_narration(self.db, package["narration"]):
                index += 1
                self.logger.warning("Topic '%s' matched historical duplicate; regenerating.", topic)
                recent_topics.insert(0, topic)
                feedback = f"Topic '{topic}' was already used. Invent a completely different premise."
                continue

            # Ensure character_anchor is injected if the LLM omitted it in any scene prompt.
            anchor = str(package["character_anchor"]).strip()
            for scene in package["scenes"]:
                vp = str(scene["visual_prompt"]).strip()
                if anchor and anchor.lower() not in vp.lower():
                    scene["visual_prompt"] = f"{anchor}, {vp}"

            try:
                validate_package_safety(package)
            except SafetyPolicyError as safety_exc:
                self.logger.warning("Short script rejected by safety filter on attempt %d: %s", attempt, safety_exc)
                # Repeating the same news seeds can reproduce the rejected premise on every retry.
                inspiration_seeds = []
                safety_rejections += 1
                if safety_rejections >= 2:
                    genre_key, genre_label, genre_direction = self._pick_genre(index + safety_rejections - 1)
                feedback = "Choose a different family-friendly topic with no violence, accusations, or quotes."
                if genre_key == "cosmos":
                    feedback += " Choose a peaceful sky observation such as lunar phases, eclipses, or planetary orbits."
                continue

            package["genre"] = genre_key
            self.db.reserve_episode(run_id, package)
            self.logger.info("Reserved unique topic '%s' (%s) [genre=%s]", topic, package["title"], genre_key)
            return package

        raise RuntimeError(f"Failed to generate a valid, non-duplicate script after {max_attempts} attempts.")
