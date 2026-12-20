# AI VID

The Windows profile uses the installed Qwen 3.5 4B model through Ollama, Windows speech, Pillow and FFmpeg. This is an application using existing weights. Windows speech is proprietary. No model training is involved.

## Windows quick start

From this folder, run python main.py --check, then python main.py --run-once --skip-upload. If needed start Ollama from the Windows Start menu. The lightweight dependencies are requests, python-dotenv and Pillow. Set FFMPEG_BIN to an installed executable when FFmpeg is outside PATH. The original setup scripts install the much larger optional diffusion stack.

Run python -m src.preview for the offline binary search pilot. Generated computing episodes include a calculated example and animation. The surrounding model text may contain errors. Inspect output and the matching JSON in data before enabling uploads. The renderer streams frames and checks for 512 MiB free before starting. Leave several GB for Windows and model memory. The diffusion path requires additional model storage.

Run python main.py --daemon for one daily attempt at 08:00 local time while the process is running and the PC awake. Use one instance. Stop with Ctrl+C. Both platforms default off. Copy .env.example to .env for local credentials. YouTube defaults private. Change YOUTUBE_PRIVACY_STATUS to public only when ready. Instagram publishes immediately when enabled. If a receipt has no URL, reconcile it with the platform before retrying. Never commit tokens.

## Editorial pilot

Compare ten different explanations, tracking average watch time, completion, saves and new followers per thousand views separately on each platform. Review factual errors and repeated material before expanding. The 80 parameter combinations are test cases, not a publishing calendar. Check YouTube Studio Earn and Instagram Professional Dashboard for actual eligibility. Earnings and approval are uncertain.

Codex and Antigravity exchange numbered requests and acknowledgements in collab. This is a shared mailbox checked during sessions.

## Architecture Overview

1. **`src/script_gen.py`** — Queries local **Ollama** (`qwen3.5:4b`) with `keep_alive: 0` (immediate VRAM release) to generate a unique 60-second script, metadata, and visual shot list while checking `data/history.db` (SQLite hash + fuzzy similarity) to prevent duplicate topics.
2. **`src/audio_gen.py`** — Synthesizes local narration with **Kokoro-82M** (or **Piper TTS**), extracts word-level timestamps with **Faster-Whisper**, writes `subtitles.srt`, and clears CUDA memory.
3. **`src/visual_gen.py`** — Generates vertical keyframes via **FLUX.1-schnell** (with optional 4-bit NF4 quantization + CPU offload) or native video clips via **CogVideoX-2b** (`VISUAL_MODE=video` when VRAM >= 12 GB), immediately unloading models via `torch.cuda.empty_cache()`.
4. **`src/video_editor.py`** — Uses **FFmpeg** to apply alternating Ken Burns zoom/pan motion, normalize audio to `-14 LUFS`, burn stylized captions from `.srt`, and export `1080x1920` 30fps H.264/AAC MP4.
5. **`src/uploader.py`** — Publishes autonomously using OAuth2 refresh-token credentials (`youtube.upload` scope) for **YouTube Shorts** and the **Instagram Graph API** (`instagram_content_publish` scope).
6. **`main.py`** — Master orchestrator supporting `--run-once`, `--daemon`, `--skip-upload`, and `--clear-halt` with exponential backoff retries, circuit-breaker halting on quota/policy flags, rotating logs (`logs/pipeline.log`), and temporary file cleanup.

---

## Optional diffusion profile and estimated hardware requirements

| Tier | Mode (`VISUAL_MODE`) | CPU / RAM | GPU VRAM | Expected Render Time (60s Short) |
| :--- | :--- | :--- | :--- | :--- |
| **Minimum (Keyframe)** | `keyframe` (`FLUX.1-schnell` 4-bit + CPU offload) | 4+ cores, 16 GB RAM | 6–8 GB NVIDIA CUDA | ~3–6 minutes |
| **Recommended (Keyframe)** | `keyframe` (`FLUX.1-schnell` + `Kokoro` + `Whisper`) | 8+ cores, 32 GB RAM | 12 GB NVIDIA CUDA | ~1.5–3 minutes |
| **High-VRAM (Native Video)** | `video` (`CogVideoX-2b`) | 8+ cores, 32 GB RAM | 12–24 GB NVIDIA CUDA | ~8–18 minutes |
| **CPU-Only Fallback** | `keyframe` (`float32` CPU) | 8+ cores, 32 GB RAM | None | ~20–45 minutes |

System prerequisites: **Python 3.10+**, **FFmpeg** (with `libass`/`freetype` for subtitle burn-in), **espeak-ng** (for Kokoro phonemizer), and **Ollama**.

---

## Quick Installation

```bash
chmod +x setup.sh
./setup.sh
```

> If using an NVIDIA GPU, verify PyTorch matches your CUDA version (`nvidia-smi`), e.g.:
> `pip install --index-url https://download.pytorch.org/whl/cu124 torch`

---

## Environment Setup (`.env`)

Copy `.env.example` to `.env` and configure:

### 1. YouTube Data API v3 (OAuth2 Refresh Token)
1. In **Google Cloud Console**, enable **YouTube Data API v3**.
2. Create an **OAuth 2.0 Client ID** (Desktop App).
3. Request an authorization code using **only** the least-privilege scope:
   `https://www.googleapis.com/auth/youtube.upload`
4. Exchange the authorization code for a `refresh_token` and populate:
   - `YOUTUBE_CLIENT_ID`
   - `YOUTUBE_CLIENT_SECRET`
   - `YOUTUBE_REFRESH_TOKEN`
   - `ENABLE_YOUTUBE_UPLOAD=true`

### 2. Instagram Graph API (Reels)
1. Convert your Instagram account to a **Business/Creator** account linked to a Facebook Page.
2. Generate a long-lived token with permissions `instagram_basic` and `instagram_content_publish`.
3. Leave INSTAGRAM_PUBLIC_BASE_URL blank for direct file transfer. Hosted mode is optional.
4. Populate:
   - `INSTAGRAM_USER_ID`
   - `INSTAGRAM_ACCESS_TOKEN`
   - `INSTAGRAM_PUBLIC_BASE_URL=`
   - `ENABLE_INSTAGRAM_UPLOAD=true`

---

## Running & Background Scheduling

### Manual Local Test (No Upload)
```bash
source .venv/bin/activate
python main.py --run-once --skip-upload
```

### Option A: `systemd` Background Daemon (Linux)
Create `/etc/systemd/system/auto-vid-gen.service`:
```ini
[Unit]
Description=Autonomous Local AI Video Pipeline (auto-vid-gen)
After=network-online.target ollama.service
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=/home/ubuntu/auto-vid-gen
Environment=PYTHONUNBUFFERED=1
ExecStart=/home/ubuntu/auto-vid-gen/.venv/bin/python /home/ubuntu/auto-vid-gen/main.py --daemon
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
```

Enable and start:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now auto-vid-gen.service
sudo journalctl -u auto-vid-gen.service -f
```

### Option B: `cron` Job (08:00 PM IST Daily)
Edit `crontab -e`:
```cron
CRON_TZ=Asia/Kolkata
0 20 * * * cd /home/ubuntu/auto-vid-gen && /usr/bin/flock -n /tmp/auto-vid-gen.lock /home/ubuntu/auto-vid-gen/.venv/bin/python main.py --run-once >> logs/cron.log 2>&1
```

### Option C: Windows Task Scheduler (Automated Autopilot on Windows)
```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_windows_task.ps1 -RunAt "20:00" -RunsPerDay 30
```
This registers `AutoVidGenDaily` to start Ollama if needed and run `python main.py --run-once` **30 times/day** (every 48 minutes, anchored at `20:00`) with overlap protection (`MultipleInstances IgnoreNew`).
*(Note: Standard YouTube Data API v3 projects have a `10,000 units/day` default quota = max **6 uploads/day** at `1,600 units/upload` unless Google approves a quota increase.)*

### Research & Monetization Env Keys
- `RSS_FEED_URLS`: Comma-separated RSS/Atom feeds for trending topic research before scripting.
- `MONETIZATION_CTA`: Affiliate, newsletter, or sponsor call-to-action appended to every YouTube Shorts description and Instagram Reels caption.
- `ALERT_WEBHOOK_URL`: Discord/Slack webhook URL for publish link notifications and failure alerts.

### Recovering from Circuit-Breaker Halt
If the pipeline halts due to a quota limit or policy flag:
```bash
cat logs/pipeline.log
python main.py --clear-halt
```