# Installe le chien de garde (compte SYSTEM, au démarrage puis toutes les 2 minutes).
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument "-NoProfile -ExecutionPolicy Bypass -File `"$Root\deploy\windows\watchdog.ps1`"" -WorkingDirectory $Root
$t1 = New-ScheduledTaskTrigger -AtStartup
$t2 = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Minutes 2)
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 1) -StartWhenAvailable -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "AgentIAForexWatchdog" -Action $action -Trigger @($t1, $t2) -Settings $settings -Principal $principal -Force | Out-Null
Write-Host "Chien de garde installé (AgentIAForexWatchdog : démarrage + toutes les 2 minutes)." -ForegroundColor Green
