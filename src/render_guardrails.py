"""Pre-render guardrails for visual alignment, aspect framing, algorithmic hooks, and stream audits."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PIL import Image

from src.process_utils import hidden_subprocess_kwargs
from src.public_copy import publication_issue, spoken_issue


STOP_WORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "what", "when", "where",
    "which", "while", "how", "why", "who", "are", "was", "were", "have", "has", "had", "been",
    "video", "clip", "short", "story", "explained", "secret", "truth", "never", "your", "you",
    "just", "only", "real", "more", "most", "make", "could", "would", "than", "then", "also",
})

SHORT_SUBSCRIBE_CTAS = (
    "Subscribe for tomorrow's hidden breakthrough.",
    "Hit like and subscribe so the next story finds you.",
    "Subscribe to Parallax Pulse for one sharp discovery every day.",
)

LONGFORM_SUBSCRIBE_CTA = (
    "If this documentary brought clarity to a complex story, a quick like and subscribe "
    "helps our next deep dive reach curious minds worldwide."
)


@dataclass(frozen=True)
class FramingPlan:
    """Computed scaling mode preventing unwanted zoom-crop distortion."""

    mode: str  # "cover" or "ambient_fit"
    src_width: int
    src_height: int
    crop_loss_ratio: float
    ffmpeg_vf: str


def _keywords(text: str) -> set[str]:
    tokens = {w.lower() for w in re.findall(r"[A-Za-z0-9]+", str(text or "")) if len(w) >= 3}
    return {t for t in tokens if t not in STOP_WORDS}


def score_clip_alignment(query_or_topic: str, candidate_title: str, genre: str = "") -> float:
    """Return 0.0..1.0 semantic/lexical alignment score between script topic and media asset title."""
    q_words = _keywords(query_or_topic) | _keywords(genre)
    t_words = _keywords(candidate_title)
    if not q_words or not t_words:
        return 0.0
    overlap = 0
    for qw in q_words:
        if any(qw == tw or (len(qw) >= 4 and (qw in tw or tw in qw)) for tw in t_words):
            overlap += 1
    return round(min(1.0, overlap / max(1.0, min(3.0, len(q_words) * 0.6))), 3)


def full_hd(w: int, h: int) -> bool:
    """Accept Full HD or above in either orientation before any resizing."""
    return min(w, h) >= 1080 and max(w, h) >= 1920


def compute_framing_plan(
    src_w: int,
    src_h: int,
    dst_w: int,
    dst_h: int,
    *,
    max_crop_loss: float = 0.30,
) -> FramingPlan:
    """Prevent excessive zoom/crop when aspect ratios differ (e.g. 16:9 clip inside 9:16 Short)."""
    if src_w < 320 or src_h < 240:
        raise ValueError(f"Clip resolution too low ({src_w}x{src_h}); minimum 320x240 required")
    scale_cover = max(dst_w / float(src_w), dst_h / float(src_h))
    scale_fit = min(dst_w / float(src_w), dst_h / float(src_h))
    crop_loss = round(max(0.0, 1.0 - (scale_fit / max(scale_cover, 1e-6))), 4)

    if crop_loss <= max_crop_loss:
        vf = (
            f"fps=30,scale={dst_w}:{dst_h}:force_original_aspect_ratio=increase,"
            f"crop={dst_w}:{dst_h},setsar=1"
        )
        return FramingPlan("cover", src_w, src_h, crop_loss, vf)

    # Mismatched orientation (e.g. 16:9 landscape footage inside 9:16 vertical Short):
    # Preserve 100% of the subject uncropped inside a frosted ambient-blur canvas!
    pad_w = max(320, int(dst_w * 0.96) // 2 * 2)
    pad_h = max(240, int(dst_h * 0.92) // 2 * 2)
    vf = (
        f"fps=30,split=2[bg][fg];"
        f"[bg]scale={dst_w}:{dst_h}:force_original_aspect_ratio=increase,"
        f"crop={dst_w}:{dst_h},boxblur=24:4,eq=brightness=-0.20:saturation=1.12[bgblur];"
        f"[fg]scale={pad_w}:{pad_h}:force_original_aspect_ratio=decrease,"
        f"pad=iw+4:ih+4:2:2:color=0x38bdf8@0.55[fgfit];"
        f"[bgblur][fgfit]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )
    return FramingPlan("ambient_fit", src_w, src_h, crop_loss, vf)


def probe_media_dimensions(media_path: Path, ffmpeg_bin: str = "") -> tuple[int, int]:
    """Read exact width and height of an image or video clip using PIL or ffmpeg/ffprobe."""
    ext = media_path.suffix.lower()
    if ext in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
        with Image.open(media_path) as im:
            return im.size

    ffprobe = str(Path(ffmpeg_bin).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")) if ffmpeg_bin else ""
    if ffprobe and Path(ffprobe).is_file():
        res = subprocess.run(
            [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height", "-of", "csv=s=x:p=0", str(media_path),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            **hidden_subprocess_kwargs(),
        )
        m = re.search(r"(\d{3,5})x(\d{3,5})", res.stdout)
        if m:
            return int(m.group(1)), int(m.group(2))

    if ffmpeg_bin:
        res = subprocess.run(
            [ffmpeg_bin, "-i", str(media_path)],
            capture_output=True,
            text=True,
            timeout=10,
            **hidden_subprocess_kwargs(),
        )
        m = re.search(r"Video:.*?,\s*(\d{3,5})x(\d{3,5})", res.stderr)
        if m:
            return int(m.group(1)), int(m.group(2))
    return (0, 0)


def has_subscribe_cta(text: str) -> bool:
    low = str(text or "").lower()
    return any(tok in low for tok in ("subscribe", "follow along", "hit like", "like and subscribe"))


def ensure_tasteful_subscribe_cta(package: dict[str, Any], *, is_long: bool = False) -> dict[str, Any]:
    """Add a concise, non-spammy Like & Subscribe request if the LLM omitted one."""
    if not isinstance(package, dict):
        return package
    narration = " ".join(str(package.get("narration") or "").split())
    if not narration:
        return package

    if not has_subscribe_cta(narration):
        if is_long and isinstance(package.get("chapters"), list) and package["chapters"]:
            last_ch = package["chapters"][-1]
            ch_text = " ".join(str(last_ch.get("narration") or "").split())
            if ch_text and not has_subscribe_cta(ch_text):
                last_ch["narration"] = f"{ch_text.rstrip()} {LONGFORM_SUBSCRIBE_CTA}"
                package["narration"] = " ".join(str(c.get("narration") or "").strip() for c in package["chapters"])
        else:
            idx = sum(ord(ch) for ch in str(package.get("title") or "a")) % len(SHORT_SUBSCRIBE_CTAS)
            cta = SHORT_SUBSCRIBE_CTAS[idx]
            package["narration"] = f"{narration.rstrip()} {cta}"

    desc = str(package.get("description") or "").strip()
    if desc and "subscribe" not in desc.lower():
        package["description"] = f"{desc}\n\nLike & subscribe to Parallax Pulse for daily breakthroughs."
    return package


def editorial_issue(package: dict[str, Any]) -> str:
    """Do not schedule filler pictures or unsupported historical particulars."""
    issue = publication_issue(package)
    if issue:
        return issue
    if package.get("mode") == "original_comedy":
        from src.original_comedy import release_issue
        issue = release_issue(package)
        if issue:
            return issue
    if package.get("visual_review"):
        return str(package["visual_review"])
    if package.get("subject") and not package.get("source_url") and package.get("genre") != "sci-fi":
        if re.search(r"\b(?:1[0-9]{3}|20[0-9]{2})\b", str(package.get("narration", ""))):
            return "Spoken dates need a supporting source"
    return ""


def validate_pre_render_package(package: dict[str, Any], dst_w: int, dst_h: int) -> None:
    """Enforce script completeness and Full HD targets before spawning renders."""
    issue = spoken_issue(package)
    if issue:
        raise ValueError(issue)
    narration = " ".join(str(package.get("narration") or "").split())
    if len(narration.split()) < 10:
        raise ValueError("Pre-render guardrail blocked render: narration too short")
    title = str(package.get("title") or "").strip()
    if not title:
        raise ValueError("Pre-render guardrail blocked render: missing title")
    if not full_hd(dst_w, dst_h):
        raise ValueError(f"Pre-render guardrail blocked invalid target dimensions {dst_w}x{dst_h}")


def audit_rendered_video(
    video_path: Path,
    expected_w: int,
    expected_h: int,
    ffmpeg_bin: str,
    *,
    min_duration_sec: float = 3.0,
) -> dict[str, Any]:
    """Post-render sanity check confirming resolution, active audio loudness, and valid playback."""
    if not video_path.is_file() or video_path.stat().st_size < 4096:
        raise RuntimeError(f"Rendered video missing or empty: {video_path}")

    res = subprocess.run(
        [ffmpeg_bin, "-i", str(video_path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True,
        text=True,
        timeout=45,
        **hidden_subprocess_kwargs(),
    )
    info = res.stderr
    dim_m = re.search(r"Video:.*?,\s*(\d{3,5})x(\d{3,5})", info)
    if not dim_m or int(dim_m.group(1)) != expected_w or int(dim_m.group(2)) != expected_h:
        found = f"{dim_m.group(1)}x{dim_m.group(2)}" if dim_m else "unknown"
        raise RuntimeError(f"Render guardrail rejected dimensions {found} (expected {expected_w}x{expected_h})")

    dur_m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", info)
    dur_sec = 0.0
    if dur_m:
        dur_sec = int(dur_m.group(1)) * 3600 + int(dur_m.group(2)) * 60 + float(dur_m.group(3))
    if dur_sec < min_duration_sec:
        raise RuntimeError(f"Render guardrail rejected duration {dur_sec:.2f}s (< {min_duration_sec}s)")

    vol_m = re.search(r"mean_volume:\s*(-?\d+(?:\.\d+)?)\s*dB", info)
    mean_vol = float(vol_m.group(1)) if vol_m else -99.0
    if mean_vol < -45.0:
        raise RuntimeError(f"Render guardrail rejected near-silent audio ({mean_vol:.1f} dB)")

    return {"width": expected_w, "height": expected_h, "duration_sec": dur_sec, "mean_volume_db": mean_vol}
