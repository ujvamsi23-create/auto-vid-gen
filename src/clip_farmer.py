"""Original commentary and skits over screened, reusable footage."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

import requests

from src.config import Settings
from src.db import HistoryDB
from src.media_utils import USER_AGENT, TimedBeat, synthesize_continuous_speech
from src.music_gen import build_voice_bgm_filter, prepare_background_music
from src.ollama_client import generate as generate_ollama
from src.process_utils import hidden_subprocess_kwargs
from src.public_copy import spoken_issue
from src.render_guardrails import (
    audit_rendered_video,
    compute_framing_plan,
    full_hd,
    probe_media_dimensions,
    score_clip_alignment,
    validate_pre_render_package,
)
from src.safety_filter import SafetyPolicyError, validate_package_safety
from src.script_gen import _extract_json_object, _validate_lunar_claims, _validate_starlight_claims
from src.studio_gl import build_subscribe_overlay_png


CLIP_THEMES: tuple[tuple[str, str, str], ...] = (
    ("orbital robotics", "nasa satellite deployment spacewalk", "comedy commentary"),
    ("deep ocean discoveries", "underwater volcano ocean exploration", "amazed documentary"),
    ("historical aviation", "vintage aircraft flight wind tunnel", "high-energy storytelling"),
    ("extreme weather physics", "hurricane storm formation earth satellite", "vivid breakdown"),
    ("cooling a rocket nozzle", "rocket engine test", "engineering explainer"),
    ("everyday AI & tech satire", "retro computer laboratory robotics", "witty comedy dialogue"),
    ("solar observatory mysteries", "solar flare corona nasa observatory", "dramatic space breakdown"),
    ("iceberg & glacier dynamics", "arctic glacier calving ocean satellite", "cinematic wonder"),
    ("martian rover engineering", "mars rover terrain crater nasa", "curiosity storytelling"),
    ("magnetic aurora physics", "aurora borealis earth atmosphere space", "visual science hook"),
    ("mechanical computing pioneers", "vintage mechanical calculator laboratory", "quirky history satire"),
    ("deep space telescopes", "nebula galaxy telescope mirror nasa", "fast wonder hook"),
    ("wheel tracks on Mars", "Curiosity rover tracks", "field observation"),
    ("how clouds cast shadows from orbit", "cloud shadows Earth", "visual science hook"),
    ("flight feathers and silent turns", "owl flight", "nature documentary"),
    ("folding mirrors on a space telescope", "Webb mirror deployment", "engineering"),
    ("sand dunes moving across a desert", "sand dunes", "visual science hook"),
    ("the shadow of a mountain at sunrise", "mountain shadow sunrise", "observation"),
    ("reusable rocket landings", "rocket landing", "engineering"),
    ("why ocean waves bend near shore", "breaking waves", "nature documentary"),
    ("a spacesuit glove on a spacewalk", "spacewalk gloves", "engineering"),
    ("the changing shape of a river bend", "meandering river", "satellite view"),
    ("how pelicans glide above waves", "pelicans gliding", "nature documentary"),
    ("sunlight reflecting off the ocean from space", "ocean sunglint", "satellite view"),
)


def _theme_candidates(db: HistoryDB, index: int):
    """Try unused subjects first, then request new angles within familiar themes."""
    offset = index % len(CLIP_THEMES)
    rotation = CLIP_THEMES[offset:] + CLIP_THEMES[:offset]
    return sorted(rotation, key=lambda theme: db.is_duplicate_topic(theme[0]))


def validate_commentary(pkg, is_long):
    """Review actual speech before reserving the episode and downloading media."""
    issue = spoken_issue(pkg)
    if issue:
        raise ValueError(issue)
    narration = str(pkg.get("narration") or "")
    if len(narration.split()) < (200 if is_long else 55):
        raise ValueError("Commentary too short")
    # Source sound is discarded in the edit, so the narrator cannot cue it.
    if re.search(r"\b(?:can you hear|listen to (?:this|the sound)|turn (?:up |on )?your volume)\b", narration, re.I):
        raise ValueError("Commentary promises source audio")
    if re.search(r"\b(?:first up|next we have|stay curious|like and subscribe|cosmic ballet)\b", narration, re.I):
        raise ValueError("Replace stock transitions with a specific explanation")
    _validate_lunar_claims(pkg)
    _validate_starlight_claims(pkg)

COMEDY_VOICES: dict[str, tuple[str, str]] = {
    "ROHAN": ("en-IN-PrabhatNeural", "-2%"),
    "MISHRA": ("en-US-BrianMultilingualNeural", "+0%"),
    "NOVA": ("en-US-EmmaMultilingualNeural", "-3%"),
}


@dataclass(frozen=True)
class ClaimFreeClip:
    """Verified public-domain or permissive CC video clip."""

    path: Path
    title: str
    credit: str
    alignment: float = 1.0


def fetch_claim_free_clips(
    query: str,
    out_dir: Path,
    max_clips: int = 5,
    min_alignment: float = 0.55,
) -> list[ClaimFreeClip]:
    """Consider aligned footage that does not require public license links."""
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    clips: list[ClaimFreeClip] = []
    seen_urls: set[str] = set()

    words = [w for w in re.findall(r"[A-Za-z0-9]+", str(query or "")) if len(w) > 2]
    search_queries: list[str] = []
    for candidate in (" ".join(words[:5]), " ".join(words[:2]), words[0] if words else ""):
        if candidate and candidate not in search_queries:
            search_queries.append(candidate)
    if not search_queries:
        return clips

    # 1. NASA Image & Video Library (original NASA footage)
    for q in search_queries:
        if len(clips) >= max_clips:
            break
        try:
            r = requests.get(
                "https://images-api.nasa.gov/search",
                params={"q": q, "media_type": "video"},
                headers=headers,
                timeout=6,
            )
            r.raise_for_status()
            for item in r.json().get("collection", {}).get("items", [])[:6]:
                if len(clips) >= max_clips:
                    break
                manifest_url = str(item.get("href", ""))
                meta = (item.get("data") or [{}])[0]
                if re.search(r"copyright|©|all rights reserved|licensed by|\bmusic\b|soundtrack|courtesy of", str(meta.get("description", "")), re.I):
                    continue
                title = str(meta.get("title") or "NASA Video")[:80]
                align = score_clip_alignment(query, title)
                if align < min_alignment or not manifest_url.endswith(".json"):
                    continue
                assets = requests.get(manifest_url, headers=headers, timeout=6).json()
                mp4_url = next((u for suffix in ("~large.mp4", "~orig.mp4", "~medium.mp4")
                                for u in assets if isinstance(u, str) and u.lower().endswith(suffix)), "")
                if not mp4_url or mp4_url in seen_urls:
                    continue
                seen_urls.add(mp4_url)
                target = out_dir / f"nasa_clip_{len(clips):02d}.mp4"
                total_bytes = 0
                with requests.get(mp4_url, headers=headers, timeout=20, stream=True) as vr:
                    vr.raise_for_status()
                    if int(vr.headers.get("Content-Length") or 0) > 120_000_000:
                        continue
                    with target.open("wb") as f:
                        for chunk in vr.iter_content(chunk_size=131072):
                            if chunk:
                                total_bytes += len(chunk)
                                if total_bytes > 120_000_000:
                                    break
                                f.write(chunk)
                if 50_000 < total_bytes <= 120_000_000:
                    clips.append(ClaimFreeClip(path=target, title=title, credit=f"NASA Video ({title}) https://images.nasa.gov/details/{meta.get('nasa_id', '')}", alignment=align))
                else:
                    target.unlink(missing_ok=True)
        except Exception:
            continue

    # 2. Wikimedia Commons Video Search (only public domain and CC0)
    for q in search_queries[:2]:
        if len(clips) >= max_clips:
            break
        try:
            r = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrnamespace": 6,
                    "gsrsearch": f"{q} filetype:video",
                    "gsrlimit": 8,
                    "prop": "imageinfo",
                    "iiprop": "url|size|extmetadata",
                    "format": "json",
                },
                headers=headers,
                timeout=6,
            )
            r.raise_for_status()
            for page in r.json().get("query", {}).get("pages", {}).values():
                if len(clips) >= max_clips:
                    break
                title = str(page.get("title", "Wikimedia Video"))[:80]
                align = score_clip_alignment(query, title)
                if align < min_alignment:
                    continue
                info = (page.get("imageinfo") or [{}])[0]
                ext = info.get("extmetadata", {})
                lic = str(ext.get("LicenseShortName", {}).get("value", ""))
                if lic not in ("Public domain", "CC0") or str(ext.get("AttributionRequired", {}).get("value", "")).lower() == "true":
                    continue
                if not full_hd(int(info.get("width", 0)), int(info.get("height", 0))):
                    continue
                url = str(info.get("url", ""))
                size_bytes = int(info.get("size", 0))
                if not url or url in seen_urls or not url.lower().endswith((".mp4", ".webm")) or size_bytes > 25_000_000:
                    continue
                seen_urls.add(url)
                vr = requests.get(url, headers=headers, timeout=20)
                vr.raise_for_status()
                target = out_dir / f"commons_clip_{len(clips):02d}{Path(url).suffix.lower()}"
                target.write_bytes(vr.content)
                clips.append(
                    ClaimFreeClip(
                        path=target,
                        title=title,
                        credit=f"{title} — https://commons.wikimedia.org/wiki/{quote(title.replace(' ', '_'))} ({lic})",
                        alignment=align,
                    )
                )
        except Exception:
            continue

    # 3. Only silent films with a public-domain declaration in the Prelinger collection.
    if len(clips) < max_clips:
        try:
            q_terms = " AND ".join(words[:3]) if words else query
            r = requests.get(
                "https://archive.org/advancedsearch.php",
                params={
                    "q": f"({q_terms}) AND mediatype:movies AND collection:prelinger AND licenseurl:*publicdomain*",
                    "fl[]": ["identifier", "title", "creator", "licenseurl", "collection", "sound"],
                    "rows": 8,
                    "output": "json",
                },
                headers=headers,
                timeout=7,
            )
            r.raise_for_status()
            for doc in r.json().get("response", {}).get("docs", []):
                if len(clips) >= max_clips:
                    break
                ident = str(doc.get("identifier", "")).strip()
                title = str(doc.get("title", ident))[:80]
                lic_url = str(doc.get("licenseurl", ""))
                creator = str(doc.get("creator", "Internet Archive Creator"))[:50]
                if not re.fullmatch(r"[\w-]+", ident) or not re.fullmatch(
                        r"https?://creativecommons\.org/publicdomain/(?:zero|mark)/1\.0/?", lic_url):
                    continue
                if "prelinger" not in doc.get("collection", []) or str(doc.get("sound", "")).lower() != "silent":
                    continue
                align = score_clip_alignment(query, title)
                if align < min_alignment:
                    continue
                meta = requests.get(f"https://archive.org/metadata/{ident}/files", headers=headers, timeout=6).json()
                mp4_file = next(
                    (
                        f for f in meta.get("result", [])
                        if isinstance(f, dict)
                        and str(f.get("name", "")).lower().endswith(".mp4")
                        and 80_000 <= int(f.get("size", 0) or 0) <= 22_000_000
                    ),
                    None,
                )
                if not mp4_file:
                    continue
                mp4_url = f"https://archive.org/download/{ident}/{quote(str(mp4_file['name']))}"
                if mp4_url in seen_urls:
                    continue
                seen_urls.add(mp4_url)
                vr = requests.get(mp4_url, headers=headers, timeout=20)
                vr.raise_for_status()
                target = out_dir / f"ia_clip_{len(clips):02d}.mp4"
                target.write_bytes(vr.content)
                clips.append(
                    ClaimFreeClip(
                        path=target,
                        title=title,
                        credit=f"{title} by {creator} — https://archive.org/details/{ident} ({lic_url})",
                        alignment=align,
                    )
                )
        except Exception:
            pass

    clips.sort(key=lambda c: c.alignment, reverse=True)
    return clips


def _write_srt(beats: list[TimedBeat], out_srt: Path) -> Path:
    def fmt_ts(sec: float) -> str:
        ms = max(0, int(round(sec * 1000)))
        h, ms = divmod(ms, 3_600_000)
        m, ms = divmod(ms, 60_000)
        s, ms = divmod(ms, 1000)
        return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"

    blocks: list[str] = []
    for idx, b in enumerate(beats, start=1):
        blocks.append(f"{idx}\n{fmt_ts(b.start_sec)} --> {fmt_ts(b.end_sec)}\n{b.text}\n")
    out_srt.write_text("\n".join(blocks), encoding="utf-8")
    return out_srt


def _synthesize_skit_dialogue(
    dialogue: list[dict[str, str]],
    root: Path,
    ffmpeg: str,
    fps: int,
) -> tuple[Path, list[TimedBeat], float]:
    """Synthesize original dialogue with timed captions."""
    wavs: list[Path] = []
    all_beats: list[TimedBeat] = []
    offset_sec = 0.0
    for idx, line in enumerate(dialogue):
        speaker = str(line.get("speaker", "ROHAN")).upper()
        spoken = str(line.get("line", "")).strip()
        if not spoken:
            continue
        voice, rate = COMEDY_VOICES.get(speaker, COMEDY_VOICES["ROHAN"])
        sub_dir = root / f"line_{idx:02d}"
        sub_dir.mkdir(parents=True, exist_ok=True)
        wav, beats, dur = synthesize_continuous_speech(
            full_text=spoken,
            root=sub_dir,
            ffmpeg=ffmpeg,
            voice=voice,
            rate=rate,
            fps=fps,
            words_per_beat=4,
            out_wav_name="line.wav",
        )
        wavs.append(wav)
        for b in beats:
            all_beats.append(
                TimedBeat(
                    text=b.text,
                    start_sec=offset_sec + b.start_sec,
                    end_sec=offset_sec + b.end_sec,
                    frame_count=b.frame_count,
                    word_timings=tuple((w, offset_sec + ws, offset_sec + we) for w, ws, we in b.word_timings),
                )
            )
        offset_sec += dur

    combined = root / "voice.wav"
    with wave.open(str(combined), "wb") as dest:
        for i, cw in enumerate(wavs):
            with wave.open(str(cw), "rb") as src:
                if i == 0:
                    dest.setparams(src.getparams())
                dest.writeframes(src.readframes(src.getnframes()))
    return combined, all_beats, offset_sec


class ClipFarmGenerator:
    """Generate original commentary and multi-character sketches."""

    def __init__(self, settings: Settings, db: HistoryDB, logger: logging.Logger) -> None:
        self.settings = settings
        self.db = db
        self.logger = logger

    def generate_package(self, run_id: str, video_format: str = "clip_short") -> dict[str, Any]:
        is_long = video_format == "clip_long"
        from src.creator_clips import next_cut
        reviewed = next_cut(self.settings, self.db, is_long, self.logger)
        if reviewed:
            self.db.reserve_episode(run_id, reviewed)
            self.logger.info("Reserved reviewed %s '%s'", video_format, reviewed["title"])
            return reviewed
        with self.db._connect() as conn:
            ep_idx = conn.execute("SELECT count(*) FROM episodes").fetchone()[0]
        recent_topics = list(self.db.get_recent_topics(limit=35))

        for attempt, (theme_label, clip_query, tone) in enumerate(_theme_candidates(self.db, ep_idx)[:4]):
            use_comedy_skit = (not is_long) and ((ep_idx + attempt) % 2 == 1 or "comedy" in tone)
            avoid = "\n".join(f"- {t}" for t in recent_topics[:35]) or "- None yet"

            if use_comedy_skit:
                schema = {
                    "type": "object",
                    "required": ["topic", "title", "description", "hashtags", "clip_query", "dialogue"],
                    "properties": {
                        "topic": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "hashtags": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "string"}},
                        "clip_query": {"type": "string"},
                        "dialogue": {
                            "type": "array",
                            "minItems": 6,
                            "maxItems": 8,
                            "items": {
                                "type": "object",
                                "required": ["speaker", "line"],
                                "properties": {
                                    "speaker": {"type": "string", "enum": ["ROHAN", "MISHRA", "NOVA"]},
                                    "line": {"type": "string"},
                                },
                            },
                        },
                    },
                }
                prompt = f"""Write a punchy, hilarious 45-second multi-character comedy skit inspired by fast conversational Indian/global relatable humor (original cast: ROHAN overconfident dreamer, MISHRA deadpan uncle, NOVA overly literal AI).
Theme: {theme_label}
Visual backdrop search words (keep clip_query strictly aligned to what appears in the skit): {clip_query}
Retention & Growth: Open immediately on a relatable punchline/contradiction, build rapid comedic escalation, and end on a short callback to the opening joke. Omit channel plugs.
Use original dialogue and fictional characters. No profanity, real celebrities or copied catchphrases.
Do NOT repeat or loosely copy any of these topics:
{avoid}
Return JSON strictly matching schema."""
            else:
                word_range = "320 to 420 words" if is_long else "95 to 135 words"
                schema = {
                    "type": "object",
                    "required": ["topic", "title", "description", "hashtags", "clip_query", "narration"],
                    "properties": {
                        "topic": {"type": "string"},
                        "title": {"type": "string"},
                        "description": {"type": "string"},
                        "hashtags": {"type": "array", "minItems": 2, "maxItems": 5, "items": {"type": "string"}},
                        "clip_query": {"type": "string"},
                        "narration": {
                            "type": "array", "items": {"type": "string"},
                            "minItems": 22 if is_long else 8,
                            "maxItems": 28 if is_long else 10,
                        },
                    },
                }
                prompt = f"""Write a high-retention commentary script for a public-domain video clip compilation ({'16:9 long-form' if is_long else '9:16 short'}).
Theme: {theme_label} | Tone: {tone}
Choose a specific new question within the theme and use it as the topic. Use one spoken sentence per array item.
Give a concrete example, show cause and effect, and avoid unsupported statistics or invented events.
Visual clip query (keep clip_query literal and aligned to actual public-domain footage): {clip_query}
Word count: {word_range}. Open in sentence 1 with an irresistible visual mystery hook, build curiosity mid-video, and resolve the opening mystery in the final line. Speak conversationally, with no channel plugs or stage directions. Zero textbook stiffness, zero controversy.
Do NOT repeat or loosely copy any of these topics:
{avoid}
Return JSON strictly matching schema."""

            schema["additionalProperties"] = False
            if use_comedy_skit:
                schema["properties"]["dialogue"]["items"]["additionalProperties"] = False
            payload = {
                "model": self.settings.ollama_model,
                "system": ("Write original comedy and commentary. Each narration or dialogue line must be a "
                           "spoken sentence. End at the payoff. Keep hashtags in their own field. Never include "
                           "URLs, music or video details, file names, credits, IDs, durations or production notes. "
                           "Return only the requested JSON."),
                "prompt": prompt,
                "stream": False,
                "format": schema,
                "keep_alive": 0,
                "options": {"temperature": 0.68, "num_ctx": 3072, "num_predict": 1200 if is_long else 600},
            }
            data = generate_ollama(self.settings, payload, self.logger, f"Generating {video_format} script")
            try:
                pkg = _extract_json_object(data["response"])
                # Only the local review queue may reference creator footage.
                pkg.pop("creator_cut", None)
            except (ValueError, json.JSONDecodeError) as exc:
                self.logger.warning("Clip-farm JSON parse failed on attempt %d (%s); rotating theme...", attempt + 1, exc)
                continue
            if use_comedy_skit:
                dlg = pkg.get("dialogue") or []
                narration = " ".join(str(x.get("line", "")).strip() for x in dlg if isinstance(x, dict))
                pkg["narration"] = narration
                pkg["mode"] = "comedy_skit"
            else:
                pkg["mode"] = "clip_commentary"
                sentences = pkg.get("narration")
                if isinstance(sentences, list):
                    pkg["narration"] = " ".join(s.strip() for s in sentences if isinstance(s, str))
                try:
                    validate_commentary(pkg, is_long)
                except (KeyError, ValueError) as exc:
                    self.logger.warning("Commentary failed review (%s)", exc)
                    continue
            pkg["format"] = "16:9" if is_long else "9:16"
            pkg["genre"] = "comedy" if use_comedy_skit else "future-tech"
            pkg["is_clip_farm"] = True
            tags = [f"#{re.sub(r'[^A-Za-z0-9_]', '', str(t).lstrip('#'))[:40]}" for t in pkg.get("hashtags", [])]
            tags = [t for t in tags if len(t) > 1][:5]
            if not is_long and "#shorts" not in [t.lower() for t in tags]:
                tags = (["#shorts"] + tags)[:5]
            pkg["hashtags"] = tags or (["#documentary"] if is_long else ["#shorts", "#storytelling"])

            topic = str(pkg.get("topic") or "").strip()
            if not topic or not pkg.get("narration") or self.db.is_duplicate_topic(topic):
                self.logger.warning("Clip-farm topic skipped or duplicated on attempt %d", attempt + 1)
                if topic:
                    recent_topics.insert(0, topic)
                continue
            try:
                validate_package_safety(pkg)
            except SafetyPolicyError as exc:
                self.logger.warning("Clip-farm script rejected (%s), retrying...", exc)
                recent_topics.insert(0, topic)
                continue

            self.db.reserve_episode(run_id, pkg)
            self.logger.info("Reserved %s '%s' (%s)", video_format, pkg["title"], pkg["mode"])
            return pkg

        raise RuntimeError(f"Failed to generate unique safe {video_format} package")


def assemble_kinetic_clip_video(
    *,
    clips: list[ClaimFreeClip],
    voice_wav: Path,
    bgm_wav: Path,
    timed_beats: list[TimedBeat],
    total_dur: float,
    output: Path,
    ffmpeg: str,
    root: Path,
    is_long: bool = False,
) -> Path:
    """Cut aspect-guarded public-domain clips cleanly with speech, stereo BGM, captions, and Subscribe badge."""
    w, h = (1920, 1080) if is_long else (1080, 1920)
    srt_path = _write_srt(timed_beats, root / "subs.srt")

    # Pre-render aspect framing guard: validate clip resolution & choose ambient_fit when AR diverges
    valid_plans: list[tuple[ClaimFreeClip, str]] = []
    for clip in clips:
        try:
            src_w, src_h = probe_media_dimensions(clip.path, ffmpeg)
            if not full_hd(src_w, src_h):
                continue
            plan = compute_framing_plan(src_w, src_h, w, h)
            valid_plans.append((clip, plan.ffmpeg_vf))
        except (ValueError, RuntimeError, subprocess.TimeoutExpired):
            continue
    if not valid_plans or (total_dur > 12 and len(valid_plans) < 2):
        raise RuntimeError("Too few distinct Full HD clips for this narration")

    seg_len = 3.5
    num_segs = max(1, int((total_dur + seg_len - 0.1) // seg_len))
    seg_files: list[Path] = []
    for idx in range(num_segs):
        src, vf_filter = valid_plans[idx % len(valid_plans)]
        ss_offset = (idx // len(valid_plans)) * 2.5
        seg_out = root / f"seg_{idx:03d}.mp4"
        subprocess.run(
            [
                ffmpeg, "-y", "-loglevel", "error",
                "-nostdin", "-stream_loop", "-1", "-ss", f"{ss_offset:.1f}", "-t", f"{seg_len:.2f}",
                "-i", str(src.path),
                "-an", "-t", f"{seg_len:.2f}",
                "-vf", vf_filter,
                "-c:v", "libx264", "-threads", "4", "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p",
                str(seg_out),
            ],
            check=True,
            timeout=max(180, int(seg_len * 30)),
            **hidden_subprocess_kwargs(),
        )
        seg_files.append(seg_out)

    concat_list = root / "concat.txt"
    concat_list.write_text("\n".join(f"file '{p.name}'" for p in seg_files), encoding="utf-8")

    badge_png = build_subscribe_overlay_png(w, h, "#38bdf8", root / "subscribe_badge.png")
    cta_start = max(0.0, total_dur - 3.6)
    audio_filter = build_voice_bgm_filter(voice_input_idx=1, bgm_input_idx=2, bgm_volume=0.16)
    sub_style = "FontName=Segoe UI,Bold=1,FontSize=18,PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,BackColour=&H00000000,BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=72"
    subprocess.run(
        [
            ffmpeg, "-y", "-loglevel", "error",
            "-f", "concat", "-safe", "0", "-i", str(concat_list),
            "-i", str(voice_wav),
            "-i", str(bgm_wav),
            "-loop", "1", "-i", str(badge_png),
            "-filter_complex",
            f"[0:v]subtitles={srt_path.name}:force_style='{sub_style}'[vsub];"
            f"[vsub][3:v]overlay=0:0:shortest=1:enable='gte(t,{cta_start:.2f})'[vout];{audio_filter}",
            "-map", "[vout]", "-map", "[aout]",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
            "-t", f"{total_dur:.2f}", "-movflags", "+faststart",
            str(output),
        ],
        cwd=root,
        check=True,
        **hidden_subprocess_kwargs(),
    )
    audit_rendered_video(output, w, h, ffmpeg, min_duration_sec=total_dur - 0.25)
    return output


def render_clip_farm(package: dict[str, Any], output_path: Path, settings: Settings) -> Path:
    """Assemble rapid claim-free NASA/Wikimedia/IA video cuts with continuous commentary & karaoke captions."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    is_long = package.get("format") == "16:9"
    w, h = (1920, 1080) if is_long else (1080, 1920)
    validate_pre_render_package(package, w, h)
    if package.get("creator_cut"):
        from src.creator_clips import render_cut
        return render_cut(package, output_path, settings)
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        query = str(package.get("clip_query") or package.get("topic") or "")
        if score_clip_alignment(query, str(package.get("narration", ""))) < .5:
            query = str(package.get("topic") or "")
            package["clip_query"] = query
        clips = fetch_claim_free_clips(
            query,
            root / "clips",
            max_clips=6,
            min_alignment=0.55,
        )

        if package.get("dialogue"):
            voice_wav, timed_beats, total_dur = _synthesize_skit_dialogue(package["dialogue"], root, ffmpeg, fps=30)
        else:
            voice_wav, timed_beats, total_dur = synthesize_continuous_speech(
                full_text=str(package["narration"]),
                root=root,
                ffmpeg=ffmpeg,
                voice="en-US-AvaMultilingualNeural",
                rate="-4%",
                fps=30,
                words_per_beat=4,
            )

        bgm_wav = prepare_background_music(max(total_dur, 2.0), str(package.get("genre", "comedy")), root, ffmpeg, settings.base_dir)
        if clips:
            try:
                assemble_kinetic_clip_video(
                    clips=clips,
                    voice_wav=voice_wav,
                    bgm_wav=bgm_wav,
                    timed_beats=timed_beats,
                    total_dur=total_dur,
                    output=output,
                    ffmpeg=ffmpeg,
                    root=root,
                    is_long=is_long,
                )
                package["media_sources"] = [c.credit for c in clips]
                return output
            except Exception as exc:
                logging.getLogger("auto_vid_gen").warning("Clip-farm assembly skipped by guardrail (%s); falling back cleanly", exc)

        if is_long:
            from src.longform_renderer import render_longform
            fallback_pkg = {
                **package,
                "chapters": [{
                    "chapter_number": 1,
                    "chapter_title": str(package["title"]),
                    "region_label": "COMMENTARY",
                    "narration": str(package["narration"]),
                    "on_screen_bullets": [str(package.get("topic", ""))[:80]],
                }],
            }
            rendered = render_longform(fallback_pkg, output, settings)
            package.update(fallback_pkg)
            return rendered
        from src.preview import render
        return render(package, output, prepared_audio=(voice_wav, timed_beats, total_dur, bgm_wav))
