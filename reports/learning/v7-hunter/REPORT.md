# Opportunity Hunter — v7-hunter

Scan M5, M15, H1 · 9 paires · IS 2023-02-01 → 2024-10-31 · OOS 2024-10-31 → 2025-07-31

**Statut : REJECTED** — espérance OOS non positive (-0.2054); profit factor OOS < 1.1 (0.7793)

> Conçue après lecture de l'OOS de v6-hunter (estimation hiérarchique stratégie@TF -> paire -> régime) : cet OOS n'est donc plus totalement vierge. Juge final : test forward MT5 mars-novembre 2026.

| Hors échantillon | Trades | Net | Rendement % | Win rate | PF | Esp. R | DD max % |
|---|---|---|---|---|---|---|---|
| Hunter avec timing | 82 | -721.46 | -7.2146 | 0.3049 | 0.7793 | -0.2054 | 10.39 |
| Hunter sans timing | 68 | -610.03 | -6.1003 | 0.4118 | 0.8224 | -0.0868 | 10.3069 |

## Walk-forward

| Fenêtre | Trades | Net | PF | Win rate | DD % |
|---|---|---|---|---|---|
| 2024-02-01 → 2024-05-01 | 50 | -1013.28 | 0.5725 | 0.26 | 10.201 |
| 2024-05-01 → 2024-08-01 | 68 | -350.4 | 0.8805 | 0.3382 | 11.352 |
| 2024-08-01 → 2024-11-01 | 167 | 105.8 | 1.0155 | 0.4072 | 10.2552 |
| 2024-11-01 → 2025-02-01 | 37 | -1031.81 | 0.3462 | 0.2973 | 10.3181 |
| 2025-02-01 → 2025-05-01 | 94 | 440.87 | 1.1097 | 0.3511 | 10.9947 |
| 2025-05-01 → 2025-08-01 | 72 | -1053.15 | 0.6349 | 0.3056 | 11.3325 |

Global walk-forward : 488 trades, net -2901.98, PF 0.8592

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
| H1 | 39 | 408.2 | 1.2947 |
| M15 | 40 | -928.92 | 0.4479 |
| M5 | 3 | -200.74 | 0.0 |