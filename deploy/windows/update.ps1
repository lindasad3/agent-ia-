# Met à jour l'agent depuis GitHub puis le redémarre.
#   powershell -ExecutionPolicy Bypass -File C:\AgentIAForex\deploy\windows\update.ps1
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
Set-Location $Root
[Environment]::SetEnvironmentVariable("PYTHONUTF8", "1", "Machine"); $env:PYTHONUTF8 = "1"  # Python en UTF-8 partout (fichiers JSON, journaux)
& "$PSScriptRoot\stop.ps1"
$Before = git log -1 --format="%h %cs"
git pull
if ($LASTEXITCODE -ne 0) {
    Write-Host "ATTENTION : git pull a échoué, l'agent reste sur l'ancienne version ($Before)." -ForegroundColor Red
    Write-Host "Envoie ce message à Claude (copie de l'écran ci-dessus) avant de continuer." -ForegroundColor Red
}
$After = git log -1 --format="%h %cs"
Write-Host "== Version : avant $Before -> maintenant $After ==" -ForegroundColor Cyan
.\.venv\Scripts\python.exe -m pip install -r requirements.txt --quiet
if (-not (Get-ScheduledTask -TaskName "AgentIAForexWatchdog" -ErrorAction SilentlyContinue)) { & "$PSScriptRoot\install_watchdog.ps1" }
Remove-Item "$Root\logs\maintenance.flag" -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName "AgentIAForex"
Start-Sleep -Seconds 20
Write-Host "== Dernières lignes du journal ==" -ForegroundColor Cyan
Get-Content "$Root\logs\agent.log" -Encoding UTF8 -Tail 20
