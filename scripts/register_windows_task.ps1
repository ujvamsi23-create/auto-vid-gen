param(
    [string]$TaskName = "AutoVidGenDaily",
    [string]$RunAt = "20:00",
    [int]$RunsPerDay = 30,
    [ValidateSet("short", "longform", "cleanup", "catchup")]
    [string]$Format = "short",
    [switch]$SkipLogonTrigger
)

$ErrorActionPreference = "Stop"

$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = Join-Path $RepoDir ".venv\Scripts\python.exe"
if (-not (Test-Path $PythonExe)) {
    $PythonExe = (Get-Command python).Source
}

$RunnerScript = Join-Path $RepoDir "scripts\run_${Format}.ps1"
$CliArgs = if ($Format -eq "catchup") { "--catchup" } else { "--run-once --format $Format" }
if ($Format -eq "cleanup") {
$RunnerContent = @"
`$ErrorActionPreference = 'Continue'
Set-Location '$RepoDir'
New-Item -ItemType Directory -Force -Path 'logs' | Out-Null
& '$PythonExe' scripts\cleanup_storage.py *>> 'logs\scheduler.log'
exit `$LASTEXITCODE
"@
} else {
$RunnerContent = @"
`$ErrorActionPreference = 'Continue'
Set-Location '$RepoDir'
New-Item -ItemType Directory -Force -Path 'logs' | Out-Null
`$ts = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
Add-Content -Path 'logs\scheduler.log' -Value "`n=== Scheduled trigger `$ts ==="

# Keep system awake (display may stay off) only while rendering/uploading
Add-Type -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);' -Name 'Win32Power' -Namespace 'AutoVidGen' -ErrorAction SilentlyContinue
[void][AutoVidGen.Win32Power]::SetThreadExecutionState([Convert]::ToUInt32('80000001', 16))

try {
    `$ollamaUp = `$false
    try {
        Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 15 | Out-Null
        `$ollamaUp = `$true
    } catch {
        `$ollamaUp = `$false
    }

    if (-not `$ollamaUp) {
        # Only reset a wedged listener bound specifically to port 11434; never disturb isolated lab Ollama ports
        `$portListener = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if (`$portListener -and `$portListener.OwningProcess) {
            Stop-Process -Id `$portListener.OwningProcess -Force -ErrorAction SilentlyContinue
            Start-Sleep -Seconds 1
        }
        `$ollama = Join-Path `$env:LOCALAPPDATA 'Programs\Ollama\ollama.exe'
        if (Test-Path `$ollama) {
            Start-Process `$ollama -ArgumentList 'serve' -WindowStyle Hidden
            for (`$i = 0; `$i -lt 10; `$i++) {
                Start-Sleep -Seconds 2
                try {
                    Invoke-RestMethod -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 5 | Out-Null
                    break
                } catch {}
            }
        }
    }

    & '$PythonExe' main.py $CliArgs *>> 'logs\scheduler.log'
    Add-Content -Path 'logs\scheduler.log' -Value "=== Finished exit_code=`$LASTEXITCODE at `$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss') ==="
} finally {
    [void][AutoVidGen.Win32Power]::SetThreadExecutionState([Convert]::ToUInt32('80000000', 16))
}
exit `$LASTEXITCODE
"@
}
Set-Content -Path $RunnerScript -Value $RunnerContent -Encoding UTF8

$Action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$RunnerScript`""
$Triggers = @()
if ($RunsPerDay -gt 1) {
    $IntervalMinutes = [Math]::Max(1, [int][Math]::Floor(1440 / $RunsPerDay))
    $Triggers += New-ScheduledTaskTrigger -Once -At $RunAt -RepetitionInterval (New-TimeSpan -Minutes $IntervalMinutes)
    $ScheduleDesc = "$RunsPerDay times/day (every $IntervalMinutes minutes, anchored at $RunAt)"
} elseif ($RunsPerDay -eq 1) {
    $Triggers += New-ScheduledTaskTrigger -Daily -At $RunAt
    $ScheduleDesc = "daily at $RunAt"
} else {
    $ScheduleDesc = "at user logon"
}

if (-not $SkipLogonTrigger) {
    $LogonTrigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $LogonTrigger.Delay = if ($Format -eq "catchup") { "PT20S" } else { "PT1M" }
    $Triggers += $LogonTrigger
}

$ExecLimit = switch ($Format) {
    "catchup" { New-TimeSpan -Hours 3 }
    "cleanup" { New-TimeSpan -Minutes 5 }
    default   { New-TimeSpan -Hours 2 }
}

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -WakeToRun `
    -RunOnlyIfIdle:$false `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit $ExecLimit

Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Triggers -Settings $Settings -Force | Out-Null
Write-Host "Registered Windows Scheduled Task '$TaskName' ($ScheduleDesc)."
Write-Host "Test immediately with: Start-ScheduledTask -TaskName $TaskName"
