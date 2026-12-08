# Agent IA Forex — épuré, automatique, orienté gains

Agent de trading qui analyse le **présent** (technique + fondamental simple), ouvre seul ses positions avec
SL/TP, les surveille en continu et **adapte le stop et l'objectif en plein trade** pour protéger les gains.
Pas d'apprentissage historique : le compte démo est le juge. Suivi via Telegram et une application Web (PWA).

> ⚠️ Le trading comporte un risque de perte en capital. Utilisez d'abord un compte **démo**.

**Philosophie : dynamique et réactif.** L'agent réagit à chaque bougie et à chaque mouvement de prix. Souple sur la manière (lecture du marché, choix des trades, SL/TP ajustés en
plein trade), rigide sur le risque (risque max, stop toujours posé et jamais élargi). L'agent s'adapte au marché
présent, pas à ses derniers résultats ; chaque adaptation est mesurée avant d'être activée.

## Comment il décide

1. **Surveille** 5 instruments — or (XAUUSD), NASDAQ (NAS100), EURUSD, EURJPY, USDCHF — en M15/H1/H4,
   à chaque bougie clôturée (boucle de 20 s). Un ancien `FXA_SYMBOLS` plus large dans `.env` est ignoré (signalé au
   démarrage). Un instrument fermé au trading par le broker (MT5 « Trade : Disabled », code 10017) est lu pour le
   fondamental mais jamais tradé.
2. **5 recettes** proposent des idées complètes (sens, entrée, SL, TP) : repli de tendance, momentum,
   cassure + stop suiveur, tendance longue, cassure de session.
3. Chaque idée entre dans une **famille d'intention** :
   * **Petit gain** (objectif 1 R) — or pendant Londres+New York, NASDAQ à l'ouverture américaine ;
   * **Gain moyen** (objectif 2 R) — tendance et momentum en H1/H4 ;
   * **Gros gain** (objectif 3 R puis stop suiveur) — cassures de tendance.
4. Le **présent tranche** : frais ≤ 10 % du risque, spread normal, prix pas déjà parti (jamais d'achat au
   sommet d'une bougie géante : une cassure qui clôture à plus d'1 ATR au-delà du niveau cassé est refusée), pas d'entrée
   22-23 h UTC (rollover) ni autour d'une grosse annonce, fondamental (dollar fort/faible, humeur
   risque/refuge) pas à contre-courant.
5. **Organisation** : les 5 instruments ont la même importance (la meilleure idée passe en premier),
   1 position par instrument, au plus 2 paris sur une même devise, quotas par famille (2 petits / 2 moyens / 1 gros).
   En **mode actif** (voir plus bas) : jusqu'à 3 positions par instrument, 5 sur l'or en renfort.
6. Le **Risk Engine indépendant** recalcule tout et peut refuser : risque ≤ 0,5 % par trade, pertes
   limitées à 3 %/jour et 6 %/semaine, drawdown 10 %, stops plafonnés (or ≤ 40 $, NASDAQ ≤ 400 points).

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
* jusqu'à **3 positions par instrument** : un petit, un moyen et un gros gain, toujours dans le même sens
  (jamais d'empilement sur une position manuelle ; quotas de 3 par famille ; au plus 8 positions) ;
* des **mises plus petites** : environ 0,3 % du compte par trade, le plafond de risque total (2,5 %) ne bouge pas ;
* **renfort sur l'or** (là où l'on vise les plus gros gains) : quand toutes les positions or ouvertes sont
  protégées (stop au-delà du prix d'entrée, message « 🔒 »), un nouveau gros ou moyen gain peut s'ajouter dans le même
  sens, même si cette famille est déjà ouverte, jusqu'à **5 positions sur l'or** ; le risque ajouté est seulement celui
  de la nouvelle position, puisque les autres ne peuvent plus perdre (Telegram et Décisions affichent « Renfort ») ;
* **savoir s'arrêter** : dès que le résultat réalisé de la journée atteint +1 R ou −2 R (1 R ≈ 0,3 % du compte),
  plus de nouvelle position jusqu'au lendemain (message Telegram) ; les positions ouvertes restent gérées par le gardien ;
* **jugé avec des conditions fixées à l'avance** : après 40 trades, ou 3 semaines avec au moins 10 trades, si la
  moyenne par trade est négative, retour automatique aux réglages normaux (message Telegram) ; sinon il est gardé.

Suivi : `/status` sur Telegram, page Décisions de l'application, `diagnose.py` (section 1), `post_mortem.py` (par mode).
Pour revenir tout de suite aux réglages normaux : `FXA_ACTIVE_MODE=false` dans `.env`, puis redémarrer l'agent.

## Démarrage

```bash
python -m venv .venv && .venv/bin/pip install -e .
cp .env.example .env           # remplir (ou : python scripts/setup.py all)
.venv/bin/python scripts/run_agent.py
```

* **Application Web** : http://127.0.0.1:8000 (Accueil, Décisions, Historique, Risque, Réglages).
* **Telegram** : /status /positions /performance /pause /resume /auto /go (ordre de test) /stop /close /utilisateurs.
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
