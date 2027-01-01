@echo off
setlocal
cd /d "%~dp0"
python -m scripts.connect_youtube_reader
if errorlevel 1 (
    echo No new read-only connection was saved. Existing uploads stay enabled.
) else (
    echo The worker will use the read-only connection automatically on the next clip scan.
)
pause
