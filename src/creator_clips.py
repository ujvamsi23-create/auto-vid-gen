"""Rights-reviewed local footage. Each edit pairs specific cuts with original commentary."""
from __future__ import annotations

import hashlib
import json
import logging
import math
import re
from pathlib import Path

from src.public_copy import has_production_text
from src.render_guardrails import full_hd
from src.safety_filter import validate_package_safety


def _local(root, name):
    path = (root / name).resolve(strict=True)
    if not path.is_file() or path.parent != root.resolve():
        raise ValueError("Expected a local file in the creator library")
    return path


def _digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _validate_spec(spec, root, *, automatic=False):
    if automatic:
        from src.auto_comedy import validate_license
        validate_license(spec, root)
    elif spec.get("approved") is not True or spec.get("rights") not in {
        "public-domain", "CC0", "owned", "written-permission"
    }:
        raise ValueError("Missing clearance for this cut")
    if spec.get("commercial_edits_without_links") is not True:
        raise ValueError("Requires authorization for commercial edits without links")
    if spec["rights"] in {"written-permission", "owned"}:
        if not _local(root, spec["evidence"]).stat().st_size:
            raise ValueError("Missing permission record")
    elif not re.match(r"^https://[^/\s]+/\S+", spec["evidence"]):
        raise ValueError("Missing source rights record")
    for key in ("creator", "source_title", "topic", "title", "description", "narration", "label"):
        if not isinstance(spec.get(key), str) or not spec[key].strip() or has_production_text(spec[key]):
            raise ValueError(f"Invalid {key}")
    if spec["format"] not in {"16:9", "9:16"}:
        raise ValueError("Unknown framing")
    if len(spec["narration"].split()) < (200 if spec["format"] == "16:9" else 55):
        raise ValueError("A substantive original commentary is required")
    if not re.fullmatch("[a-f0-9]{64}", spec["sha256"]):
        raise ValueError("Missing source digest")
    if not isinstance(spec.get("views", 0), int) or spec.get("views", 0) < 0:
        raise ValueError("Invalid popularity count")
    cuts = spec["cuts"]
    if not isinstance(cuts, list) or not 3 <= len(cuts) <= 90:
        raise ValueError("Provide a sequence of distinct cuts")
    intervals = []
    for a, b in cuts:
        if not (math.isfinite(a) and math.isfinite(b) and 0 <= a < b and 1 <= b-a <= 10):
            raise ValueError("Cuts must be 1 to 10 seconds")
        if intervals and a < intervals[-1][1]:
            raise ValueError("Overlapping or repeated cuts")
        intervals.append((a, b))
    if spec.get("crop_width") and (not isinstance(spec["crop_width"], int) or spec["crop_width"] < 1080):
        raise ValueError("Invalid center crop")
    validate_package_safety(spec)


def source_file(root, spec):
    path = _local(root, spec["file"])
    if path.suffix.lower() not in {".mp4", ".mov", ".webm", ".mkv"} or _digest(path) != spec["sha256"]:
        raise ValueError("The source does not match the reviewed footage")
    return path


def next_cut(settings, db, is_long, logger=None):
    """Prefer reviewed records. Only the dedicated provider may source new comedy footage."""
    root = settings.data_dir / "creator_clips"
    fmt = "16:9" if is_long else "9:16"
    choices = []
    for record in sorted((root / "approved").glob("*.json")):
        try:
            spec = json.loads(record.read_text(encoding="utf-8"))
            if not isinstance(spec, dict) or spec.get("format") != fmt:
                continue
            _validate_spec(spec, root)
            if db.is_duplicate_topic(spec["topic"]):
                continue
            with db._connect() as cx:
                used = cx.execute("SELECT 1 FROM episodes WHERE instr(script_json, ?) > 0 LIMIT 1",
                                  (spec["sha256"],)).fetchone()
            if not used:
                choices.append(spec)
        except (KeyError, OSError, ValueError, TypeError, OverflowError) as exc:
            (logger or logging.getLogger(__name__)).warning("Skipped creator record %s (%s)", record.name, type(exc).__name__)
    for spec in sorted(choices, key=lambda x: x.get("views", 0), reverse=True):
        try:
            source_file(root, spec)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        return {**{k: spec[k] for k in ("title", "topic", "description", "format", "narration")},
                "is_clip_farm": True, "mode": "creator_commentary", "genre": "comedy",
                "hashtags": ["#Comedy", "#FilmAnalysis"] + ([] if is_long else ["#Shorts"]),
                "media_sources": [spec["evidence"]], "creator_cut": spec}
    if not is_long and (root / "automatic.enabled").is_file():
        from src.auto_comedy import next_automatic
        return next_automatic(settings, db, logger)
    return None


def _time(t):
    n = round(t * 100)
    return f"{n//360000}:{(n//6000)%60:02d}:{(n//100)%60:02d}.{n%100:02d}"


def _subtitles(path, spec, beats, seconds, w, h, *, picture=None):
    """Separate the film print, headlines and timed captions in the vertical edition."""
    short = h > w
    def event(start, end, x, y, size, content, face="Segoe UI Bold", color="F6FAFF", outline=0):
        text = " ".join(content.translate(str.maketrans({c: " " for c in "{}\\"})).split())
        size = min(size, round((w-150) / max(1, len(text) * .57)))
        styles = rf"{{\an5\pos({x},{y})\fn{face}\fs{size}\1c&H{color}&\bord{outline}}}"
        return f"Dialogue: 0,{_time(start)},{_time(end)},Base,,0,0,0,,{styles}{text}\n"

    ass = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Base,Segoe UI,72,&H00FFFFFF,&H00FFFFFF,&H00121110,&H00000000,0,0,0,0,100,100,0,0,1,0,0,5,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    if short and spec.get("rights") == "mixkit-free":
        ass += event(0, min(2.8, seconds), 510, 186, 88, spec["title"], outline=5)
    elif short:
        ass += event(0, seconds, 540, 221, 40, spec["label"], color="82D5FF")
        ass += event(0, seconds, 540, 316, 86, spec["title"], face="Georgia Bold")
    else:
        ass += event(0, min(3.5, seconds), 960, 110, 70, spec["title"], outline=4)
    from src.documentary import caption_lines
    rows = caption_lines(beats, spec["narration"], 0, 30)
    for i, (frame, line) in enumerate(rows):
        if picture is not None and picture < seconds and frame >= round(picture*30):
            from src.auto_comedy import punchline_card
            ass += punchline_card(rows[i:], seconds, _time)
            break
        end = rows[i+1][0]/30 if i+1 < len(rows) else seconds
        words = line.split()
        if short and len(line) > 19 and len(words) > 1:
            mid = min(range(1, len(words)), key=lambda j: abs(len(" ".join(words[:j]))-len(line)/2))
            ass += event(frame/30, end, 510, 1444, 79, " ".join(words[:mid]))
            ass += event(frame/30, end, 510, 1531, 79, " ".join(words[mid:]), color="82D5FF")
        else:
            ass += event(frame/30, end, 510 if short else w//2, 1485 if short else 935,
                         80 if short else 72, line, outline=0 if short else 4)
    path.write_text(ass, encoding="utf-8")


def render_cut(package, output, settings, *, speech=None):
    """Keep the reviewed timeline in order. Never loop or mix audio from the source."""
    import subprocess
    import tempfile
    from src.film import encoder
    from src.media_utils import synthesize_continuous_speech
    from src.music_gen import build_voice_bgm_filter, prepare_background_music
    from src.process_utils import hidden_subprocess_kwargs
    from src.render_guardrails import audit_rendered_video, probe_media_dimensions, validate_pre_render_package

    root = settings.data_dir / "creator_clips"
    spec = package["creator_cut"]
    automatic = package.get("mode") == "auto_comedy"
    _validate_spec(spec, root, automatic=automatic)
    if any(package[k] != spec[k] for k in ("narration", "format", "topic", "title")):
        raise ValueError("Creator cut differs from the approved script")
    source = source_file(root, spec)
    short = spec["format"] == "9:16"
    w, h = (1080, 1920) if short else (1920, 1080)
    validate_pre_render_package(package, w, h)
    ff = encoder()
    sw, sh = probe_media_dimensions(source, ff)
    if not full_hd(sw, sh):
        raise ValueError("Creator clips require a Full HD source")
    edits = spec["cuts"]
    start, end = edits[0][0], edits[-1][1]
    used = sum(b-a for a,b in edits)
    if end-start > 900:
        raise ValueError("Provide a shorter source excerpt for this edit")
    output = output.resolve()
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as td:
        tmp = Path(td)
        voice, beats, seconds = (speech or synthesize_continuous_speech)(
            full_text=package["narration"], root=tmp, ffmpeg=ff, voice="en-US-AvaMultilingualNeural",
            rate="+0%", fps=30, words_per_beat=4)
        picture = seconds
        if automatic:
            from src.auto_comedy import picture_duration, timeline
            edits = spec["cuts"] = timeline(spec["duration"], seconds)
            start, end = edits[0][0], edits[-1][1]
            used = sum(b-a for a,b in edits)
            _validate_spec(spec, root, automatic=True)
            picture = picture_duration(beats, spec["narration"], seconds, used)
        speed = picture / used
        if not .70 <= speed <= 1.30:
            raise ValueError("Re-time the reviewed cuts to fit the narration")
        bed = prepare_background_music(seconds, "comedy", tmp, ff, settings.base_dir)
        _subtitles(tmp / "titles.ass", spec, beats, seconds, w, h, picture=picture)
        keep = "+".join(f"gte(t,{a-start:.4f})*lt(t,{b-start:.4f})" for a,b in edits)
        crop = int(spec.get("crop_width", sw))
        if not 1080 <= crop <= sw:
            raise ValueError("Invalid center crop")
        filters = [
            "setpts=PTS-STARTPTS", f"select='{keep}'", f"setpts=N*{speed:.8f}/FRAME_RATE/TB",
            "fps=30", f"crop={crop}:ih", f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2",
            "setsar=1", f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2-60:color=0x151618" if short and crop>=sh else
            f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2:color=0x151618",
            *(["drawbox=x=0:y=1370:w=iw:h=250:color=black@0.62:t=fill"]
              if automatic and sh > sw else []),
            *([f"tpad=stop_mode=clone:stop_duration={seconds-picture+.15:.4f}"] if picture < seconds else []),
            "ass=titles.ass", "tpad=stop_mode=clone:stop_duration=0.12",
        ]
        target = tmp / "cut.mp4"
        cmd = [ff, "-nostdin", "-loglevel", "error", "-y", "-ss", str(start), "-t", str(end-start+.06),
               "-threads", "3", "-i", str(source), "-i", str(voice), "-i", str(bed),
               "-filter_complex", "[0:v]" + ",".join(filters) + "[v];" + build_voice_bgm_filter(1, 2, .16),
               "-map", "[v]", "-map", "[aout]", "-map_metadata", "-1", "-map_chapters", "-1",
               "-c:v", "libx264", "-pix_fmt", "yuv420p", "-threads", "4", "-preset", "veryfast",
               "-crf", "16", "-g", "60", "-c:a", "aac", "-b:a", "224k", "-ac", "2", "-ar", "48000",
               "-movflags", "+faststart", "-t", f"{seconds:.4f}", str(target)]
        subprocess.run(cmd, cwd=tmp, check=True, timeout=max(480 if automatic else 240, 15*seconds),
                       **hidden_subprocess_kwargs())
        audit_rendered_video(target, w, h, ff, min_duration_sec=seconds-.2)
        target.replace(output)
    return output