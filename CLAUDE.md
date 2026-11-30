# Agent IA Forex — guide pour Claude Code

## Commandes
- Tests : `.venv/bin/python -m pytest -q`
- Données réelles : `.venv/bin/python scripts/download_data.py` (data/fx/*.parquet, non versionné)
- Apprentissage offline : `.venv/bin/python scripts/train.py [--trials 15] [--version vX]`
- Opportunity Hunter (M5/M15/H1, classement global + timing) : `.venv/bin/python scripts/train_hunter.py --version vX-hunter`
- Recherche tendance H4/D1 (VPS, 14 ans MT5, protocole pré-enregistré) : `.venv/bin/python scripts/research_trend.py`
- Forward test (VPS, MT5) : `.venv/bin/python scripts/forward_test.py --version vX`
- Agent + API + PWA : `.venv/bin/python scripts/run_agent.py` (config via `.env`, voir `.env.example`)
- Simulation : `FXA_BROKER=paper FXA_ALLOW_UNVALIDATED_MODEL=true ...`
- Research Lab : `.venv/bin/python research_lab/lab.py all` puis `research_lab/test_components.py`
- Preuve de démo : `.venv/bin/python scripts/demo_report.py [--verify-mt5]`
- Socle historique du cerveau adaptatif : `.venv/bin/python scripts/build_prior.py` (models/prior)
- Étude du cerveau (walk-forward, apprentissage en ligne) : `.venv/bin/python scripts/profile_study.py`
- Diagnostic en direct (VPS : pourquoi l'agent passe ou non des ordres) : `.venv/bin/python scripts/diagnose.py`
- Autopsie des trades réels (+ rejeu inversé sur MT5) : `.venv/bin/python scripts/post_mortem.py`

## Règles du projet (ne pas déroger)
- Aucune information future dans les features : pivots confirmés, HTF alignés sur leur clôture
  (`tests/test_analysis.py::test_no_lookahead` doit rester vert).
- Le Risk Engine (`forex_agent/risk/engine.py`) reste indépendant du cerveau et peut refuser tout ordre.
- Jamais d'optimisation ni de choix de seuils sur la période OOS ; une version n'est activée que via
  `learning/registry.gate` (PF OOS ≥ 1.1, espérance > 0, ≥ 30 trades, DD ≤ 15 %).
- Un modèle non validé ne doit jamais trader un compte réel (`main.py` le refuse).
- Toute exécution est vérifiée auprès du broker avant d'être enregistrée ; la simulation est toujours étiquetée.
- Les statistiques affichées proviennent uniquement des trades enregistrés.

## Skills du projet
`.claude/skills/` : strategy-workflow (validation, walk-forward, Optuna), ml-pipeline (anti-leakage,
méta-labeling), research-documentation (documentation, recherche).
