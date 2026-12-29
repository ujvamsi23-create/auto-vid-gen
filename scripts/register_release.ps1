# Repair the interactive worker without stopping active renders or replacing its principal.
$ErrorActionPreference = 'Stop'
$repo = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$worker = Get-ScheduledTask -TaskName 'AutoVidGenContinuous'
if ($worker.Actions.WorkingDirectory -ne $repo -or $worker.Actions.Arguments -ne '-m scripts.continuous') {
    throw 'Unexpected generation task. Registration skipped.'
}
$python = $worker.Actions.Execute
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$action = New-ScheduledTaskAction -Execute $python -Argument '-m scripts.dispatch' -WorkingDirectory $repo
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$ns = 'Root/Microsoft/Windows/TaskScheduler'
$unlock = New-CimInstance -CimClass (Get-CimClass -Namespace $ns -ClassName MSFT_TaskSessionStateChangeTrigger) -ClientOnly
$unlock.StateChange = 8
$unlock.UserId = $user
$unlock.Enabled = $true
$recheck = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(2) -RepetitionInterval (New-TimeSpan -Minutes 2)
$triggers = @($logon, $unlock, $recheck)
$wake = New-CimInstance -CimClass (Get-CimClass -Namespace $ns -ClassName MSFT_TaskEventTrigger) -ClientOnly
$wake.Enabled = $true
$wake.Subscription = '<QueryList><Query Id="0" Path="System"><Select Path="System">*[System[Provider[@Name="Microsoft-Windows-Power-Troubleshooter"] and EventID=1]]</Select></Query></QueryList>'
$options = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 2) -Hidden
$release = 'AutoVidGenRelease'
try {
    Register-ScheduledTask -TaskName $release -Action $action -Trigger ($triggers + $wake) -Principal $principal -Settings $options -Force | Out-Null
    $triggers += $wake
} catch {
    Write-Warning "Windows did not register an event trigger. Using unlock, sign-in and periodic recovery. $($_.Exception.Message)"
    Register-ScheduledTask -TaskName $release -Action $action -Trigger $triggers -Principal $principal -Settings $options -Force | Out-Null
}
Set-ScheduledTask -TaskName $worker.TaskName -Trigger $triggers | Out-Null
if ($worker.State -ne 'Running') { Start-ScheduledTask -TaskName $worker.TaskName }
Start-ScheduledTask -TaskName $release
