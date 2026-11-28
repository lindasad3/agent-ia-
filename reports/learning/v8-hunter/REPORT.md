# Opportunity Hunter — v8-hunter

Scan M5, M15, H1 · 9 paires · IS 2023-02-01 → 2024-10-31 · OOS 2024-10-31 → 2025-07-31

**Statut : CANDIDATE** — tous les critères OOS sont satisfaits; OOS consulté pendant la conception : activation uniquement après test forward sur données inédites

> Conçue après lecture des OOS de v6 et v7 (règle : stratégie@TF tradée seulement si son espérance IS toutes paires est positive après coûts, sur au moins 30 trades ; timing choisi sur l'IS). Cet OOS n'est donc plus vierge : juge final = test forward MT5 mars-novembre 2026.

| Hors échantillon | Trades | Net | Rendement % | Win rate | PF | Esp. R | DD max % |
|---|---|---|---|---|---|---|---|
| Hunter avec timing | 174 | 2432.45 | 24.3245 | 0.4425 | 1.3458 | 0.1656 | 6.6621 |
| Hunter sans timing | 206 | 2887.26 | 28.8726 | 0.4709 | 1.2957 | 0.1348 | 7.0232 |

Timing choisi sur l'IS : **sans** (IS avec : PF 0.3118, sans : PF 0.7493). Le statut est jugé sur la variante retenue.

Stratégie@TF autorisées (espérance IS > 0 après coûts, toutes paires) : momentum@H1, trend_trail@H1

## Walk-forward

| Fenêtre | Trades | Net | PF | Win rate | DD % |
|---|---|---|---|---|---|
| 2024-02-01 → 2024-05-01 | 0 | 0.0 | None | None | 0.0 |
| 2024-05-01 → 2024-08-01 | 41 | -760.43 | 0.6295 | 0.4146 | 10.2435 |
| 2024-08-01 → 2024-11-01 | 50 | -577.84 | 0.7814 | 0.32 | 10.5139 |
| 2024-11-01 → 2025-02-01 | 69 | -584.72 | 0.8098 | 0.4493 | 10.4157 |
| 2025-02-01 → 2025-05-01 | 98 | 2458.46 | 1.5103 | 0.5 | 8.4784 |
| 2025-05-01 → 2025-08-01 | 61 | 1248.68 | 1.4894 | 0.5574 | 3.957 |

## Robustesse : concentration du résultat OOS

Meilleure paire : **XAUUSD** = 2715.54 sur 2887.26 de profit net. Sans XAUUSD : 160 trades, net 171.73, PF 1.0221, espérance 0.0168 R.

Global walk-forward : 319 trades, net 1784.15, PF 1.1179

## Stratégies par unité de temps — période IS uniquement (évaluation isolée, coûts inclus)

| Stratégie | TF | Trades | Esp. R |
|---|---|---|---|
| breakout | H1 | 1100 | -0.051 |
| breakout | M15 | 3249 | -0.160 |
| breakout | M5 | 7039 | -0.279 |
| london_breakout | H1 | 2669 | -0.080 |
| london_breakout | M15 | 1891 | -0.136 |
| london_breakout | M5 | 618 | -0.190 |
| mean_reversion | H1 | 217 | -0.162 |
| mean_reversion | M15 | 648 | -0.294 |
| mean_reversion | M5 | 2007 | -0.461 |
| momentum | H1 | 203 | +0.029 |
| momentum | M15 | 674 | -0.227 |
| momentum | M5 | 1962 | -0.343 |
| orderflow_absorption | H1 | 3 | +1.062 |
| orderflow_absorption | M15 | 30 | -0.167 |
| orderflow_absorption | M5 | 185 | -0.397 |
| smc_sweep | H1 | 1172 | -0.061 |
| smc_sweep | M15 | 4102 | -0.121 |
| smc_sweep | M5 | 10434 | -0.255 |
| trend_pullback | H1 | 259 | -0.020 |
| trend_pullback | M15 | 1160 | -0.130 |
| trend_pullback | M5 | 3215 | -0.193 |
| trend_trail | H1 | 750 | +0.022 |
| trend_trail | M15 | 4182 | -0.111 |
| trend_trail | M5 | 12395 | -0.297 |

## OOS par unité de temps (trades réellement choisis par le Hunter)

| TF | Trades | Net | PF |
|---|---|---|---|
| H1 | 206 | 2887.26 | 1.2957 |