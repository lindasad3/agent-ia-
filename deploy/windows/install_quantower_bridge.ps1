# Compile et installe le bridge Quantower -> agent, avec la vraie DLL de Quantower.
#   powershell -ExecutionPolicy Bypass -File C:\AgentIAForex\deploy\windows\install_quantower_bridge.ps1
# Prérequis : Quantower installé sur ce VPS et lancé au moins une fois.
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"
$Root = (Resolve-Path "$PSScriptRoot\..\..").Path

# 1. Trouver Quantower (dossier TradingPlatform\v1.x.y\bin le plus récent)
$dll = Get-ChildItem -Path "C:\", "$env:LOCALAPPDATA", "$env:ProgramFiles" -Filter "TradingPlatform.BusinessLayer.dll" -Recurse -Depth 6 -ErrorAction SilentlyContinue |
    Where-Object { $_.DirectoryName -match "TradingPlatform\\v[\d\.]+\\bin$" } | Sort-Object LastWriteTime -Descending | Select-Object -First 1
if (-not $dll) { Write-Host "Quantower introuvable : installez-le (quantower.com), lancez-le une fois, puis relancez ce script." -ForegroundColor Red; exit 1 }
$Bin = $dll.DirectoryName
$QtRoot = (Resolve-Path "$Bin\..\..\..").Path
Write-Host "Quantower trouvé : $Bin" -ForegroundColor Green

# 2. SDK .NET 8 (compilation du plugin)
$dotnet = "C:\Program Files\dotnet\dotnet.exe"
$hasSdk = (Test-Path $dotnet) -and ((& $dotnet --list-sdks) -match "^8\.")
if (-not $hasSdk) {
    Write-Host "Installation du SDK .NET 8..."
    Invoke-WebRequest "https://dot.net/v1/dotnet-install.ps1" -OutFile "$env:TEMP\dotnet-install.ps1" -UseBasicParsing
    & "$env:TEMP\dotnet-install.ps1" -Channel 8.0 -InstallDir "C:\Program Files\dotnet"
}
$env:DOTNET_CLI_TELEMETRY_OPTOUT = "1"; $env:DOTNET_NOLOGO = "1"

# 3. Compilation contre la DLL réelle de Quantower
& $dotnet build "$Root\quantower_bridge\FxAgentBridge.csproj" -c Release -p:QuantowerBin="$Bin" -o "$Root\quantower_bridge\out"
if ($LASTEXITCODE -ne 0) {
    Write-Host "Échec de compilation : envoyez les lignes 'error' ci-dessus pour correction." -ForegroundColor Red; exit 1
}

# 4. Installation dans le dossier des stratégies de Quantower
$Dest = Join-Path $QtRoot "Settings\Scripts\Strategies\FxAgentBridge"
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
Copy-Item "$Root\quantower_bridge\out\FxAgentBridge.dll" $Dest -Force
Write-Host "Plugin installé : $Dest\FxAgentBridge.dll" -ForegroundColor Green

# 5. Jeton du bridge (doit être identique dans Quantower et dans .env)
$tok = ((Get-Content "$Root\.env" -Encoding UTF8) | Where-Object { $_ -match "^FXA_QUANTOWER_TOKEN=" }) -replace "^FXA_QUANTOWER_TOKEN=", ""
$tok = $tok.Trim("'", '"')
if (-not $tok -or $tok -match "change-me") {
    & "$Root\.venv\Scripts\python.exe" "$Root\scripts\setup.py" secrets | Out-Null
    $tok = (((Get-Content "$Root\.env" -Encoding UTF8) | Where-Object { $_ -match "^FXA_QUANTOWER_TOKEN=" }) -replace "^FXA_QUANTOWER_TOKEN=", "").Trim("'", '"')
}
Write-Host ""
Write-Host "== Dans Quantower ==" -ForegroundColor Cyan
Write-Host " 1. Redémarrez Quantower, connectez votre flux de données (CME pour le Forex : 6E, 6B, 6J, 6A, 6C, 6S, GC)."
Write-Host " 2. Menu > Strategies Manager > « Agent IA Forex — Bridge order flow » > une instance par contrat :"
Write-Host "      Symbol = 6E (contrat CME)   Symbole côté agent = EURUSD   URL = http://127.0.0.1:8000"
Write-Host "      Jeton du bridge = $tok"
Write-Host "      Cochez « Inverser le sens » pour 6J (USDJPY), 6C (USDCAD), 6S (USDCHF)."
Write-Host " 3. Run, puis vérifiez : .venv\Scripts\python.exe scripts\quantower_check.py"
Write-Host " Test gratuit sans abonnement CME : connexion crypto (ex. Binance) + Symbol BTC/USDT, Symbole côté agent = BTCUSD."
