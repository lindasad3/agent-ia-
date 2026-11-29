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

## Opportunity Hunter (cerveau décisionnel)

À chaque cycle (`FXA_LOOP_SECONDS`, 20 s par défaut) :

1. **Scan** : pour chaque paire × unité de temps (`FXA_SCAN_TIMEFRAMES`, défaut M5, M15, H1), dès qu'une nouvelle
   bougie est clôturée, les features (régime, SMC, price action, order flow, contexte des unités supérieures) sont
   recalculées et les 8 stratégies évaluées. Une opportunité M5 est donc vue 5 minutes au plus après sa formation,
   sans attendre la clôture H1.
2. **Évaluation au prix actuel** (toutes les opportunités vivantes, à chaque cycle) :
   - espérance historique de la combinaison stratégie@TF × paire × régime, estimée par rétrécissement hiérarchique
     (0 → stratégie@TF toutes paires → paire → paire × régime) ;
   - moins le surcoût du spread actuel par rapport au spread typique (coût en R = (spread + commission) / risque) ;
   - plus la correction du R/R réel si le prix a bougé depuis le signal ;
   - le gain attendu en devise = espérance nette × risque du compte.
3. **Classement global** toutes paires et stratégies confondues ; les sens opposés sur une même paire se neutralisent
   s'ils sont trop proches, et les confluences ajoutent des points.
4. **Timing** : ENTRER, ATTENDRE_REPLI (prix déjà parti vers l'objectif ou étiré par rapport à l'EMA20 M5 : un ordre
   limite est visé), ATTENDRE_CONFIRMATION (dernière bougie M5 fortement contraire), ATTENDRE_SPREAD, IGNORER
   (trop près du stop). L'apprentissage décide, sur sa seule période IS, si l'attente améliore les résultats.
5. **Sélection** : la n°1 éligible (espérance nette ≥ 0,05 R, stratégie rentable sur cette unité de temps après coûts)
   passe au Risk Engine puis à l'exécution vérifiée ; une nouvelle position au plus par cycle.

Le tableau « Opportunity Hunter — classement en direct » du tableau de bord (et `GET /api/opportunities`) montre
chaque opportunité avec son espérance nette, son gain attendu, son coût, son timing et la raison de son statut.
Apprentissage : `python scripts/train_hunter.py --version vX-hunter` ; test sur données inédites :
`python scripts/forward_test.py --version vX-hunter` (sur le VPS, bougies MT5 de chaque unité de temps).

## Profils : prudent, actif, machine à opportunités

Commutables à tout moment (tableau de bord → Contrôle, ou Telegram `/profil prudent|actif|opportunites`), y compris
sur compte réel (choix du propriétaire, avec avertissement) ; `main.py` refuse toutefois tout compte réel tant qu'aucune
version du modèle n'est validée. Étude `scripts/profile_study.py` (walk-forward 2024-02 → 2025-07, 9 instruments,
coûts inclus, sorties comme en direct) — détail dans `reports/profiles/REPORT.md` :

| Profil | Ordres/jour | Gagnants | Gain moyen | Perte moyenne | PF | Résultat |
|---|---|---|---|---|---|---|
| **Prudent** (H1 rentable, espérance ≥ +0,05 R) | 0,9 | 50 % | +1,17 R | −0,98 R | 1,19 | +33 % |
| Avantage ≥ 0 | 1,2 | 47 % | +1,17 R | −0,97 R | 1,07 | +7,6 % |
| **Actif** (tout, frais ≤ 5 % du risque) | 5,0 | 46 % | +1,11 R | −0,97 R | 0,99 | −5,9 % |
| H1, toutes stratégies | 5,3 | 46 % | +1,11 R | −0,96 R | 0,95 | −22,5 % |
| H1 + M15, frais ≤ 10 % | 8,0 | 44 % | +1,12 R | −0,96 R | 0,90 | −71 % |
| **Machine** (tout, frais ≤ 10 % du risque) | 10,5 | 44 % | +1,11 R | −0,95 R | 0,91 | −80 % |
| Ancienne machine (gain visé ≥ 2R) | 13,6 | 38 % | +1,13 R | −0,94 R | 0,75 | effondrement |
| Tout prendre | 15,7 | 41 % | +1,11 R | −0,96 R | 0,79 | effondrement |

Les opportunités ne manquent pas (jusqu'à 16 par jour) ; au-delà de la meilleure, elles perdent en moyenne après frais.
Le filtre de frais (spread + commission rapportés au risque) est le levier le plus efficace en intraday. Ces données
ont déjà servi : résultats indicatifs, le test forward et le compte démo restent les juges.

Correction de méthode (29/11/2026) : les backtests fermaient toute position au bout de 48 h alors que l'agent en
direct laisse travailler son stop suiveur ; les sorties sont désormais identiques au direct (plafond 30 jours).

## Modes et contrôle

- **Manuel** : chaque opportunité validée par le Risk Engine est envoyée sur Telegram (boutons ✅/❌) et dans
  l'application avec tous les paramètres. À la validation, le risque est recontrôlé au prix courant puis l'ordre
  est exécuté et vérifié dans MT5.
- **Automatique** : exécution sans validation individuelle si `mode=auto` **et** exécution auto = ON.
- **ON/OFF**, **pause**, **arrêt d'urgence** (clôture de toutes les positions de l'agent) : application, Telegram
  (`/auto off`, `/pause`, `/stop`) ou automatiquement si une limite de perte est atteinte.

Commandes Telegram : `/status /positions /performance /signals /pause /resume /mode [manual|auto] /auto [on|off] /stop /close <ticket>`.
Seuls les chat_id autorisés sont acceptés ; un PIN peut être exigé pour les commandes sensibles.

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
.venv/bin/python -m pytest -q        # 89 tests : analyse, anti-look-ahead, risque, backtest, Hunter, forward, MT5 simulé, Telegram, API, flux complet
```
