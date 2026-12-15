# Agent IA Forex — épuré, automatique, orienté gains

Agent de trading qui analyse le **présent** (technique + fondamental simple), ouvre seul ses positions avec
SL/TP, les surveille en continu et **adapte le stop et l'objectif en plein trade** pour protéger les gains.
Pas d'apprentissage historique : le compte démo est le juge. Suivi via Telegram et une application Web (PWA).

> ⚠️ Le trading comporte un risque de perte en capital. Utilisez d'abord un compte **démo**.

**Philosophie : dynamique et réactif.** L'agent réagit à chaque bougie et à chaque mouvement de prix. Souple sur la manière (lecture du marché, choix des trades, SL/TP ajustés en
plein trade), rigide sur le risque (risque max, stop toujours posé et jamais élargi). L'agent s'adapte au marché
présent, pas à ses derniers résultats ; chaque adaptation est mesurée avant d'être activée.

## Comment il décide

1. **Surveille** 11 instruments — or (XAUUSD), argent (XAGUSD), NASDAQ (NAS100, ou QQQM, l'ETF du NASDAQ-100, quand
   le CFD est fermé au trading), EURUSD, GBPUSD, USDJPY, AUDUSD, USDCAD, USDCHF, EURJPY — en M15/H1/H4, à chaque
   bougie clôturée (boucle de 20 s). Tous sont suivis même si un ancien `FXA_SYMBOLS` du `.env` en liste moins ; un
   instrument hors de cette liste est ignoré (signalé au démarrage). Un instrument fermé au trading par le broker (MT5 « Trade : Disabled », code 10017) est lu pour le
   fondamental mais jamais tradé.
2. **5 recettes** proposent des idées complètes (sens, entrée, SL, TP) : repli de tendance, momentum,
   cassure + stop suiveur, tendance longue, cassure de session.
3. Chaque idée entre dans une **famille d'intention** :
   * **Petit gain** (objectif 1 R) — or et argent pendant Londres+New York, NASDAQ/QQQM à l'ouverture américaine
     (QQQM, une action : petits gains seulement, clôturés en fin de fenêtre, jamais gardés la nuit) ;
   * **Gain moyen** (objectif 2 R) — tendance et momentum en H1/H4 ;
   * **Gros gain** (objectif 3 R puis stop suiveur) — cassures de tendance.
4. Le **présent tranche** : frais ≤ 10 % du risque, spread normal, prix pas déjà parti (jamais d'achat au
   sommet d'une bougie géante : une cassure qui clôture à plus d'1 ATR au-delà du niveau cassé est refusée), pas d'entrée
   22-23 h UTC (rollover) ni autour d'une grosse annonce, fondamental (dollar fort/faible, humeur
   risque/refuge) pas à contre-courant.
5. **Organisation** : tous les instruments ont la même importance (la meilleure idée passe en premier),
   1 position par instrument (NAS100 et QQQM comptent pour un seul : le même marché), au plus 2 paris sur une même
   devise (4 en mode actif), quotas par famille (2 petits / 2 moyens / 1 gros ; 5 de chaque en mode actif).
   Jamais deux positions sur un même instrument, même en **mode actif** (voir plus bas).
6. Le **Risk Engine indépendant** recalcule tout et peut refuser : risque ≤ 0,5 % par trade, pertes
   limitées à 3 %/jour et 6 %/semaine, drawdown 10 %, 10 positions au plus, un ordre n'utilise jamais plus de la
   moitié de la marge libre, stops plafonnés (or ≤ 80 $, argent ≤ 2,20 $, NASDAQ ≤ 800 points, QQQM ≤ 8 $ :
   un stop plus large donne un lot plus petit, le risque en euros reste le même).

## Une fois la position ouverte : le gardien

Le gardien pilote chaque position comme un trader devant son écran : il relit le marché à chaque bougie
clôturée et adapte le stop (SL) et l'objectif (TP) en plein trade.

**Ce que fait le marché :**

* le dernier creux (achat) / sommet (vente) est **cassé par une bougie franche** → le scénario est mort : sortie
  immédiate, sans attendre le stop ;
* **grosse bougie contraire**, ou mèche sous le creux → stop resserré juste derrière la bougie ;
* **nouveau creux plus haut** confirmé depuis l'entrée → le stop monte sous ce creux (l'escalier) ;
* marché **nerveux** → on laisse respirer (protection à +0,7 R, garde 40 % du sommet) ; **calme** → protection
  dès +0,4 R, garde 60 % ;
* le mouvement **accélère** près de l'objectif → objectif repoussé d'1 R (gros et moyens gains) ;
* le mouvement **faiblit** → objectif rapproché ; **obstacle** solide (niveau touché 2 fois) avant l'objectif →
  objectif placé juste devant (petits et moyens gains) ;
* le trade **n'avance pas** → risque réduit de moitié, puis sortie ;
* le **fondamental** (dollar, humeur) se retourne contre la position → protection dès +0,3 R ;
* le cerveau détecte un **signal inverse** → gain encaissé, ou risque restant divisé par deux.

**Ce que fait le gain :** à +0,5 R le trade ne peut plus perdre (message Telegram « 🔒 protégée ») ; ensuite le stop garde au moins 50 % du meilleur
gain ; si le gain s'essouffle, l'agent encaisse.

**Le panier protégé** (choix de l'utilisateur le 10/12) : dès qu'au moins 4 positions sont en gain en même temps et que
leur gain total atteint +1 R (le risque moyen d'une de ces positions), l'agent garde au moins la moitié du meilleur gain
total : s'il retombe à la moitié, il ferme tout le panier (un message « 🧺 Panier fermé ») ; sinon chacune continue vers
son objectif. Ces positions sont souvent un même pari (ex. vendre or, argent, livre et dollar australien = parier 4 fois
sur la hausse du dollar) : elles se retourneraient ensemble. Pas de fermeture à quelques euros de gain : elle couperait
les gros gains, qui font tout l'avantage de l'agent.

**L'horloge :** petits gains clôturés en fin de session ; petits et moyens jamais gardés le week-end ; grosse
annonce imminente : petits gains encaissés, stop resserré sur le reste.

Règles absolues : le stop n'est **jamais élargi ni redescendu** ; seules des bougies clôturées sont lues ; les
positions manuelles ne sont jamais touchées. Sur l'accueil, chaque position affiche ce que le gardien voit.

## La discipline (leçon du dernier trade)

* une perte → pause 45 min sur l'instrument, puis taille réduite de moitié jusqu'à un gain ;
* la même recette perd 2 fois dans la journée → stoppée jusqu'au lendemain ;
* vous fermez une position à la main → l'agent respecte votre décision (pause 2 h) ;
* journée déjà à ±1,5 % → toutes les tailles réduites de moitié.

## Le mode actif (essai sur le compte démo)

Voulu par l'utilisateur : plus de positions dans la journée, à condition de savoir s'arrêter.
* **plusieurs positions à la fois, chacune sur un instrument différent** : jamais deux fois le même (ni une position
  sur un instrument où une position manuelle est ouverte) ; quotas de 5 par famille au lieu de 2 / 2 / 1 ;
* des **mises plus petites** : environ 0,3 % du compte par trade, le plafond de risque total (2,5 %) ne bouge pas ;
* **plus d'occasions** (« essai libéré », 10/12) : 11 instruments, petits gains aussi sur les devises pendant
  Londres + New York, jusqu'à 4 paris sur une même devise, score minimal 50, prix déjà parti accepté jusqu'à 0,4 R,
  3 entrées par cycle, pause de 20 min après une perte (45 en normal), stratégie stoppée après 3 pertes du jour (2) ;
* **savoir s'arrêter** : dès que le résultat réalisé de la journée atteint +3 R ou −2 R (1 R ≈ 0,3 % du compte),
  plus de nouvelle position jusqu'au lendemain (message Telegram) ; les positions ouvertes restent gérées par le gardien ;
* **jugé avec des conditions fixées à l'avance** : au bout de 7 jours (au moins 10 trades), si la moyenne par trade
  est négative, retour automatique aux réglages normaux (message Telegram) ; sinon il est gardé.
  Quand les règles changent, l'essai repart de zéro (seuls les trades ouverts depuis comptent).

Suivi : `/status` sur Telegram, page Décisions de l'application, `diagnose.py` (section 1), `post_mortem.py` (par mode).
Pour revenir tout de suite aux réglages normaux : `FXA_ACTIVE_MODE=false` dans `.env`, puis redémarrer l'agent.

## Compte d'une société de financement (prop firm)

Désactivé par défaut : sans ces lignes dans `.env`, l'agent fonctionne exactement comme sur le démo. Le cerveau, les
recettes, le gardien, le panier, la discipline et la mise (~0,3 %) ne changent jamais ; seules les protections
s'adaptent aux règles de la firme (`forex_agent/risk/prop.py`). Exemple : Funded Trader Markets, Instant Standard
25 000 $ (limites de la firme : 3 % par jour et 5 % au total, du capital de départ ; FAQ lue le 14/12/2026).

```
FXA_FIRM_DAY_START=17:00 America/New_York      # leur journée : 17 h-17 h à New York (23 h à Paris)
FXA_FIRM_INITIAL_BALANCE=25000
FXA_FIRM_CUT_DAY_PCT=2.5                       # tout fermer à 625 $ de perte sur leur journée (leur ligne : 750 $)
FXA_FIRM_CUT_TOTAL_PCT=4.5                     # tout fermer à 1 125 $ sous le plus haut solde (leur ligne : 1 250 $)
FXA_FIRM_RISK={"max_drawdown_pct": 2, "max_total_risk_pct": 2.3}   # imposés à chaque démarrage
```

* **Journée à leur heure** : arrêt du jour du Risk Engine, « −2 R réalisés » du mode actif et discipline du jour
  comptent de 17 h à 17 h (New York) ; la référence est le plus haut entre le solde et les fonds, comme chez eux.
* **Coupe-circuit** : comme la firme, il regarde le solde ET les fonds (positions ouvertes comprises). Ligne du jour
  touchée → positions de l'agent fermées, entrées bloquées jusqu'à leur journée suivante. Ligne totale (elle suit le
  plus haut solde, comme chez eux) touchée → positions fermées, arrêt jusqu'à vérification ; tant que le compte reste
  sous la ligne, l'arrêt revient même après `/reset`. Un retrait (versement de la firme) est détecté dans MT5 et remet
  la ligne totale au solde du moment, comme chez eux. Les positions manuelles ne sont jamais touchées.
* `/status` affiche la marge restante avant chaque ligne. Un compte = un MT5 = un agent (dossier, `.env` et base à part).
* **Mise en place** : `python scripts/setup.py mt5` avec les identifiants de la firme. MT5 classe ce compte en
  « RÉEL » : l'assistant demande votre accord (`FXA_ALLOW_LIVE_ACCOUNT=true`), écrit les lignes ci-dessus et propose
  de mettre l'ancienne base de côté (le nouveau compte repart de zéro). Jamais de `--test-order` sur ce compte.
  Pour seulement les protections : `python scripts/setup.py firm`.

## Démarrage

```bash
python -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env           # remplir (ou : python scripts/setup.py all)
.venv/bin/python scripts/run_agent.py
```

* **Application Web** : http://127.0.0.1:8000 (Accueil, Décisions, Historique, Risque, Réglages).
* **Telegram** : /status /positions /performance /pause /resume /reset (relance après un arrêt de sécurité, compte
  vérifié dans MT5) /auto /go (ordre de test) /stop /close /utilisateurs.
* **Simulation** : `FXA_BROKER=paper` après `scripts/download_data.py` (data/fx/*.parquet, non versionné).
* **Diagnostic (VPS)** : `scripts/diagnose.py` (dont la version qui tourne) · **Autopsie des trades** :
  `scripts/post_mortem.py` (agent épuré séparé de l'ancienne version).
* **Mise à jour (VPS)** : `deploy\windows\update.ps1` affiche la version avant/après ; le message Telegram
  « Agent démarré » donne aussi la version.

## Order flow (optionnel)

Le pont Quantower (`quantower_bridge/AgentBridgeStrategy.cs`) peut envoyer l'order flow des futures CME
(GC, NQ, 6E, 6S) à l'API — nécessite un abonnement de données CME temps réel dans Quantower.

## Dossiers

| Rôle | Dossier |
|---|---|
| Cerveau présent, gardien (+ lecture du marché), discipline | `forex_agent/brain/` |
| Fondamental simple (dollar, humeur) | `forex_agent/analysis/macro.py` |
| Recettes (5) | `forex_agent/strategies/` |
| Risk Engine indépendant | `forex_agent/risk/` |
| Exécution MT5 vérifiée / simulation | `forex_agent/execution/` |
| Boucle de l'agent | `forex_agent/agent/runtime.py` |
| API + PWA | `forex_agent/api/`, `forex_agent/web/` |
| Telegram | `forex_agent/notify/` |
| Tests (109) | `tests/` |

## Règles non négociables

* Aucune information future dans les features (`tests/test_analysis.py::test_no_lookahead`).
* Le Risk Engine ne fait confiance à aucun calcul du cerveau et peut tout refuser.
* Un compte réel n'est jamais tradé sans `FXA_ALLOW_LIVE_ACCOUNT=true`.
* Toute exécution est vérifiée auprès du broker avant d'être enregistrée ; la simulation est étiquetée.
* Les statistiques proviennent uniquement des trades enregistrés.
