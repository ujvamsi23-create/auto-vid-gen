param([switch]$Repair)
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$python = Join-Path (Split-Path (Get-Command python.exe).Source) 'pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { throw 'Missing pythonw.exe' }
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $python -Argument '-m scripts.continuous' -WorkingDirectory $repo
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$triggerClass = Get-CimClass -ClassName MSFT_TaskSessionStateChangeTrigger -Namespace 'Root/Microsoft/Windows/TaskScheduler'
$unlock = New-CimInstance -CimClass $triggerClass -ClientOnly
$unlock.StateChange = 8
$unlock.UserId = $user
$unlock.Enabled = $true
# An indefinite calendar trigger also covers a missed unlock, resume while
# already signed in, or a worker that exhausted Task Scheduler's crash retries.
$recovery = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(5) -RepetitionInterval (New-TimeSpan -Minutes 5)
$triggers = @($logon,$unlock,$recovery)
$options = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2) -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$name = 'AutoVidGenContinuous'
$old = Get-ScheduledTask | Where-Object { $_.TaskName -in 'AutoVidGenDaily','AutoVidGenLongform','AutoVidGenCatchup' -and $_.State -ne 'Disabled' }
if ($old | Where-Object State -eq 'Running') { throw 'An existing job is active' }
if ($Repair) {
    $task = Get-ScheduledTask -TaskName $name
    if ($old -or $task.State -eq 'Disabled' -or $task.Actions.WorkingDirectory -ne $repo -or
        $task.Actions.Arguments -ne '-m scripts.continuous' -or $task.Settings.MultipleInstances -ne 'IgnoreNew') {
        throw 'Expected a single enabled continuous production task for this checkout.'
    }
    # Updating triggers in place leaves the current job and its lock alone.
    Set-ScheduledTask -TaskName $name -Trigger $triggers | Out-Null
    return
}
Register-ScheduledTask -TaskName $name -Action $action -Trigger $triggers -Settings $options -Principal $principal -Force | Out-Null
try {
    foreach ($task in $old) { Disable-ScheduledTask -InputObject $task | Out-Null }
    Start-ScheduledTask -TaskName $name
    Start-Sleep -Seconds 6
    if ((Get-ScheduledTask -TaskName $name).State -ne 'Running') { throw 'Continuous worker did not start' }
} catch {
    Disable-ScheduledTask -TaskName $name | Out-Null
    foreach ($task in $old) { Enable-ScheduledTask -InputObject $task | Out-Null }
    throw
}
