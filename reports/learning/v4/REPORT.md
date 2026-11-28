# Rapport d'apprentissage offline — v4

Timeframe d'entrée **H1** · 9 instruments · capital 10,000 USD · IS 2023-01-18 → 2024-10-27 · OOS 2024-10-27 → 2025-07-31

**Statut : REJECTED** — espérance OOS non positive (-0.0501); profit factor OOS < 1.1 (0.8832)

## Pré-validation

- Données : 9/9 instruments valides (≥ 90 jours, sans NaN, OHLC cohérents)
- Agrégation MTF : OK
- Absence de look-ahead : OK (3 sondages)
- Stratégies < 30 trades IS : aucune

## Agent complet — hors échantillon (jamais optimisé)

| Trades | Profit net | Rendement | Win rate | Profit factor | Espérance (R) | Drawdown max |
|---|---|---|---|---|---|---|
| 124 | -712.90 $ | -7.13 % | 37.9 % | 0.88 | -0.05 | 10.14 % |

### Par stratégie (OOS)

| Stratégie | Trades | Net $ | Win rate | PF | Esp. R |
|---|---|---|---|---|---|
| momentum | 20 | -328.60 | 45.0 % | 0.70 | -0.16 |
| trend_trail | 104 | -384.30 | 36.5 % | 0.92 | -0.03 |

### Par paire (OOS)

| Paire | Trades | Net $ | Win rate | PF |
|---|---|---|---|---|
| AUDUSD | 3 | -308.12 | 0.0 % | 0.00 |
| EURJPY | 39 | -1,241.63 | 30.8 % | 0.41 |
| EURUSD | 3 | 78.58 | 66.7 % | 1.79 |
| GBPJPY | 35 | -1,033.02 | 25.7 % | 0.48 |
| GBPUSD | 4 | 254.72 | 100.0 % | - |
| USDCAD | 3 | 237.22 | 66.7 % | 3.40 |
| USDCHF | 3 | -192.64 | 33.3 % | 0.03 |
| USDJPY | 11 | 81.38 | 45.5 % | 1.16 |
| XAUUSD | 23 | 1,410.63 | 52.2 % | 2.80 |

## Walk-forward (fenêtres de test de 3 mois)

Global : 234 trades, net -2,558.02 $, PF 0.79, win rate 35.9 %, espérance -0.11 R

| Fenêtre | Trades train | Trades test | Net $ | PF | Win rate | DD max |
|---|---|---|---|---|---|---|
| 2024-01-18 → 2024-04-18 | 331 | 16 | -1,048.71 | 0.07 | 12.5 % | 11.12 % |
| 2024-04-18 → 2024-07-18 | 499 | 37 | -44.07 | 0.98 | 35.1 % | 10.57 % |
| 2024-07-18 → 2024-10-18 | 665 | 25 | -971.04 | 0.31 | 28.0 % | 10.32 % |
| 2024-10-18 → 2025-01-18 | 752 | 66 | -206.61 | 0.93 | 42.4 % | 6.36 % |
| 2025-01-18 → 2025-04-18 | 782 | 51 | 116.42 | 1.05 | 39.2 % | 7.36 % |
| 2025-04-18 → 2025-07-18 | 774 | 32 | -615.24 | 0.64 | 28.1 % | 10.52 % |
| 2025-07-18 → 2025-10-18 | 754 | 7 | 211.24 | 2.47 | 71.4 % | 1.00 % |

## Stratégies isolées (avant arbitrage du cerveau)

| Stratégie | IS trades | IS esp. R | OOS trades | OOS esp. R |
|---|---|---|---|---|
| momentum | 202 | +0.034 | 92 | +0.047 |
| trend_trail | 740 | +0.030 | 508 | +0.018 |

## Optimisation Optuna imbriquée (IS-A recherche / IS-B validation)

| Stratégie | Réf. IS-A | Meilleur IS-A | Réf. IS-B | Meilleur IS-B | Adopté | Essais (élagués) |
|---|---|---|---|---|---|---|
| momentum | -0.875 | -0.39 | 2.006 | 1.893 | non | 15 (0) |
| trend_trail | -0.183 | 0.275 | 1.407 | -1.052 | non | 15 (4) |

## Méta-modèle ML

- Statut : **rejeté (pas d'avantage hors échantillon)** (n=942)
- AUC OOS : 0.5087 · Brier 0.2672 vs base 0.2397
- Filtre optimal : {'threshold': 0.54, 'n': 136, 'exp_r': 0.3658} · espérance sans filtre 0.0424

## Méthodologie et limites

- Exécution à l'ouverture suivant le signal, chemin du prix rejoué sur M1 réelles, SL prioritaire si SL et TP dans la même minute, spread typique + commission 7 $/lot.
- Les performances passées ne garantissent pas les performances futures ; le slippage réel et les spreads variables (news) peuvent dégrader les résultats.
- Le modèle de production est réappris sur tout l'historique après validation ; le chiffre de référence reste le test OOS ci-dessus.