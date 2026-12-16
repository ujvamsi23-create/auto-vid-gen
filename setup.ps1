$ErrorActionPreference = "Stop"

$RepoName = "auto-vid-gen"
$GitHubUser = "ujvamsi23-create"
$OllamaModel = if ($env:OLLAMA_MODEL) { $env:OLLAMA_MODEL } else { "qwen3.5:4b" }

Write-Host "[1/6] Creating runtime directories..."
foreach ($dir in @("data", "logs", "output", "tmp")) {
    New-Item -ItemType Directory -Force -Path $dir | Out-Null
}

Write-Host "[2/6] Initializing Python virtual environment..."
python -m venv .venv
& .\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip wheel setuptools

Write-Host "[3/6] Installing Python dependencies..."
pip install -r requirements.txt

Write-Host "[4/6] Checking FFmpeg and Ollama..."
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    Write-Warning "ffmpeg not found in PATH. Install via: winget install Gyan.FFmpeg"
}
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Warning "ollama not found in PATH. Install via: winget install Ollama.Ollama"
} else {
    Write-Host "[5/6] Pulling local Ollama model ($OllamaModel)..."
    ollama pull $OllamaModel
}

if (-not (Test-Path ".env")) {
    Copy-Item ".env.example" ".env"
    Write-Host "Created .env from .env.example"
}

Write-Host "[6/6] Setup complete!"
Write-Host ""
Write-Host "Verify environment:"
Write-Host "  .\.venv\Scripts\python.exe main.py --check"
Write-Host "Initialize and push to GitHub:"
Write-Host "  git init"
Write-Host "  git branch -M main"
Write-Host "  git add ."
Write-Host "  git commit -m `"feat: initial autonomous local AI video pipeline`""
Write-Host "  git remote add origin https://github.com/$GitHubUser/$RepoName.git"
Write-Host "  git push -u origin main"
