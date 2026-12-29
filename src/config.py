"""Centralized configuration loader for the auto-vid-gen pipeline."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")
if os.getenv("AUTOVID_CHILD_RELOAD_YOUTUBE") == "1":
    from dotenv import dotenv_values
    refreshed = dotenv_values(BASE_DIR / ".env").get("YOUTUBE_REFRESH_TOKEN")
    if refreshed:
        os.environ["YOUTUBE_REFRESH_TOKEN"] = refreshed


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings loaded from environment variables."""

    # Paths
    base_dir: Path = BASE_DIR
    data_dir: Path = BASE_DIR / "data"
    logs_dir: Path = BASE_DIR / "logs"
    output_dir: Path = BASE_DIR / "output"
    tmp_dir: Path = BASE_DIR / "tmp"
    db_path: Path = BASE_DIR / "data" / "history.db"

    # Scheduling & Channel
    channel_name: str = os.getenv("CHANNEL_NAME", "Parallax Pulse")
    niche: str = os.getenv("CHANNEL_NICHE", "multi-genre")
    channel_genres: str = os.getenv(
        "CHANNEL_GENRES",
        "sci-fi,mystery,history,cosmos,future-tech,psychology",
    )
    language: str = os.getenv("CHANNEL_LANGUAGE", "Global English")
    schedule_time: str = os.getenv("SCHEDULE_TIME", "20:00")
    runs_per_day: int = int(os.getenv("RUNS_PER_DAY", "30"))
    longform_runs_per_day: int = int(os.getenv("LONGFORM_RUNS_PER_DAY", "4"))
    short_runs_per_day: int = int(os.getenv("SHORT_RUNS_PER_DAY", "2"))
    catchup_max_runs_per_wake: int = int(os.getenv("CATCHUP_MAX_RUNS_PER_WAKE", "3"))
    target_duration_sec: int = int(os.getenv("TARGET_DURATION_SEC", "60"))
    scene_count: int = int(os.getenv("SCENE_COUNT", "10"))
    cleanup_tmp_on_success: bool = _parse_bool(os.getenv("CLEANUP_TMP_ON_SUCCESS"), True)
    cleanup_video_after_upload: bool = _parse_bool(os.getenv("CLEANUP_VIDEO_AFTER_UPLOAD"), True)
    max_queued_videos: int = int(os.getenv("MAX_QUEUED_VIDEOS", "6"))
    clip_farm_enabled: bool = _parse_bool(os.getenv("ENABLE_CLIP_FARM"), True)
    local_image_ai_enabled: bool = _parse_bool(os.getenv("ENABLE_LOCAL_IMAGE_AI"), True)
    rss_feed_urls: str = os.getenv("RSS_FEED_URLS", "")
    news_feed_urls: str = os.getenv(
        "NEWS_FEED_URLS",
        "https://feeds.bbci.co.uk/news/world/rss.xml,https://www.aljazeera.com/xml/rss/all.xml,https://news.un.org/feed/subscribe/en/news/all/rss.xml,https://feeds.npr.org/1004/rss.xml",
    )
    longform_chapters: int = int(os.getenv("LONGFORM_CHAPTERS", "6"))
    longform_voice: str = os.getenv("LONGFORM_VOICE", "en-GB-RyanNeural").strip()
    monetization_cta: str = os.getenv("MONETIZATION_CTA", "")
    alert_webhook_url: str = os.getenv("ALERT_WEBHOOK_URL", "")

    # Ollama (Local LLM)
    ollama_base_url: str = os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    ollama_model: str = os.getenv("OLLAMA_MODEL", "parallax-7b")
    ollama_timeout_sec: int = int(os.getenv("OLLAMA_TIMEOUT_SEC", "480"))

    # Audio & Subtitles
    tts_engine: str = os.getenv("TTS_ENGINE", "edge").strip().lower()
    edge_voice: str = os.getenv("EDGE_VOICE", "auto").strip()
    kokoro_lang_code: str = os.getenv("KOKORO_LANG_CODE", "a")
    kokoro_voice: str = os.getenv("KOKORO_VOICE", "af_heart")
    piper_bin: str = os.getenv("PIPER_BIN", "piper")
    piper_model_path: str = os.getenv("PIPER_MODEL_PATH", "")
    whisper_model_size: str = os.getenv("WHISPER_MODEL_SIZE", "base")
    whisper_compute_type: str = os.getenv("WHISPER_COMPUTE_TYPE", "auto")

    renderer: str = os.getenv("RENDERER", "windows" if os.name == "nt" else "diffusion")

    # Visual Generation
    visual_mode: str = os.getenv("VISUAL_MODE", "keyframe").strip().lower()
    image_model_id: str = os.getenv("IMAGE_MODEL_ID", "black-forest-labs/FLUX.1-schnell")
    video_model_id: str = os.getenv("VIDEO_MODEL_ID", "THUDM/CogVideoX-2b")
    enable_4bit_quant: bool = _parse_bool(os.getenv("ENABLE_4BIT_QUANT"), True)
    enable_cpu_offload: bool = _parse_bool(os.getenv("ENABLE_CPU_OFFLOAD"), True)
    image_width: int = max(1080, int(os.getenv("IMAGE_WIDTH", "1080")))
    image_height: int = max(1920, int(os.getenv("IMAGE_HEIGHT", "1920")))
    image_steps: int = int(os.getenv("IMAGE_STEPS", "4"))
    video_fps: int = int(os.getenv("VIDEO_FPS", "30"))
    output_width: int = int(os.getenv("OUTPUT_WIDTH", "1080"))
    output_height: int = int(os.getenv("OUTPUT_HEIGHT", "1920"))
    hf_token: str | None = os.getenv("HF_TOKEN") or None

    # Publishing
    enable_youtube_upload: bool = _parse_bool(os.getenv("ENABLE_YOUTUBE_UPLOAD"), False)
    youtube_client_id: str = os.getenv("YOUTUBE_CLIENT_ID", "")
    youtube_client_secret: str = os.getenv("YOUTUBE_CLIENT_SECRET", "")
    youtube_refresh_token: str = os.getenv("YOUTUBE_REFRESH_TOKEN", "")
    youtube_privacy_status: str = os.getenv("YOUTUBE_PRIVACY_STATUS", "public")

    enable_instagram_upload: bool = _parse_bool(os.getenv("ENABLE_INSTAGRAM_UPLOAD"), False)
    instagram_user_id: str = os.getenv("INSTAGRAM_USER_ID", "")
    instagram_access_token: str = os.getenv("INSTAGRAM_ACCESS_TOKEN", "")
    instagram_public_base_url: str = os.getenv("INSTAGRAM_PUBLIC_BASE_URL", "").rstrip("/")

    def ensure_directories(self) -> None:
        """Create required runtime directories if they do not exist."""
        for directory in (self.data_dir, self.logs_dir, self.output_dir, self.tmp_dir):
            directory.mkdir(parents=True, exist_ok=True)


def get_settings() -> Settings:
    """Load settings and guarantee runtime directories exist."""
    settings = Settings()
    settings.ensure_directories()
    return settings
