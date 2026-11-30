# Agent IA Forex — multi-stratégies, Quantower + MetaTrader 5

Agent de trading Forex qui analyse les marchés, identifie le régime (tendance, range, volatilité, liquidité),
choisit la stratégie la plus adaptée parmi 8, contrôle le risque via un moteur indépendant, exécute sur MT5
(mode manuel avec validation ou mode automatique), notifie tout sur Telegram et se pilote depuis une
application Web installable (PWA). L'apprentissage est **offline** et une nouvelle version n'est activée que
si elle passe des critères hors échantillon.

> ⚠️ Le trading comporte un risque de perte en capital. Aucun résultat passé, simulé ou backtesté ne garantit les
> résultats futurs. Utilisez d'abord un compte **démo**.

## Architecture

```mermaid
flowchart LR
  QT[Quantower<br/>plugin C#] -- order flow --> API
  MT5[MetaTrader 5<br/>terminal] <-- ordres / cotations --> BRK[MT5Broker]
  subgraph Agent [Agent Python — VPS Windows]
    BRK --> FE[Features MTF<br/>PA · SMC · régimes · order flow]
    FE --> BR[Opportunity Hunter<br/>9 paires × M5/M15/H1 × 8 stratégies<br/>classement global · EV nette · timing]
    BR --> RE[Risk Engine<br/>indépendant, 17 contrôles]
    RE --> EX[Exécution vérifiée<br/>BE · trailing · clôture]
    EX --> DB[(SQLite)]
    API[FastAPI + PWA]
  end
  DB --> API
  EX --> TG[Telegram]
  TG -- /commandes, validation --> BR
  LAB[Laboratoire offline<br/>backtest M1 · Optuna · walk-forward] -- version validée --> BR
```

| Rôle | Composant | Dossier |
|---|---|---|
| Recherche (Étape 1) | 109 dépôts GitHub analysés, classés, composants testés | `research_lab/` |
| Analyse | Indicateurs, régimes, price action (BOS/CHOCH, S/R, chandeliers), SMC (FVG, OB, sweeps, BSL/SSL, premium/discount), order flow, MTF | `forex_agent/analysis/` |
| Stratégies | Trend Pullback, Volatility Breakout, Range Mean Reversion, SMC Liquidity Sweep, Order Flow Absorption, Momentum, Trend Breakout + Trailing, London Breakout | `forex_agent/strategies/` |
| Cerveau IA | **Opportunity Hunter** : scan continu de toutes les paires en M5/M15/H1, espérance nette au prix et au spread actuels, classement global, timing d'entrée, conflits/confluences, explication | `forex_agent/brain/hunter.py` |
| Risque | Volume, risque %, R/R, pertes jour/semaine, drawdown, positions max, exposition globale et par devise, doublons, spread, slippage, news | `forex_agent/risk/engine.py` |
| Exécution | MT5 (vérification réelle de chaque ordre), broker papier (simulation) | `forex_agent/execution/` |
| Apprentissage | Backtest sur M1 réelles, Optuna imbriqué, walk-forward, méta-modèle, registre de versions, revue du journal | `forex_agent/learning/` |
| Interface | API REST + PWA (9 sections) | `forex_agent/api/`, `forex_agent/web/` |
| Notifications | Bot Telegram (signaux, exécutions, suivi, commandes sécurisées) | `forex_agent/notify/` |
| Données avancées | Bridge Quantower (delta, DOM, volume profile, déséquilibres, absorption) | `quantower_bridge/` |
| Déploiement | VPS Windows, démarrage auto, HTTPS | `deploy/windows/` |

## Démarrage rapide (simulation, Linux/Mac/Windows)

```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python scripts/download_data.py          # données M1 réelles (HuggingFace), ~800 Mo
.venv/bin/python scripts/train.py                  # apprentissage offline complet -> models/, reports/learning/
FXA_BROKER=paper FXA_ALLOW_UNVALIDATED_MODEL=true FXA_API_PASSWORD=motdepasse .venv/bin/python scripts/run_agent.py
```

Ouvrir http://localhost:8000 (utilisateur `admin`). En mode `paper`, l'agent rejoue l'historique réel en
accéléré : tout est étiqueté **SIMULATION** et aucun ordre réel n'est passé.

## Production (compte démo MT5)

1. VPS **Windows** (MT5 et Quantower sont des applications Windows) : 4 vCPU, 8 Go RAM.
   Pas à pas pour Contabo : [`deploy/windows/GUIDE_CONTABO_MT5.md`](deploy/windows/GUIDE_CONTABO_MT5.md).
2. `deploy\windows\bootstrap.ps1` : Git, Python 3.12, MetaTrader 5, dépendances, assistant `.env`
   (`scripts/setup.py`), diagnostic + ordre de test (`scripts/mt5_check.py --test-order`), démarrage automatique.
3. Telegram : [`deploy/windows/GUIDE_TELEGRAM.md`](deploy/windows/GUIDE_TELEGRAM.md) — `scripts/setup.py telegram`
   détecte automatiquement votre chat_id.
4. (rappel) Activer « Algo Trading » dans MT5 et utiliser un compte démo.
5. HTTPS + application sur téléphone : `deploy\windows\enable_https.ps1` (adresse gratuite DuckDNS + certificat
   automatique Caddy, démarrage automatique).
6. Quantower : voir `quantower_bridge/README.md`.
7. Vérifier : `python scripts/mt5_check.py --test-order` (ordre 0.01 lot ouvert puis fermé, compte démo uniquement).

## Valider le modèle sur des données inédites

`python scripts/forward_test.py` (sur le VPS) rejoue la dernière version, **figée**, sur l'historique réel du broker
postérieur à toutes ses données d'entraînement (v3 : à partir du 2026-03-01). Si les critères sont remplis
(PF ≥ 1,1, espérance > 0, ≥ 30 trades, DD ≤ 15 %), la version devient active ; sinon elle reste réservée au démo.
Rapport : `reports/forward/<version>_<date>/REPORT.md`.

Recherche sur ~14 ans d'historique MT5 (robustesse + walk-forward de l'agent + version `v5-long`) :
`python scripts/research_long.py` sur le VPS, puis `python scripts/forward_test.py --version v5-long`.

Démonstration complète en 17 étapes : [`docs/DEMO_CHECKLIST.md`](docs/DEMO_CHECKLIST.md).
Accès à l'application (VPS, téléphone) : [`deploy/windows/GUIDE_ACCES_APP.md`](deploy/windows/GUIDE_ACCES_APP.md).

## Cerveau adaptatif (Opportunity Hunter)

L'agent n'applique pas des règles figées tirées de l'historique : il **apprend en tradant**.

1. **Détection** — boucle toutes les 20 s ; à chaque clôture de bougie M5, M15, H1 ou H4, les 9 stratégies sont
   évaluées sur les 9 instruments (analyse : régime, structure, SMC, order flow, unités supérieures).
2. **Croyance** — pour chaque stratégie@unité de temps, une espérance en R :
   historique (`models/prior`, toutes stratégies × unités, coûts inclus, poids plafonné à 50 trades) **+ trades réels
   de l'agent** (les récents comptent plus : demi-vie 60 jours). Corrigée au prix et au spread du moment.
3. **Décision** (profil Adaptatif, par défaut) — tirage de Thompson : chaque opportunité est jouée avec une probabilité
   égale à la confiance P(espérance > 0). Ce qui marche est souvent joué, l'incertain est testé, ce qui perd devient
   rare — et redevient joué si le marché change. Profil Prudent : seulement si confiance ≥ 60 %.
4. **Taille** — 15 % à 100 % du risque maximum (0,5 % par ordre) selon la confiance ; le Risk Engine, indépendant,
   plafonne, contrôle l'exposition (8 positions, 3 % de risque total, 2,5 % par devise) et coupe à −3 % jour / −6 %
   semaine (reprise automatique) ou −10 % depuis le plus haut (réinitialisation manuelle).
5. **Garde-fous du présent** — frais (spread + commission) ≤ 10 % du risque, spread anormal, prix trop près du stop,
   sens opposés sur une même paire ; **entrée seulement près du niveau du signal (±0,25 R) et pendant la bougie qui
   suit** ; M5 analysé mais pas tradé.

**Leçon du 30/11/2026 (pertes en démo).** Réévaluées toutes les 20 s, les opportunités dont le prix filait vers le stop
paraissaient meilleures (R/R « amélioré », jusqu'à +0,3 R d'espérance ajoutée, et un spread bas « récompensé » par un
stop plus proche) : l'agent les prenait au pire moment, en grande taille. Corrigé : jamais de bonus d'espérance quand
le prix s'éloigne du signal, fenêtre d'entrée stricte. Test d'inversion sur ~120 000 trades historiques : en M5/M15
les trades perdent **dans les deux sens** (−0,21 R normal / −0,19 R inversé en M5) — inverser ne sert à rien, ce
sont les frais sans avantage qui coûtent ; en H1/H4 le sens normal est meilleur que l'inverse. Autopsie des trades
réels : `python scripts/post_mortem.py` (par unité de temps, instrument, stratégie, décision, session ; rejoue chaque
trade et son inverse sur les M1 du broker).

Le nombre d'ordres n'est fixé nulle part : il dépend du marché et de ce que l'agent apprend.

**Instruments prioritaires** (`FXA_PRIORITY_SYMBOLS`, défaut or + NASDAQ) : toujours scannés (ajoutés s'ils manquent dans `FXA_SYMBOLS`), classés en premier, exploités et testés ; les autres instruments (devises) ne sont joués que sur opportunité claire (confiance ≥ 50 %). Le NASDAQ est retrouvé chez le broker sous ses noms usuels (NAS100, US100, USTEC…) ou par sa description ; sinon l'agent le signale et `FXA_MT5_SYMBOL_MAP` permet d'indiquer le nom exact. Pas d'historique NASDAQ dans le socle : il part de la moyenne des stratégies et apprend de ses trades réels. Tableau de bord :
« Opportunity Hunter » (décision, confiance, taille de chaque opportunité), « Activité par heure » (motifs exacts),
« Apprentissage en direct » (confiance de chaque stratégie), page « Réflexion IA » (une ligne par décision : ce que l'agent a vu, ce qu'il en pense, son tirage, sa décision, l'issue ; jauges « l'agent exagère-t-il ? »). Bouton « ⚡ Ordre de test » / Telegram `/go` : meilleure opportunité du moment en taille minimale, Risk Engine inchangé. Telegram : `/profil adaptatif|prudent`, `/apprentissage`.
Compte réel : observation seulement tant qu'aucune version n'est validée (règle du projet).

Socle historique : `python scripts/build_prior.py`. Étude du cerveau (walk-forward avec apprentissage en ligne) :
`python scripts/profile_study.py` → `reports/profiles/REPORT.md`.

## Modes et contrôle

- **Manuel** : chaque opportunité validée par le Risk Engine est envoyée sur Telegram (boutons ✅/❌) et dans
  l'application avec tous les paramètres. À la validation, le risque est recontrôlé au prix courant puis l'ordre
  est exécuté et vérifié dans MT5.
- **Automatique** : exécution sans validation individuelle si `mode=auto` **et** exécution auto = ON.
- **ON/OFF**, **pause**, **arrêt d'urgence** (clôture de toutes les positions de l'agent) : application, Telegram
  (`/auto off`, `/pause`, `/stop`) ou automatiquement si une limite de perte est atteinte.

Commandes Telegram : `/status /positions /performance /signals /pause /resume /mode [manual|auto] /auto [on|off] /stop /close <ticket>`.
Propriétaires : les chat_id de `FXA_TELEGRAM_CHAT_IDS`. Quand un autre compte écrit au bot, le propriétaire reçoit une demande d'accès avec les boutons ✅ Autoriser (accès complet) / ❌ Refuser ; les membres autorisés reçoivent toutes les notifications et ont toutes les commandes (conservés en base). `/utilisateurs` et `/retirer <chat_id>` : propriétaire seulement. Un PIN peut être exigé pour les commandes sensibles.

## Sécurité

Identifiants uniquement dans `.env` (jamais en base ni dans l'app) · mot de passe PBKDF2 + JWT · limitation des
tentatives de connexion · jeton dédié pour le bridge Quantower · compte MT5 **réel refusé** par défaut
(`FXA_ALLOW_LIVE_ACCOUNT`) · modèle non validé interdit sur compte réel · sauvegardes SQLite automatiques ·
journal complet des opérations · reconnexion automatique et alertes de déconnexion.

## Résultats mesurés (honnêtes)

Voir `reports/learning/v3/REPORT.md`. Sur 9 instruments (2023-01 → 2025-07, M1 réelles, spread + commission 7 $/lot) :

| Test | Trades | Rendement | Profit factor | Drawdown max |
|---|---|---|---|---|
| Agent complet hors échantillon (9 mois, jamais optimisé) | 184 | +2,3 % | 1,03 | 11,6 % |
| Walk-forward (7 fenêtres de 3 mois) | 576 | −6,8 % | 0,98 | — |

### Cerveau adaptatif (version finale, `reports/profiles/REPORT.md`)

Walk-forward 2024-02 → 2025-07, 9 instruments, M5/M15/H1/H4, apprentissage en ligne continu, coûts inclus, risque
max 0,5 % par ordre (données déjà consultées : indicatif) :

| Profil | Ordres/jour | Gagnants | Gain moyen | Perte moyenne | PF | Espérance | Résultat | DD max |
|---|---|---|---|---|---|---|---|---|
| Adaptatif (par défaut, sans M5) | 6,5 | 44 % | +1,19 R | −0,93 R | 0,99 | +0,01 R | −3,3 % | 29 % |
| Prudent | 1,3 | 46 % | +1,15 R | −0,92 R | 1,04 | +0,03 R | +4,7 % | 9 % |

Avant la leçon du 30/11 (M5 tradé, bonus d'espérance) : adaptatif 7,8 ordres/jour, PF 0,94, −24 %. L'apprentissage en ligne divise par deux la perte par trade de l'adaptatif (−0,05 R sans apprentissage). L'adaptatif
paie des tests pour apprendre ; il se resserre automatiquement sur ce qui gagne en direct. Juge final : test forward
`python scripts/forward_test.py --version v10-adaptatif` (mars → novembre 2026, une seule fois) et le compte démo.

### Opportunity Hunter (M5/M15/H1, 9 instruments, IS 2023-02 → 2024-10, OOS 2024-10 → 2025-07)

| Version | OOS trades | Rendement | PF | DD max | Walk-forward PF | Statut |
|---|---|---|---|---|---|---|
| v6-hunter (toutes stratégies, toutes unités) | 55 | −8,4 % | 0,64 | 10,3 % | 0,87 | rejetée |
| v7-hunter (+ estimation hiérarchique) | 82 | −7,2 % | 0,78 | 10,4 % | 0,86 | rejetée |
| v8-hunter (+ stratégie@TF tradée seulement si rentable après coûts sur l'IS ; timing choisi sur l'IS) | 206 | +28,9 % | 1,30 | 7,0 % | 1,12 | rejetée au test forward |

**Test sur données inédites de v8-hunter** (historique MT5 du broker, 2026-03-01 → 2026-11-28, 9 instruments) :
50 trades, −1,6 %, PF 0,94, espérance −0,04 R, drawdown 11,5 % → **non validée**. Le disjoncteur de drawdown du
Risk Engine (10 %) a coupé les nouvelles entrées, d'où le faible nombre de trades. L'avantage mesuré en OOS venait de
la hausse de l'or de 2025 et ne s'est pas reproduit. Cette période est désormais « consommée » : une nouvelle version
ne pourra pas être retouchée jusqu'à la réussir.

Constats : en M5/M15, **aucune** des 8 stratégies n'est rentable après spread + commission sur l'IS (−0,11 à −0,46 R
par trade) ; le Hunter continue de les scanner mais ne les trade pas. En H1, seules `trend_trail` et `momentum` le sont.
L'attente d'un meilleur timing dégrade l'IS (PF 0,31 contre 0,75) : v8 entre immédiatement, en gardant les
protections « trop près du stop » et « spread anormal ».
Limites de v8, à lire avant tout usage : sa règle a été conçue après avoir vu les OOS de v6/v7 (OOS non vierge) ;
94 % du profit OOS vient de l'or (XAUUSD, +2 716 sur +2 887 ; sans lui : 160 trades, PF 1,02) ; son rejeu IS est
perdant (PF 0,75) et les 3 premières fenêtres walk-forward aussi. Elle était donc restée **candidate** (démo uniquement) en attendant le test forward MT5, qu'elle a échoué (ci-dessous).

### Recherche tendance H4/D1 (en cours sur le VPS)

Après l'échec de v8, la recherche change de source d'avantage : suivi de tendance H4/D1 (cassure de canal, stop
suiveur en ATR, filtre de tendance de fond), sur ~14 ans d'historique MT5, swaps du broker inclus. Le protocole et
les critères sont fixés avant exécution dans `forex_agent/learning/trend_research.py` (12 réglages, sélection chaque
année sur les 5 années précédentes, critères avec et sans swaps, dépendance à un seul instrument interdite).
Sur le VPS : `python scripts/research_trend.py`, puis, seulement si les critères sont atteints, une seule fois :
`python scripts/forward_test.py --version v9-trend`.

Aucune version n'atteint encore les critères d'activation (PF OOS ≥ 1,1, espérance > 0, ≥ 30 trades, DD ≤ 15 %).
Deux stratégies sont positives hors échantillon : Trend Breakout + Trailing (PF 1,55) et London Breakout (PF 1,32).
Par conception, l'agent **ne trade pas un compte réel** tant qu'aucune version n'est validée.

## Tests

```bash
.venv/bin/python -m pytest -q        # 109 tests : analyse, anti-look-ahead, risque, backtest, Hunter, forward, MT5 simulé, Telegram, API, flux complet
```
