# Bridge Quantower → Agent IA Forex

Stratégie Quantower (C#) qui transmet l'order flow temps réel à l'agent toutes les N secondes :
delta réel (côté agresseur), delta cumulé, volumes acheteurs/vendeurs, volume profile (POC / VAH / VAL),
taille du DOM sur N niveaux, déséquilibres diagonaux et absorption.

## Pourquoi des futures pour le Forex ?

Le spot FX n'a pas de carnet d'ordres centralisé : le volume « tick » d'un broker n'est pas du vrai volume.
Le vrai order flow (delta, DOM, footprint) vient des **futures CME** : 6E (EURUSD), 6B (GBPUSD), 6J (USDJPY,
sens inversé), 6A (AUDUSD), 6C (USDCAD, inversé), 6S (USDCHF, inversé), GC (or). Connectez Quantower à un flux
CME (Rithmic, CQG, dxFeed…) et lancez une instance du bridge par contrat, avec `AgentSymbol` = la paire spot.

## Installation sur le VPS (automatique)

Prérequis : Quantower installé sur le VPS (quantower.com) et lancé une fois ; un flux de données connecté.
Le vrai order flow Forex nécessite un abonnement **CME** (6E, 6B, 6J, 6A, 6C, 6S, GC) via un broker futures
(Rithmic, CQG) ou dxFeed. Pour vérifier la chaîne sans abonnement : connexion crypto gratuite (ex. Binance).

```powershell
cd C:\AgentIAForex
powershell -ExecutionPolicy Bypass -File deploy\windows\install_quantower_bridge.ps1
```

Le script trouve Quantower, installe le SDK .NET 8 si besoin, compile le plugin contre la vraie DLL de
Quantower, le copie dans `Settings\Scripts\Strategies\FxAgentBridge\` et affiche le jeton à saisir.

Dans Quantower : **Strategies Manager** → « Agent IA Forex — Bridge order flow » → une instance par contrat :
Symbol = `6E`, Symbole côté agent = `EURUSD`, URL = `http://127.0.0.1:8000`, Jeton = celui affiché,
« Inverser le sens » coché pour 6J, 6C, 6S → **Run**. Test gratuit : Symbol = `BTC/USDT`, agent = `BTCUSD`.

Vérification côté agent : `.venv\Scripts\python.exe scripts\quantower_check.py` (âge, delta, DOM, POC de chaque
flux reçu). Telegram signale le démarrage et l'interruption du flux. L'order flow réel est enregistré avec chaque
signal (`orderflow_real`) pour mesurer offline s'il améliore les résultats.

L'API Quantower utilisée a été vérifiée dans les exemples officiels (github.com/Quantower/Examples) :
`Strategy.OnRun/OnStop`, `[InputParameter]`, `Core.GetSymbol(symbol.CreateInfo())`, `Symbol.NewLast`,
`Last.Price/Size/AggressorFlag`, `DepthOfMarket.GetDepthOfMarketAggregatedCollections(new GetDepthOfMarketParameters{...})`.
Le plugin n'a pas pu être compilé dans l'environnement de développement (DLL Quantower propriétaire, Windows) :
la première compilation doit être faite sur votre machine Quantower.

## Format envoyé (POST /api/quantower/ingest, en-tête X-Bridge-Token)

```json
{"items":[{"symbol":"EURUSD","last":1.08412,"delta":-152,"cum_delta":3410,"buy_volume":820,"sell_volume":972,
  "poc":1.0838,"vah":1.0846,"val":1.0831,"dom_bid":1450,"dom_ask":980,"absorption":"bull",
  "imbalances":[{"price":1.0841,"side":"buy","ratio":3.4}]}]}
```

Si le flux s'interrompt plus de 30 s, l'agent repasse automatiquement sur les proxys de volume des bougies.
