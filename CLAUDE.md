# Agent IA Forex (épuré) — guide pour Claude Code

## L'agent en une phrase
Il analyse le **présent** (technique + fondamental simple), ouvre seul des positions avec SL/TP dans
3 familles d'intention (petit 1 R, moyen 2 R, gros 3 R + stop suiveur), puis le **gardien** adapte le SL/TP
en plein trade pour protéger les gains ; la **discipline** apprend du dernier trade ; le **Risk Engine**,
indépendant, peut tout refuser. Aucun apprentissage historique.

## Philosophie (règle d'or voulue par l'utilisateur)
**Dynamique et réactif, pas rigide : c'est ce qui fait un agent et non un robot.** Il réagit à chaque bougie
clôturée et à chaque mouvement de prix (boucle 20 s), en entrée comme en plein trade. Concrètement :
- **Souple sur la manière, rigide sur le risque.** L'agent s'adapte en permanence (choix de la recette et de la
  famille, refus quand c'est trop cher / trop tard / bougie géante, SL/TP qui suivent le marché en plein trade,
  volatilité, fondamental, leçon du dernier trade). Ne bougent jamais : risque max par trade, stop toujours posé,
  stop jamais élargi, Risk Engine indépendant.
- **S'adapter au marché présent, pas aux derniers résultats** : réagir à ce que montrent les bougies clôturées,
  jamais « se venger » ni changer de règle après une perte isolée.
- **Toute adaptation se mesure** avant d'être activée (test chiffré, conditions fixées à l'avance), puis le compte
  démo juge. Une règle qui ne rapporte pas est retirée : la garder par principe serait de la rigidité.
  Mesuré (2023-2025, or M15) : le gardien réactif fait gagner plus souvent les petits gains (46 % → 54 %) sans
  changer leur moyenne (−0,05 R) ; attendre le retour au niveau cassé fait pire (−0,10 R). La réactivité gère le
  trade, elle ne crée pas l'avantage : celui-ci vient de la recette d'entrée. Petits gains gardés sur décision
  de l'utilisateur ; le compte démo juge.

## Commandes
- Tests : `.venv/bin/python -m pytest -q`
- Agent + API + PWA : `.venv/bin/python scripts/run_agent.py` (config via `.env`, voir `.env.example`)
- Simulation : `FXA_BROKER=paper .venv/bin/python scripts/run_agent.py` (données `scripts/download_data.py`)
- Diagnostic en direct (VPS : pourquoi il passe ou non des ordres) : `.venv/bin/python scripts/diagnose.py`
- Autopsie des trades réels : `.venv/bin/python scripts/post_mortem.py`
- Vérification MT5 : `.venv/bin/python scripts/mt5_check.py`
- Version qui tourne : message Telegram « Agent démarré, version … », `diagnose.py` (installée vs en marche),
  `deploy\windows\update.ps1` (avant → après). Toujours vérifier que le VPS a bien la dernière version avant
  de juger un réglage.

## Architecture (fichiers clés)
- `forex_agent/brain/present.py` — cerveau « présent » : familles, fenêtres de session (or et argent Londres+NY,
  NASDAQ/QQQM ouverture US), filtres (frais ≤ 10 % du risque, spread, prix déjà parti, rollover 22-23 h UTC),
  1 position par instrument, jamais deux (choix de l'utilisateur, aussi en mode actif ; NAS100 et QQQM = un seul
  marché, `symbols.underlying`), max 2 instruments qui parient sur une même devise (4 en mode actif) ; tous les
  instruments ont la même importance au classement. QQQM (action, `INTRADAY_ONLY`) : petits gains M15 seulement,
  clôturés en fin de fenêtre par le gardien, jamais gardés la nuit (saut de prix à l'ouverture).
- `forex_agent/brain/guardian.py` — SL/TP adaptatifs en plein trade, pilotés par le marché ET le gain :
  sortie si le dernier creux/sommet est cassé franchement ; stop resserré derrière une grosse bougie contraire ;
  escalier sous les nouveaux creux ; peur réglée par la volatilité (calme/nerveux) et le fondamental ;
  TP repoussé si ça accélère, rapproché si ça faiblit, placé devant un obstacle ; stagnation → risque ÷2 puis
  sortie ; signal inverse du cerveau → encaisse ou risque ÷2 ; +0,5 R → plus de perte (Telegram « 🔒 protégée ») ;
  **gain devenu instable** (demandé par l'utilisateur le 17/12 : « si c'est instable, avant qu'il aille dans le rouge, monte
  le SL dans le positif ») : trade déjà à ≥ +0,2 R puis bougie clôturée contre lui d'au moins 0,25 R → stop à l'entrée
  + 0,05 R, ou sortie s'il est déjà retombé près de l'entrée. Mesuré (2023-03 → 2025-07, 8 instruments, 6 000 idées,
  M15) : pertes pleines 32 % → 20 %, moyenne −0,054 → −0,058 R (quasi identique ; or +0,027 → +0,015) : moins de grosses
  pertes, pas plus de gains ; gardé sur décision de l'utilisateur, le compte juge ; garde ≥ 50 % du sommet ;
  petits gains clôturés en fin de session ; pas de petits/moyens trades le week-end. Stop jamais élargi.
  **`/securise on|off`** (demandé par l'utilisateur le 28/12 : « on sécurise dès que c'est en positif, même 2 $ ; si ça
  monte tant mieux, si ça redescend on a sécurisé les 1 ou 2 $ » ; allumé par défaut, PIN, clé `runtime.secure`,
  `/api/control/secure_on|secure_off`) puis « sécurise dès le zéro, pour ne pas avoir de perte » (objectif : la survie du
  compte de la firme) : stop au prix d'entrée + la commission de la position + 0,01 R (≈ 1 $), posé dès que le prix est
  à 2 spreads au-dessus (« 🔒 protégée ») ; stop refusé par le courtier → réessayé quand le prix s'est encore
  éloigné. `/securise off` = gardien du 18/12. Mesuré (idées du robot, mode normal, M1 2023 → 2025/26, 9 instruments,
  frais compris, gardien simplifié, verrou mesuré à +0,02 R net) : gagnants 50 % → 80 %, pertes pleines 23 % → 13 %, mais gain moyen +0,50 → +0,11 R ;
  moyenne −0,059 → −0,054 R/trade ; l'instrument se libère plus tôt (≈ 6 trades/jour au lieu de 3,6) donc total plus
  négatif (−172 → −258 R). Activé sur décision de l'utilisateur, le compte juge. Puis I-009 remise le même jour à sa
  demande (« je ne l'ai jamais vue remonter si elle reste longtemps dans le négatif ») : toujours dans le rouge après
  4 bougies de son unité de temps (vérifié une seule fois) → sortie au cours. Mesuré avec le verrou : gagnants 74 %,
  pertes pleines 8 %, perte moyenne −0,70 → −0,51 R, moyenne −0,053 R/trade (voir `docs/IDEES.md` I-009).
  **Panier protégé** (choix de l'utilisateur le 10/12, à la place de « fermer 4 positions dès +15 $ chacune », qui
  aurait coupé les gros gains à ~0,1 R) : ≥ 4 positions en gain ensemble et gain total ≥ +1 R (risque moyen) → le panier
  garde ≥ 50 % de son meilleur gain total, sinon tout le panier est fermé (résultat réel des membres déjà fermés
  compté ; état dans la clé `basket`). Non mesuré sur l'historique : le démo juge.
- `forex_agent/brain/market_read.py` — lecture du marché pour une position (bougies clôturées uniquement) :
  pivots confirmés, cassure franche/timide, grosse bougie, volatilité vs entrée, momentum, obstacles S/R.
- `forex_agent/brain/active.py` — **mode actif** (essai sur le démo voulu par l'utilisateur, `FXA_ACTIVE_MODE`, vrai
  par défaut) : plusieurs positions à la fois, **chacune sur un instrument différent, jamais deux fois le même**
  (l'utilisateur a refusé l'empilement et le renfort sur l'or ; le Risk Engine refuse aussi, quel que soit le sens,
  `max_per_symbol` = 1 non réglable), ~0,3 % par trade (0,6 × le max, plafond 2,5 % inchangé), plus de nouvelle
  entrée dès que la journée réalisée atteint +3 R (choix de l'utilisateur le 8/12) ou −2 R.
  **Essai libéré 7 jours** (demandé le 10/12 : « agent trop restreint ») : petits gains M15 aussi sur les devises
  (07:00-16:30 UTC, filtre des frais inchangé), quotas de 5 par famille, 4 paris au plus sur une même devise, score
  minimal 50 (55 en normal), prix déjà parti accepté jusqu'à 0,4 R (0,25 R), 3 entrées par cycle (2), discipline
  plus courte (pause 20 min après une perte, stratégie stoppée après 3 pertes du jour). Le mode normal garde ses
  réglages. Jugé avec des conditions fixées avant : au bout de 7 jours avec ≥ 10 trades ; moyenne < 0 → retour
  automatique au mode normal (état dans la clé `active_mode` de la base, trades marqués `analysis.mode`). Règles changées (`ActiveConfig.rules`) →
  l'essai repart de zéro, seuls les trades ouverts depuis comptent. Mesuré (2023-2025, sans gardien) : empiler 3
  familles sur un instrument faisait mieux (−52 R contre −87 R ; sans les petits +24 R contre +0 R) car un petit gain
  or occupe la place de l'or et bloque un gros gain ; choix de l'utilisateur gardé, le démo juge.
- `forex_agent/brain/discipline.py` — leçon du dernier trade : perte → pause 45 min + taille ÷2 ;
  2 pertes de suite d'une stratégie → stop jusqu'au lendemain (mode actif : 20 min et 3 pertes, `_apply_mode`) ; clôture manuelle → rien n'est bloqué (choix de l'utilisateur le 20/12, remis le 22/12 ; avant : pause 2 h) ;
  journée à ±1,5 % → tailles ÷2. Appliquée dès le cycle où le stop est touché (clôtures enregistrées avant la
  discipline ; clôture pas encore visible chez le broker → aucune entrée sur l'instrument).
- `forex_agent/analysis/macro.py` — fondamental simple : force du dollar, humeur risque/refuge.
- `forex_agent/strategies/library.py` — 5 recettes : trend_pullback, momentum, trend_trail,
  trend_breakout, session_breakout (petits gains). Les 3 cassures refusent une entrée à plus d'1 ATR au-delà du
  niveau cassé (`chased`, pas d'achat au sommet d'une bougie géante — `tests/test_entry_rules.py`, vraies bougies or du 7/12).
- `forex_agent/agent/runtime.py` — boucle 20 s ; marché fermé chez le broker (code 10018, jour férié US pour QQQM)
  → plus d'essai ni de message sur cet instrument jusqu'au lendemain. Équité qui saute de > 10 % en un cycle →
  aucune entrée ni ordre dimensionné dessus tant qu'elle n'est pas confirmée ~5 min ; confirmée, elle compte (une vraie
  chute déclenche l'arrêt de sécurité). Autre login dans le terminal → jamais lu, reconnexion. Bouton « Algo Trading » de MT5 coupé (code 10027, souvent après un changement de
  compte) → un seul message Telegram, aucun ordre tenté, les idées restent en attente et sont prises dès sa
  réactivation si elles sont encore valables (avant le 10/12 : chaque idée était annoncée, refusée puis perdue). Après un arrêt de
  sécurité : `/reset` sur Telegram (ou bouton de l'application), seulement après vérification du compte dans MT5.
  Vu le 10/12 : compte démo réellement tombé à ~70 € par des tests extérieurs sur le même compte → l'arrêt de sécurité
  a eu raison. Le compte MT5 de l'agent est réservé à l'agent (tests manuels ou autres robots : un autre compte). `forex_agent/risk/engine.py` — gardien du
  risque : 10 positions au plus, ordre ≤ 50 % de la marge libre (`order_calc_margin` MT5), même marché refusé.
- **Retour au 11/12 (décision de l'utilisateur le 17/12)** : le code est exactement celui de 077ead9, la version que
  l'utilisateur a validée le 11/12 (« il est top l'agent… laissons-le comme ça, ne touchons à rien »). Il la teste sur un
  nouveau compte démo de 25 000 pour savoir si les pertes chez la firme (Funded Trader Markets, 16-17/12 : 19 trades,
  −219,56 $, dont 17 sur des devises pour −214,57 $) venaient de la taille du compte, du robot ou des journées.
  Tout ce qui a été fait après (commits 22a986d → 36c41e1 : coupe-circuit de la firme, clôtures du gardien reconnues,
  spread habituel lu sur les ticks du broker, clôtures de l'utilisateur hors des pertes de la recette, « gain devenu
  instable », diagnostic par instrument, interrupteur `/metaux`) reste dans l'historique git : ne rien remettre sans son
  accord. Mesuré le 17/12 (OANDA 5 min, 2023-03 → 2026-11, frais compris, chaque idée prise, sans gardien) : devises
  −0,06 R/idée (négatives chaque année), or +0,04 R, argent +0,05 R (métaux ≈ 0 ou négatifs en 2023-2024, positifs
  en 2025-2026).
  **Ajouts depuis (sur décision de l'utilisateur), `/soir on|off`** (Telegram, PIN ; `/api/control/evening_on|evening_off` ; allumé par défaut, état
  dans la clé `runtime`) : le 17/12 au soir le robot n'a vu aucune idée et l'utilisateur a choisi « débloque-le quand
  même ». Petits gains de l'or, de l'argent et des devises jusqu'à 20:30 UTC (≈ 21 h 30 Paris) au lieu de 16:30
  (`present.EVENING_END`, `in_window(..., evening)` dans le cerveau et le gardien ; NASDAQ/QQQM inchangés).
  `/soir off` = exactement 077ead9. Mesuré avant (mode actif, OANDA 2023-03 → 2026-11, frais habituels, sans gardien) :
  la note minimale ne bloque rien (toutes les idées des recettes ont ≥ 55, seuil 50) ; le soir ajoute +1,5 idée/jour à
  −0,068 R (métaux −0,052, devises −0,078) contre −0,038 R pour les idées déjà prises : ne passe pas la règle fixée
  avant (ne pas faire baisser la moyenne), activé sur décision de l'utilisateur ; le vrai spread du soir est plus large
  (le filtre des frais en refusera une partie). Le démo juge.
  **Puis, le 18/12, « gain devenu instable » remis seul** (e22f223, voir le gardien ci-dessus) : sur le compte de 100 000,
  journée à −0,27 % où les positions ont atteint +312 € puis sont revenues à ≈ 0 ; l'utilisateur a choisi « Ajouter la
  protection » après l'explication (moins de pertes pleines, pas plus de gains en moyenne). Rien d'autre de 22a986d →
  36c41e1 n'est remis.
  **Le 18/12 (≈ 14:08 UTC), le robot est passé sur le compte de la firme** (FTM 25 000 $, base neuve) : choix de
  l'utilisateur, qui surveille lui-même les limites de la firme (−750 $/jour, −1 250 $ au total) et a refusé le
  coupe-circuit (`docs/IDEES.md` I-003).
  **Le 21/12, les deux réglages propres au serveur de la firme remis** (b397df9 + 5969521, demandé par l'utilisateur :
  « version du 11/12 avec la correction du 17 ») : (1) spread habituel lu chez le broker (médiane achat-vente des ticks
  des 6 dernières heures, bougies M15 à défaut, jamais sous la valeur du code) : l'argent de la firme passait pour
  « spread anormalement large » et attendait ; un refus du Risk Engine pour le seul spread laisse l'idée en attente ;
  (2) clôture exécutée mais encore visible (10009/10010, « Clôture partielle ») : `mt5_broker.close` attend jusqu'à 2 s
  et la clôture reste marquée « gardien » (le 21/12, la perte USDCHF du gardien n'était pas comptée par la discipline).
  Aucune règle de stratégie ne change. Le reste de 22a986d → 36c41e1 n'est pas remis.
  **Retour à la version du 18/12 (décision de l'utilisateur le 22/12, « repars à la version du 18 »)** : le code est
  celui d'ea0979d (18/12 : 077ead9 + `/soir` + « gain devenu instable ») plus les deux réglages de la firme ci-dessus
  (b65076c) et, à sa demande le même jour, 5a23116 (une position fermée à la main ne bloque plus l'instrument). Retirés : plus
  d'arrêt de journée à +3 R (1ed0d02) ni à −2 R (b2e8c6e) → les deux arrêts reviennent, reprise d'une position fermée à
  la main en gain `/reprise` (65ba76c, 28cceca). Ils restent dans l'historique git : ne rien remettre sans son accord.
  Contexte : compte de la firme à −475,85 $ depuis le dépôt (22/12 matin). Idées mesurées ce jour-là et mises de côté :
  `docs/IDEES.md` I-005 (encaissement par morceaux) et I-006 (arrêt dès que la journée est positive, un pari par devise).
  **Le 28/12, `/securise` ajouté** (voir le gardien ci-dessus) sur la version du 18/12 ; défis du même jour mis de côté :
  I-007 (stop serré sous le sommet) et I-008 (cœur or/argent H1 à 3 R, « plan B ») ; I-009 (sortie d'un trade resté
  dans le rouge) mise de côté puis remise le même jour dans `/securise`. Programme de la firme : Instant Standard
  (3 %/jour depuis le plus haut solde ou équité du début de journée, 5 % au total suiveur sur le plus haut solde des
  positions fermées, sans limite de positions ni de lots, d'après le site le 28/12).
- Instruments (11, choix de l'utilisateur le 8/12/2026 pour avoir plus de positions dans la journée) : XAUUSD,
  XAGUSD, NAS100, QQQM, EURUSD, EURJPY, USDCHF, GBPUSD, USDJPY, AUDUSD, USDCAD (`forex_agent/config.py`, tous suivis
  par `main.effective_symbols` même si un ancien `.env` en liste moins). Instrument fermé au trading par le broker →
  `runtime.no_trade` (lu pour le fondamental, plus aucune idée ; c'est le cas de NAS100 sur MetaQuotes-Demo, d'où
  QQQM). Mesuré avant ce choix (2023-03 → 2025-07, frais compris, une position à la fois) : AUDUSD −35 R,
  USDCAD −23 R, USDJPY −16 R, GBPUSD +7 R (≈ 0) ; argent/platine/palladium (H4, 10 ans) ne passent pas le test fixé
  d'avance. Ajoutés quand même sur décision de l'utilisateur (plus d'occasions, mises de 0,3 %) : le démo juge, retour
  automatique au mode normal si la moyenne est négative. Seuls les gros gains sur l'or ont un vrai avantage mesuré
  (+0,18 R/trade, positifs 2023-24 et 2025).

## Liste d'idées
`docs/IDEES.md` : idées mesurées ou discutées mais **pas appliquées**, chacune avec un numéro (I-001…). L'utilisateur
peut dire « on reprend I-001 ». Y ajouter chaque nouvelle idée mise de côté ; ne rien activer sans son accord.
I-001 (18/12) : sur 16 ans, petits gains et devises négatifs chaque année, seuls l'or et l'argent en H4 gagnent.

## Règles du projet (ne pas déroger)
- Aucune information future dans les features : pivots confirmés, HTF alignés sur leur clôture
  (`tests/test_analysis.py::test_no_lookahead` doit rester vert).
- Le Risk Engine (`forex_agent/risk/engine.py`) reste indépendant du cerveau et peut refuser tout ordre.
- Pas d'apprentissage historique : le cerveau ne décide qu'avec le présent ; le compte démo est le juge
  (période d'essai avant tout changement de réglages).
- Un compte réel n'est jamais tradé sans `FXA_ALLOW_LIVE_ACCOUNT=true` (refus dans le broker MT5).
- Toute exécution est vérifiée auprès du broker avant d'être enregistrée ; la simulation est toujours étiquetée.
- Les statistiques affichées proviennent uniquement des trades enregistrés.
- Les positions externes (ordres manuels MT5) sont suivies mais jamais modifiées par l'agent.
- Le gardien n'élargit jamais un stop et ne le fait jamais redescendre ; il ne lit que des bougies clôturées
  (`tests/test_guardian_market.py::test_market_read_uses_only_closed_bars`).
- SL/TP réalistes : TP 1-3 R selon la famille ; stops plafonnés (or ≤ 80 $, NASDAQ ≤ 800 points,
  argent ≤ 2,20 $, QQQM ≤ 8 $, devises ≤ 100-200 pips ; relevés le 10/12/2026 par choix de l'utilisateur car
  l'ATR H4 de l'or vaut ≈ 38 $ et bloquait les gros gains ; le risque en euros ne change pas, le lot diminue) ;
  distances affichées comme dans MT5 ($ pour métaux/indices/actions, pips pour devises).
