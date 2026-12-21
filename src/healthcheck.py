"""Preflight environment diagnostics for auto-vid-gen."""

from __future__ import annotations

import shutil
import os
from pathlib import Path
from importlib.util import find_spec
from dataclasses import dataclass
from typing import Any

import requests

from src.config import Settings


@dataclass
class CheckResult:
    """Single preflight check status."""

    name: str
    ok: bool
    detail: str
    critical: bool = True


def run_preflight(settings: Settings) -> list[CheckResult]:
    """Check binaries, local Ollama server, compute hardware, and upload credentials."""
    results: list[CheckResult] = []

    windows = settings.renderer == "windows"
    if windows:
        exe = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
        results.append(CheckResult("ffmpeg", Path(exe).is_file(), exe))
        results.append(CheckResult("speech", bool(shutil.which("powershell.exe")), "Windows System.Speech required"))
    modules = ["PIL"] if windows else ["torch", "diffusers", "soundfile", "faster_whisper"]
    if not windows and settings.tts_engine == "kokoro":
        modules.append("kokoro")
    if settings.enable_youtube_upload:
        modules.append("googleapiclient")
    for module in modules:
        results.append(CheckResult(module, find_spec(module) is not None, "Python dependency"))
    for binary in (() if windows else ("ffmpeg", "ffprobe")):
        path = shutil.which(binary)
        results.append(
            CheckResult(
                name=binary,
                ok=path is not None,
                detail=path or f"'{binary}' not found in PATH",
                critical=True,
            )
        )

    # Check disk space (Windows uses existing models and streams frames to FFmpeg)
    usage = shutil.disk_usage(settings.base_dir)
    free_gb = usage.free / (1024**3)
    results.append(
        CheckResult(
            name="disk_space",
            ok=free_gb >= (0.5 if windows else 5.0),
            detail=f"{free_gb:.1f} GB free in {settings.base_dir}",
            critical=True,
        )
    )

    # Check local Ollama API reachability
    ollama_url = settings.ollama_base_url.replace("://localhost:", "://127.0.0.1:")
    try:
        resp = requests.get(f"{ollama_url}/api/tags", timeout=15)
        resp.raise_for_status()
        models = [m.get("name", "") for m in resp.json().get("models", [])]
        has_model = any(m in (settings.ollama_model, settings.ollama_model + ":latest") for m in models)
        results.append(
            CheckResult(
                name="ollama",
                ok=has_model,
                detail=f"Reachable; model '{settings.ollama_model}' {'found' if has_model else 'missing (run: ollama pull ' + settings.ollama_model + ')'}",
                critical=True,
            )
        )
    except Exception as exc:
        results.append(
            CheckResult(
                name="ollama",
                ok=False,
                detail=f"Unreachable at {settings.ollama_base_url} ({exc})",
                critical=True,
            )
        )

    if not windows:
        # Check CUDA GPU availability (non-critical: CPU fallback exists, though slower)
        try:
            import torch

            if torch.cuda.is_available():
                gpu_name = torch.cuda.get_device_name(0)
                vram_gb = torch.cuda.get_device_properties(0).total_memory / (1024**3)
                results.append(
                    CheckResult(name="gpu_cuda", ok=True, detail=f"{gpu_name} ({vram_gb:.1f} GB VRAM)", critical=False)
                )
            else:
                results.append(
                    CheckResult(
                        name="gpu_cuda",
                        ok=False,
                        detail="No CUDA GPU detected; CPU fallback works but visual diffusion is slow (consider cloud GPU burst).",
                        critical=False,
                    )
                )
        except ImportError:
            results.append(
                CheckResult(name="gpu_cuda", ok=False, detail="PyTorch not installed in active environment.", critical=False)
            )

    # Check upload configuration
    yt_ready = bool(settings.youtube_client_id and settings.youtube_client_secret and settings.youtube_refresh_token)
    results.append(
        CheckResult(
            name="youtube_oauth",
            ok=(not settings.enable_youtube_upload) or yt_ready,
            detail="Configured" if yt_ready else ("Missing OAuth credentials" if settings.enable_youtube_upload else "Upload disabled"),
            critical=settings.enable_youtube_upload,
        )
    )

    ig_ready = bool(settings.instagram_user_id and settings.instagram_access_token)
    results.append(
        CheckResult(
            name="instagram_graph",
            ok=(not settings.enable_instagram_upload) or ig_ready,
            detail="Configured" if ig_ready else ("Missing IG Graph config" if settings.enable_instagram_upload else "Upload disabled"),
            critical=settings.enable_instagram_upload,
        )
    )

    return results


def summarize_preflight(results: list[CheckResult]) -> dict[str, Any]:
    """Return structured JSON-serializable summary of preflight checks."""
    critical_failures = [r.name for r in results if r.critical and not r.ok]
    return {
        "ready_for_pipeline": len(critical_failures) == 0,
        "critical_failures": critical_failures,
        "checks": [
            {"name": r.name, "ok": r.ok, "critical": r.critical, "detail": r.detail}
            for r in results
        ],
    }
