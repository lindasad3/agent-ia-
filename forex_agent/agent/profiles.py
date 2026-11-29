"""Profils de trading commutables (application, Telegram) : ce que l'agent accepte de trader et avec quel risque.

Les valeurs du profil « opportunités » viennent de scripts/profile_study.py (walk-forward 2023-2025) ; voir
reports/profiles/REPORT.md. Un profil marqué demo_only est refusé sur un compte réel.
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
    "opportunites": {
        "label": "Machine à opportunités",
        "description": ("Prend toute opportunité M5/M15/H1 visant au moins 2 fois son risque (ou à stop suiveur) dès sa "
                        "détection, sans filtre d'historique : ~14 ordres par jour, risque 0,5 % par ordre, 6 positions "
                        "max. Étude 2024-2025 : 38 % de gagnants, gain moyen 1,13 R contre perte moyenne 0,94 R, PF 0,75 "
                        "— perdant. Pour observer la machine en démo, pas pour gagner. Compte démo uniquement."),
        "hunter": {"require_edge": False, "min_payoff_rr": 2.0, "min_score": 0.0, "max_new_per_round": 3,
                   "use_timing": False},
        "risk": {"risk_per_trade_pct": 0.5, "max_open_positions": 6, "max_total_risk_pct": 3.0, "min_score": 0.0},
        "demo_only": True,
    },
}


def get(name: str) -> dict | None:
    return PROFILES.get(name)


def public() -> list[dict]:
    return [{"name": k, "label": v["label"], "description": v["description"], "demo_only": v["demo_only"],
             "hunter": v["hunter"], "risk": v["risk"]} for k, v in PROFILES.items()]
