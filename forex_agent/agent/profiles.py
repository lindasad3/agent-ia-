"""Profils du cerveau (application : carte Contrôle ; Telegram : /profil adaptatif|prudent).

* adaptatif (par défaut) : l'agent exploite ce qui marche, teste ce qui est incertain avec une petite taille et
  délaisse ce qui perd, en apprenant de chaque trade réel (brain/bandit.py). Le nombre d'ordres n'est fixé nulle
  part : il dépend des opportunités du marché et de ce que l'agent apprend.
* prudent : exploite seulement les stratégies dont la confiance dépasse 60 %, sans test.
Le Risk Engine reste indépendant et plafonne tout. Indépendamment des profils, main.py refuse tout compte réel tant
qu'aucune version du modèle n'est validée (règle du projet).
"""
from __future__ import annotations

ADAPTIVE_RISK = {
    "risk_per_trade_pct": 0.5,            # MAXIMUM par trade ; la taille réelle suit la confiance (15 % à 100 %)
    "max_open_positions": 8,
    "max_total_risk_pct": 3.0,
    "max_currency_exposure_pct": 2.5,
    "min_rr": 1.0,
    "min_score": 0.0,
    "max_sl_pips": {"DEFAULT": 300.0, "XAUUSD": 3000.0, "GBPJPY": 500.0, "EURJPY": 400.0, "USDJPY": 400.0, "NAS100": 2000.0},
    "max_spread_pips": {"DEFAULT": 2.5, "XAUUSD": 5.0, "GBPJPY": 4.0, "EURJPY": 3.0, "NAS100": 6.0},
}

PROFILES: dict[str, dict] = {
    "adaptatif": {
        "label": "Adaptatif",
        "description": ("Toutes les stratégies ; trade en M15, H1 et H4 (M5 observé seulement : frais trop lourds). "
                        "L'historique sert de point de départ ; chaque trade réel met "
                        "à jour la confiance de sa stratégie. L'agent exploite ce qui marche, teste ce qui est "
                        "incertain (petite taille) et délaisse ce qui perd. Risque 0,075 % à 0,5 % par ordre selon la confiance, "
                        "8 positions max, frais ≤ 10 % du risque."),
        "hunter": {"mode": "adaptive", "trade_tfs": ("M15", "H1", "H4")},
        "risk": ADAPTIVE_RISK,
        "demo_only": False,
    },
    "prudent": {
        "label": "Prudent",
        "description": ("N'exploite que les stratégies gagnantes toutes paires (historique + résultats réels) et les "
                        "opportunités dont la confiance dépasse 60 %, sans test. Moins d'ordres."),
        "hunter": {"mode": "prudent", "trade_tfs": ("M15", "H1", "H4")},
        "risk": ADAPTIVE_RISK,
        "demo_only": False,
    },
}
DEFAULT = "adaptatif"
LEGACY = {"actif": "adaptatif", "opportunites": "adaptatif"}  # anciens profils (avant le cerveau adaptatif)


def get(name: str) -> dict | None:
    return PROFILES.get(LEGACY.get(name, name))


def resolve(name: str | None) -> str:
    name = LEGACY.get(name or "", name or "")
    return name if name in PROFILES else DEFAULT


def public() -> list[dict]:
    return [{"name": k, "label": v["label"], "description": v["description"], "demo_only": v["demo_only"],
             "hunter": v["hunter"], "risk": v["risk"]} for k, v in PROFILES.items()]
