# Liste d'idées

Idées mesurées ou discutées, **pas encore appliquées au robot**. Chaque idée a un numéro (I-001, I-002…) pour y
revenir quand on veut : il suffit de dire « on reprend I-001 ». Rien de cette liste n'est activé sans l'accord de
l'utilisateur.

| N° | Idée | Statut |
|---|---|---|
| I-001 | Robot concentré : or + argent en H4, sans petits gains ni devises | Mesurée le 18/12/2026, en attente de discussion |
| I-002 | Faire tourner le robot sur 3 comptes en même temps / ajouter une 3ᵉ session de marché | À discuter (reportée par l'utilisateur le 18/12/2026) |
| I-003 | Coupe-circuit de la firme : le robot s'arrête avant les limites de perte de la firme | Refusée le 18/12/2026 : l'utilisateur surveille lui-même les limites |
| I-004 | Revenir vite à 4 positions après des fermetures à la main (signaux qui vivent plus longtemps, ou reprise sur le même instrument) | À mesurer avant (demandée le 20/12/2026) |
| I-005 | Encaisser par morceaux (4 objectifs : un quart à +0,3 R puis stop au-dessus de l'entrée, un quart à 1 R, 2 R, 3 R) | Mesurée le 21-22/12/2026, mise de côté (retour à la version du 18/12) |
| I-006 | Protections : arrêt de la journée dès qu'elle est positive (et à −2 R), un seul pari par devise | Mesurée le 22/12/2026, mise de côté (retour à la version du 18/12) |
| I-007 | Stop serré juste sous le sommet dès +0,5 R (comme l'utilisateur sur l'USDJPY), avec pause de 3 h | Mesurée le 28/12/2026, mise de côté (« on reviendra après ») |
| I-008 | Cœur or/argent H1 à 3 R sans protection précoce, et « plan B » (cœur + reste du robot en petite taille) | Mesurée le 28/12/2026, mise de côté (« on reviendra après ») |
| I-009 | Fermer une position encore dans le rouge après 4 bougies (« si ça ne fait que descendre, on arrête ») | Mesurée le 28/12/2026, mise de côté puis **appliquée le même jour** dans `/securise` |

---

## I-001 — Robot concentré : or + argent en H4

**Demande (18/12/2026)** : « Challenge ce robot au maximum pour qu'il rapporte le plus de gains possible
(ne modifie rien jusqu'à ce qu'on en parle). »

**Ce qui a été mesuré** : toutes les idées du cerveau actuel rejouées sur 16 ans (OANDA 5 min, 2010-06 → 2026-11),
frais compris (spread habituel + commission, idées à plus de 10 % de frais refusées), puis simulation d'un compte avec
les règles d'organisation du robot (1 position par instrument, 10 positions au plus, 5 par famille, 4 paris au plus sur
une même devise, plus d'entrée dès que la journée atteint +3 R ou −2 R). 1 R = le risque d'un trade (≈ 300 € sur un
compte de 100 000 à 0,3 %). Sortie simulée : objectif de la famille, stop au prix d'entrée dès +0,5 R, sans gardien.

**Résultat : plus le trade est court, plus il perd.**

| Type de trade | Moyenne par trade | Années gagnantes | Par an (16 ans) | Par an depuis 2023-03 |
|---|---|---|---|---|
| Robot actuel (tout) | −0,06 R | 0 sur 17 | −113 R | −87 R |
| Petits gains 15 min, devises seules | −0,09 R | 0 sur 17 | −128 R | −124 R |
| Petits gains 15 min, or (par idée) | −0,08 R | 0 sur 17 | | |
| Devises en H1 + H4 seules | −0,04 R | 4 sur 17 | −20 R | −18 R |
| Métaux H1 + H4 | +0,03 R | 8 sur 17 | +4 R | +23 R |
| **Or + argent en H4 seulement** | **+0,13 R** | **14 sur 17** | **+7 R** | **+17 R** |
| **Or seul en H4** | **+0,16 R** | **13 sur 17** | **+5 R** | **+12,5 R** |
| Or en journalier seul | +0,36 R | 11 sur 17 | +3 R | +7 R |
| Or + argent en H4 + journalier | +0,13 R | 14 sur 17 | +8 R | +19 R |

- Petits gains : négatifs chaque année, à chaque heure de la journée, dans les deux sens ; même sans aucun frais ils
  ne gagnent pas (brut ≈ −0,02 R).
- Devises : aucune sortie testée (objectifs 1 à 6 R, stop suiveur, stop à l'entrée ou non) ni aucun filtre ne les rend
  positives sur les deux moitiés de l'historique (2010-18 et 2019-26).
- Or + argent en H4 : environ 1 trade par semaine ; 1 trade sur 5 est un vrai gagnant (+2,3 R en moyenne), la moitié
  finit à zéro, 3 sur 10 perdent ; pire série 13 pertes ; jusqu'à 62 mois sans nouveau sommet ; pire année −11 R,
  creux maximal 22 R, meilleure période de 12 mois +62 R. Or seul : pire année −3 R, creux maximal 12 R.

**Proposition (rien n'est fait)**
1. Arrêter les petits gains de 15 minutes (devises d'abord, or et argent aussi).
2. Arrêter les devises.
3. Garder l'or et l'argent en H4 ; ajouter l'or en journalier (≈ 9 trades par an ; demande de relever le plafond du
   stop de l'or pour ces trades, le risque en euros ne change pas).
4. Décider ensemble du risque par trade sur ces trades-là (à 1 % : +7 % par an en moyenne, pire année −11 %, creux
   maximal 22 % ; pour une société de financement, rester bas : la limite de perte totale est souvent de 10 %).

**Testé aussi, sans amélioration fiable** (règle fixée avant : mieux sur les deux moitiés de l'historique)
- Objectif plus lointain (6 R) ou stop suiveur seul sur les gros trades : mieux depuis 2019, pas avant.
- Filtres horaires, volatilité, ADX, RSI, achat seul / vente seule.
- 9 autres paires en H4 (AUDJPY, CADJPY, CHFJPY, GBPJPY, NZDJPY, EURAUD, EURCHF, EURGBP, NZDUSD) : ensemble ≈ 0.
  À surveiller seulement : les croisées du yen (AUDJPY, CHFJPY, GBPJPY) sont légèrement positives sur les deux moitiés,
  mais avec des frais supposés trop bas.
- Argent en journalier : bon par idée, ≈ 0 une fois limité à une position.

**Un filtre qui tient sur les deux moitiés** : pour les gros trades en H1, exiger que le contexte H4 soit aligné
(non aligné : or −0,19 / −0,13 R, argent −0,16 / −0,15 R, devises −0,06 / −0,06 R). Utile seulement si on garde le H1.

**Limites** : simulation simplifiée, sans le gardien (mesuré avant comme neutre en moyenne) ni la discipline ; NASDAQ
et QQQM non mesurés (pas de données) ; idées prises au prix de clôture de la bougie ; le passé ne garantit pas la suite.

**Pour refaire la mesure** : scripts dans `docs/idees/I-001_mesure/` (`idees.py` produit les idées et leurs résultats
par instrument, `compte.py` et `compte_journalier.py` simulent le compte, `petits_gains.py` et `filtres.py` font les
tableaux). Ils lisent des bougies OANDA 5 min (un dossier par instrument, fichiers parquet) et ne touchent pas au robot.

---

## I-002 — 3 comptes en même temps / 3ᵉ session de marché

**Question de l'utilisateur (18/12/2026)** : « Est-ce que le robot peut être activé dans 3 sessions différentes ? »
Reportée : « on en parlera après ».

Deux sens possibles :
- **3 comptes en même temps** (par exemple démo 100 000, démo 25 000, société de financement) : aujourd'hui non. Il
  faudrait 3 terminaux MT5, 3 dossiers et 3 bases, 3 robots Telegram, et adapter les scripts de déploiement (nom de la
  tâche « AgentIAForex », dossier `C:\AgentIAForex` et port 8000 sont fixes).
- **Une 3ᵉ session de marché** (petits gains pendant la session asiatique) : à mesurer avant ; vu I-001, les petits
  gains perdent à toutes les heures testées (07:00-20:30 UTC).

---

## I-003 — Coupe-circuit de la firme

**Contexte (18/12/2026)** : le robot du 11/12 (+ `/soir` + « gain devenu instable ») tourne sur le compte de la firme
(Funded Trader Markets, 25 000 $, équité ≈ 24 771 $ au redémarrage du 18/12 à 14:08 UTC). Le coupe-circuit de la firme
(commit 22a986d : journée comptée à l'heure de la firme, arrêt avant ses limites) a été retiré avec le retour au 11/12.

**Limites de la firme** (dites le 17/12) : −750 $ sur une journée, −1 250 $ au total depuis 25 000 $ (≈ 1 020 $ de marge
le 18/12). Le robot, lui, n'arrête ses nouvelles entrées qu'à −2 R de trades fermés dans la journée (≈ −150 $), et peut
avoir jusqu'à 10 positions ouvertes à ≈ 75 $ de risque chacune.

**Décision** : l'utilisateur ne veut pas le coupe-circuit, « je m'en charge des limites ». Pour le remettre : reprendre
22a986d (et ce qui en dépend) avec son accord.

---

## I-004 — Revenir vite à 4 positions après des fermetures à la main

**Demande (20/12/2026)** : « qu'il ne rouvre pas qu'une seule, qu'il reparte avec les 4 positions ».

**Déjà fait le 20/12** : une position fermée à la main ne bloque plus l'instrument (avant : 2 h de pause).

**Pourquoi il ne rouvre souvent qu'une position** : il n'ouvre que sur un signal encore valable. Un signal naît à la
clôture d'une bougie et vit 2 bougies (30 min en M15, 2 h en H1, 8 h en H4) ; il est refusé si le prix est déjà parti
de plus de 0,4 R. Au moment où l'utilisateur ferme, il reste en général un seul signal en attente (celui que la limite
de 4 paris sur une même devise bloquait). Autre frein : dès que la journée réalisée atteint +3 R (≈ 225 $ sur la firme à
0,3 %), plus aucune entrée jusqu'au lendemain ; fermer des gagnants à la main y amène plus vite.

**Pistes, à mesurer avant d'activer** (règle : ne pas faire baisser la moyenne par trade)
1. Signaux qui vivent plus longtemps (3 ou 4 bougies au lieu de 2), avec le même filtre « prix déjà parti ».
2. Reprise sur le même instrument après une fermeture à la main en gain, si le signal d'origine est toujours valable
   (tendance intacte, prix pas trop loin). Attention : fermer puis rouvrir au même endroit revient à garder la position
   en payant le spread une 2ᵉ fois.
3. Ne jamais ouvrir sans signal pour « remplir » : ce serait jouer au hasard.

---

## I-005 — Encaisser par morceaux (4 objectifs)

**Demande (21-22/12/2026)** : « il ne s'est pas arrêté au moment où c'était positif », « c'est à cause du grand TP
qu'on n'encaisse pas les petits gains ».

**Mesuré** (13 605 idées du robot, OANDA 5 min, 2023-03 → 2026-11, frais compris, sans gardien) :

| Sortie | Trades gagnants ou à zéro | Pertes pleines | Moyenne par trade |
|---|---|---|---|
| Actuelle (un objectif par famille) | 40 % | 29 % | −0,050 R |
| Fermer dès +0,05 R net (≈ +4 $) | 88 % | | −0,069 R |
| Fermer dès +0,2 R net (≈ +15 $) | 76 % | | −0,068 R |
| 4 objectifs 0,3 / 1 / 2 / 3 R + stop au-dessus de l'entrée après le 1er | 74 % | | −0,054 R |
| **4 objectifs sauf moyens/gros sur les métaux** | **72 %** | **22 %** | **−0,047 R** |

- Fermer tôt : un gain ≈ +15 $ contre une perte ≈ −70 $ ; il faudrait gagner > 82 % du temps, le marché donne ≈ 76 %.
- 4 objectifs : la seule façon mesurée d'encaisser les petits gains sans baisser la moyenne. Par année :
  2023 −0,061, 2024 −0,010, 2025 −0,032, 2026 −0,088 (actuel −0,063, +0,015, −0,040, −0,116).
- Mise en œuvre envisagée : une seule position par instrument, clôtures partielles dans MT5 (moins de morceaux sous
  0,04 lot), interrupteur `/objectifs on|off`.

## I-006 — Arrêt dès que la journée est positive, un seul pari par devise

**Demande (22/12/2026)** : le 22/12, les 3 pertes (or vendu, USDCAD acheté, GBPUSD vendu) étaient le même pari
« le dollar monte » ; l'utilisateur veut que le robot s'arrête quand c'est positif.

**Mesuré** (compte simulé avec les règles du robot, 11 instruments, frais compris, 1 R ≈ 75 $, sans gardien) :

| Depuis 2023-03 | $ par mois | Années gagnantes | Pire journée |
|---|---|---|---|
| Sans arrêt de journée, 4 paris par devise | −778 | 0/4 | −10 R |
| Arrêt dès +0,01 R réalisé et à −2 R | −316 | 0/4 | −5,5 R |
| Un seul pari par devise, arrêt à −2 R | −256 | 0/4 | −3,3 R |
| **Les deux** | **−158** | 0/4 | −3,4 R |

Sur 2010-2026 : −274 $/mois avec les deux (0 année gagnante sur 17). Les pertes sont divisées par 5 parce que le
robot trade 3 fois moins ; la moyenne par trade ne change presque pas (−0,056 → −0,044 R). Scripts :
`defi.py`, `defi2.py` (à partir de `pf_loss.py`, mêmes données que I-001).


## I-007 — Stop serré juste sous le sommet (comme l'utilisateur sur l'USDJPY du 28/12)

**Demande (28/12/2026)** : l'utilisateur a remonté lui-même le stop de l'USDJPY (+91 $, 94 % du sommet) ; « fais que
l'agent fasse ça ». Règle mesurée : dès +0,5 R, stop à 0,05 R sous le meilleur prix (jamais à moins de 2 spreads).

**Mesuré** (idées du robot, mode normal, M1 2023 → 2025/2026, 9 instruments, frais et spread compris, gardien simplifié) :

| Sur les mêmes trades | Moyenne par trade | Total |
|---|---|---|
| Robot actuel (gardien) | −0,058 R | −157 R |
| Stop serré dès +0,5 R | −0,049 R | −131 R |
| Sans protection précoce (stop et objectif fixes) | −0,016 R | −44 R |

En vrai (l'instrument se libère plus tôt, le robot reprend plus de trades) : −201 R ; avec 3 h de pause après une sortie
en gain par le stop serré : −110 R, 55 % de gagnants, mieux chaque année (2023 de peu). Reste négatif. Script `stop_serre.py`.

## I-008 — Cœur or/argent H1 à 3 R et « plan B »

**Défi (28/12/2026)** : « rendre ce robot gagnant avec beaucoup de positions ». Protocole fixé avant : choix sur
2023-2024, vérification sur 2025+. Garder « tout ce qui gagnait en 2023-2024 » donne −0,057 R/trade en 2025+ (rejeté).

Seule partie positive chaque année : les recettes de tendance H1 sur l'or et l'argent, objectif 3 R, sans protection
précoce : +0,48 / +0,34 / +0,42 R par trade (2023 / 2024 / 2025), ≈ 6 trades par mois (0,3/jour), 35 % de gagnants,
pire série 9 pertes (−9 R), 19 mois gagnants sur 28. Jusqu'à 3 positions à la fois : 0,8/jour à +0,33 R ; toutes les
idées : 1,2/jour à +0,31 R (pire baisse −40 R). Devises H1 à 3 R : −0,07 R/trade.

« Plan B » proposé : ce cœur à 0,25 % + le reste du robot à 0,1 % avec I-007 → ≈ 4 positions/jour, ≈ +55 $/mois
(estimation). Refusé pour l'instant (« pas or et argent seuls », gains jugés trop faibles). Scripts `cells.py`, `choose.py`.

## I-009 — Fermer une position restée dans le rouge

**Demande (28/12/2026)** : « si ça reste dans le négatif longtemps, la plus petite perte » ; puis « au début on laisse, mais
si ça ne fait que descendre on arrête ». Mise de côté le même jour par l'utilisateur (« je sais pas, ici ça remonte
après ») : seul le gain sécurisé dès le premier gain (`/securise`) a été gardé.

**Mesuré** (avec `/securise`, idées du robot, mode normal, M1 2023 → 2025/26, 9 instruments, frais compris) : toujours
dans le rouge après N bougies de son unité de temps → sortie au cours.

| | Gagnants | Pertes pleines | Perte moyenne | Moyenne par trade |
|---|---|---|---|---|
| `/securise` seul | 80 % | 13 % | −0,70 R | −0,054 R |
| + sortie après 2 bougies | 69 % | 5 % | −0,40 R | −0,052 R |
| + sortie après 4 bougies | 74 % | 8 % | −0,51 R | −0,053 R |
| + sortie après 8 bougies | 78 % | 11 % | −0,64 R | −0,056 R |

Moins de grosses pertes, presque pas de changement de la moyenne. **Appliquée le 28/12 au soir** (4 bougies, dans
`/securise`) à la demande de l'utilisateur : « elle fluctue de −7 à −1, puis tombe encore plus bas ; je ne l'ai jamais vue
remonter si elle reste longtemps dans le négatif ».
Script `stop_neg.py`.
