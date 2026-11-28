# Opportunity Hunter — v6-hunter

Scan M5, M15, H1 · 9 paires · IS 2023-02-01 → 2024-10-31 · OOS 2024-10-31 → 2025-07-31

**Statut : REJECTED** — espérance OOS non positive (-0.2341); profit factor OOS < 1.1 (0.6384)

| Hors échantillon | Trades | Net | Rendement % | Win rate | PF | Esp. R | DD max % |
|---|---|---|---|---|---|---|---|
| Hunter avec timing | 55 | -842.65 | -8.4265 | 0.2545 | 0.6384 | -0.2341 | 10.2755 |
| Hunter sans timing | 67 | -910.79 | -9.1079 | 0.3731 | 0.7363 | -0.1354 | 11.7419 |

## Walk-forward

| Fenêtre | Trades | Net | PF | Win rate | DD % |
|---|---|---|---|---|---|
| 2024-02-01 → 2024-05-01 | 30 | -867.22 | 0.3912 | 0.3333 | 10.0568 |
| 2024-05-01 → 2024-08-01 | 66 | -309.35 | 0.8954 | 0.3182 | 10.751 |
| 2024-08-01 → 2024-11-01 | 93 | -305.36 | 0.9173 | 0.4194 | 10.2592 |
| 2024-11-01 → 2025-02-01 | 24 | -1016.62 | 0.1539 | 0.2083 | 10.1662 |
| 2025-02-01 → 2025-05-01 | 154 | 876.31 | 1.1437 | 0.3571 | 10.0195 |
| 2025-05-01 → 2025-08-01 | 64 | -708.41 | 0.7296 | 0.2812 | 10.1306 |

Global walk-forward : 431 trades, net -2330.63, PF 0.8705

## Stratégies par unité de temps (évaluation isolée, coûts inclus)

| Stratégie | TF | Trades | Esp. R |
|---|---|---|---|
| breakout | H1 | 1497 | -0.028 |
| breakout | M15 | 4712 | -0.149 |
| breakout | M5 | 10399 | -0.259 |
| london_breakout | H1 | 3788 | -0.062 |
| london_breakout | M15 | 2556 | -0.105 |
| london_breakout | M5 | 782 | -0.159 |
| mean_reversion | H1 | 299 | -0.159 |
| mean_reversion | M15 | 948 | -0.272 |
| mean_reversion | M5 | 2940 | -0.430 |
| momentum | H1 | 294 | +0.038 |
| momentum | M15 | 948 | -0.202 |
| momentum | M5 | 2826 | -0.319 |
| orderflow_absorption | H1 | 3 | +1.062 |
| orderflow_absorption | M15 | 37 | -0.256 |
| orderflow_absorption | M5 | 247 | -0.388 |
| smc_sweep | H1 | 1686 | -0.067 |
| smc_sweep | M15 | 5855 | -0.112 |
| smc_sweep | M5 | 15195 | -0.239 |
| trend_pullback | H1 | 458 | -0.058 |
| trend_pullback | M15 | 1715 | -0.122 |
| trend_pullback | M5 | 4735 | -0.179 |
| trend_trail | H1 | 1248 | +0.025 |
| trend_trail | M15 | 6104 | -0.107 |
| trend_trail | M5 | 18118 | -0.275 |

## OOS par unité de temps (trades réellement choisis par le Hunter)

| TF | Trades | Net | PF |
|---|---|---|---|
| H1 | 25 | 101.56 | 1.1008 |
| M15 | 27 | -762.67 | 0.3317 |
| M5 | 3 | -181.54 | 0.0 |