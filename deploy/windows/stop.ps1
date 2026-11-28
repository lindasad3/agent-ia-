# Arrête proprement l'agent : la tâche planifiée ET le processus Python (sinon il garde le port 8000).
# Le chien de garde ne relance pas l'agent pendant une maintenance volontaire (60 min max)
$RootDir = (Resolve-Path "$PSScriptRoot\..\..").Path
New-Item -ItemType Directory -Force -Path "$RootDir\logs" | Out-Null
Set-Content -Path "$RootDir\logs\maintenance.flag" -Value (Get-Date -Format o)
Stop-ScheduledTask -TaskName "AgentIAForex" -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
    Where-Object { $_.CommandLine -like "*run_forever.ps1*" -and $_.ProcessId -ne $PID } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Get-CimInstance Win32_Process -Filter "Name='python.exe'" |
    Where-Object { $_.CommandLine -like "*run_agent.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 2
Write-Host "Agent arrêté (le chien de garde le laisse arrêté 60 min ; relance : Start-ScheduledTask -TaskName AgentIAForex)." -ForegroundColor Yellow
