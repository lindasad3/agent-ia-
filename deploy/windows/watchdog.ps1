# Chien de garde (tâche SYSTEM, toutes les 2 min) : agent et HTTPS toujours joignables, alertes Telegram.
# Indépendant de l'agent : il prévient même si l'agent est complètement planté.
$ErrorActionPreference = "Continue"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path
$StateFile = Join-Path $Root "logs\watchdog.json"
$Flag = Join-Path $Root "logs\maintenance.flag"
New-Item -ItemType Directory -Force -Path (Join-Path $Root "logs") | Out-Null

function Get-EnvValue($name) {
    $line = (Get-Content (Join-Path $Root ".env") -Encoding UTF8 -ErrorAction SilentlyContinue) | Where-Object { $_ -match "^$name=" } | Select-Object -First 1
    if (-not $line) { return "" }
    return ($line -replace "^$name=", "").Trim().Trim("'", '"')
}
function Send-Telegram($text) {
    $tok = Get-EnvValue "FXA_TELEGRAM_TOKEN"
    $ids = Get-EnvValue "FXA_TELEGRAM_CHAT_IDS"
    if (-not $tok -or -not $ids) { return }
    try { $list = $ids | ConvertFrom-Json } catch { return }
    foreach ($id in $list) {
        try { Invoke-RestMethod "https://api.telegram.org/bot$tok/sendMessage" -Method Post -Body @{ chat_id = $id; text = $text } -TimeoutSec 15 | Out-Null } catch { }
    }
}
function Log($msg) { Add-Content -Path (Join-Path $Root "logs\watchdog.log") -Value "$(Get-Date -Format o) $msg" -Encoding UTF8 }

$state = @{ fails = 0; down = $false }
if (Test-Path $StateFile) { try { $s = Get-Content $StateFile -Raw | ConvertFrom-Json; $state.fails = [int]$s.fails; $state.down = [bool]$s.down } catch { } }

# Maintenance volontaire (stop.ps1) : pas de relance pendant 60 minutes
if ((Test-Path $Flag) -and ((Get-Date) - (Get-Item $Flag).LastWriteTime).TotalMinutes -lt 60) { Log "maintenance en cours"; exit 0 }

$ok = $false
try { $h = Invoke-RestMethod "http://127.0.0.1:8000/api/health" -TimeoutSec 20; $ok = [bool]$h.ok } catch { $ok = $false }

if ($ok) {
    if ($state.down) { Send-Telegram "✅ Agent IA Forex de nouveau joignable (dashboard et trading)."; Log "rétabli" }
    $state.fails = 0; $state.down = $false
} else {
    $state.fails += 1
    Log "agent injoignable ($($state.fails))"
    if ($state.fails -eq 2) {
        $task = Get-ScheduledTask -TaskName "AgentIAForex" -ErrorAction SilentlyContinue
        if ($task -and $task.State -ne "Running") {
            Start-ScheduledTask -TaskName "AgentIAForex"
        } else {
            # le superviseur relance Python tout seul : on termine le processus bloqué
            Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -like "*run_agent.py*" } |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        }
        $state.down = $true
        Send-Telegram "⚠️ Agent IA Forex ne répondait plus depuis ~4 min : redémarrage automatique en cours. (Si cela se répète : session Windows fermée ? Autologon activé ?)"
        Log "redémarrage demandé"
    } elseif ($state.fails -gt 2 -and ($state.fails % 15) -eq 0) {
        Send-Telegram "🚨 Agent IA Forex toujours injoignable ($([int]($state.fails * 2)) min). Connectez-vous au VPS : logs\console.log"
    }
}

# Serveur HTTPS (dashboard depuis le téléphone)
$https = Get-ScheduledTask -TaskName "AgentIAForexHTTPS" -ErrorAction SilentlyContinue
if ($https -and $https.State -ne "Running") {
    Start-ScheduledTask -TaskName "AgentIAForexHTTPS"
    Send-Telegram "⚠️ Serveur HTTPS du dashboard arrêté : relancé automatiquement."
    Log "HTTPS relancé"
}
$state | ConvertTo-Json | Set-Content $StateFile -Encoding UTF8
