$ErrorActionPreference = "Stop"

param(
    [string]$TaskName = "AutoVidGenDaily",
    [string]$RunAt = "08:00"
)

$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = (Get-Command python).Source
}

$RunnerScript = Join-Path $RepoDir "scripts\run_daily.ps1"
$RunnerContent = @"
`$ErrorActionPreference = 'Continue'
Set-Location '$RepoDir'
if (-not (Get-Process -Name ollama -ErrorAction SilentlyContinue)) {
    `$ollama = Join-Path `$env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
    if (Test-Path `$ollama) {
        Start-Process `$ollama -ArgumentList 'serve' -WindowStyle Hidden
        Start-Sleep -Seconds 4
    }
}
& '$PythonExe' main.py --run-once
"@
Set-Content -Path $RunnerScript -Value $RunnerContent -Encoding UTF8

$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$RunnerScript`""
$Trigger = New-ScheduledTaskTrigger -Daily -At $RunAt
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null
Write-Host "Registered Windows Scheduled Task '$TaskName' daily at $RunAt."
Write-Host "Test immediately with: Start-ScheduledTask -TaskName $TaskName"
