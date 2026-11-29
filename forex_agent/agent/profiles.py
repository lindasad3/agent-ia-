"""Profils de trading commutables (application, Telegram) : ce que l'agent accepte de trader et avec quel risque.

Les valeurs du profil « opportunités » viennent de scripts/profile_study.py (walk-forward 2023-2025) ; voir
reports/profiles/REPORT.md. Un profil marqué demo_only est refusé sur un compte réel. Indépendamment des profils,
main.py refuse tout compte réel tant qu'aucune version du modèle n'est validée (règle du projet).
"""
from __future__ import annotations

PROFILES: dict[str, dict] = {
    "prudent": {
        "label": "Prudent",
        "description": ("Ne trade que les stratégies@unités de temps rentables après coûts sur l'historique (aujourd'hui "
                        "trend_trail et momentum en H1), si l'espérance nette atteint +0,05 R, et entre dès la détection "
                        "(l'attente d'un repli ou d'une confirmation dégradait les résultats). Étude 2024-2025 : "
                        "0,9 ordre par jour, 50 % de gagnants, PF 1,19."),
        "hunter": {"use_timing": False},
        "risk": {},
        "demo_only": False,
    },
    "actif": {
        "label": "Actif",
        "description": ("Toutes les stratégies M5/M15/H1, sans filtre d'historique, mais seulement si spread + commission "
                        "coûtent au plus 5 % du risque du trade (sinon les frais mangent le gain). Entrée immédiate, "
                        "risque 0,5 % par ordre, 6 positions max. Étude 2024-2025 : ~5 ordres par jour, 46 % de "
                        "gagnants, PF 0,99 — à peu près à l'équilibre avant frais imprévus."),
        "hunter": {"require_edge": False, "min_score": 0.0, "max_new_per_round": 3, "use_timing": False,
                   "max_cost_r": 0.05},
        "risk": {"risk_per_trade_pct": 0.5, "max_open_positions": 6, "max_total_risk_pct": 3.0, "min_score": 0.0},
        "demo_only": False,
    },
    "opportunites": {
        "label": "Machine à opportunités",
        "description": ("Toutes les stratégies M5/M15/H1, sans filtre d'historique, frais jusqu'à 10 % du risque. Entrée "
                        "immédiate, risque 0,5 % par ordre, 6 positions max. Étude 2024-2025 : ~10 ordres par jour, "
                        "44 % de gagnants, PF 0,91 — perdant sur l'historique."),
        "hunter": {"require_edge": False, "min_score": 0.0, "max_new_per_round": 3, "use_timing": False,
                   "max_cost_r": 0.10},
        "risk": {"risk_per_trade_pct": 0.5, "max_open_positions": 6, "max_total_risk_pct": 3.0, "min_score": 0.0},
        "demo_only": False,  # choix du propriétaire (29/11/2026) : autorisé aussi sur compte réel
    },
}


def get(name: str) -> dict | None:
    return PROFILES.get(name)


def public() -> list[dict]:
    return [{"name": k, "label": v["label"], "description": v["description"], "demo_only": v["demo_only"],
             "hunter": v["hunter"], "risk": v["risk"]} for k, v in PROFILES.items()]
