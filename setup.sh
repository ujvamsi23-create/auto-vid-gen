#!/usr/bin/env bash
set -euo pipefail

REPO_NAME="auto-vid-gen"
GITHUB_USER="ujvamsi23-create"
OLLAMA_MODEL="${OLLAMA_MODEL:-qwen3.5:4b}"

echo "[1/6] Creating runtime directories..."
mkdir -p data logs output tmp

echo "[2/6] Initializing Python virtual environment..."
python3 -m venv .venv
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install --upgrade pip wheel setuptools

echo "[3/6] Installing Python dependencies..."
pip install -r requirements.txt

echo "[4/6] Checking system tools (ffmpeg & ollama)..."
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "ERROR: ffmpeg is not installed. Install with: sudo apt update && sudo apt install -y ffmpeg espeak-ng"
  exit 1
fi

if ! command -v ollama >/dev/null 2>&1; then
  echo "WARNING: ollama CLI not found. Install from https://ollama.com/download"
else
  echo "[5/6] Pulling local Ollama model (${OLLAMA_MODEL})..."
  ollama pull "${OLLAMA_MODEL}"
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example — fill in your YouTube/Instagram OAuth credentials before enabling uploads."
fi

echo "[6/6] Setup complete!"
cat <<EOF

Next step — initialize Git and push to GitHub:
  git init
  git branch -M main
  git add .
  git commit -m "feat: initial autonomous local AI video pipeline"
  git remote add origin https://github.com/${GITHUB_USER}/${REPO_NAME}.git
  git push -u origin main

Test one local dry run (no upload):
  source .venv/bin/activate
  python main.py --run-once --skip-upload
EOF
