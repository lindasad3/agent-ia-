"""Fondamental simple, calculé sur le présent : le dollar est-il fort ? Le marché prend-il des risques ?

Aucun historique appris : seulement le mouvement des dernières heures, normalisé par la volatilité (ATR).
- dollar : moyenne de la baisse d'EURUSD et de la hausse d'USDCHF sur ~12 h (en ATR).
- humeur : hausse du NASDAQ sur ~12 h (risque recherché) contre hausse de l'or (refuge).
Le résultat sert d'inclinaison : un trade aligné gagne quelques points de score, un trade à contre-courant
en perd, et un trade « petit gain » fortement à contre-courant est écarté.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


def _move_atr(F, bars: int = 12) -> float | None:
    """Variation sur `bars` bougies H1, en multiples d'ATR (borné à ±2)."""
    try:
        i = F.n - 1
        if i < bars or not np.isfinite(F["atr"][i]) or F["atr"][i] <= 0:
            return None
        chg = float(F["close"][i] - F["close"][i - bars])
        return float(np.clip(chg / (F["atr"][i] * np.sqrt(bars)), -2.0, 2.0))
    except (KeyError, IndexError):
        return None


@dataclass
class MacroView:
    usd: float | None = None     # > 0 : dollar fort ; < 0 : dollar faible
    risk: float | None = None    # > 0 : appétit pour le risque (NASDAQ) ; < 0 : refuge (or)
    parts: dict = field(default_factory=dict)

    @property
    def text(self) -> str:
        bits = []
        if self.usd is not None:
            bits.append("dollar " + ("fort" if self.usd > 0.4 else "faible" if self.usd < -0.4 else "neutre"))
        if self.risk is not None:
            bits.append("marché " + ("risque recherché" if self.risk > 0.4 else "refuge" if self.risk < -0.4 else "neutre"))
        return " · ".join(bits) or "fondamental indisponible"

    def tilt(self, symbol: str, direction: str) -> tuple[float, str]:
        """Inclinaison dans [-1, +1] pour ce trade, avec la raison. 0 si l'information manque."""
        sgn = 1.0 if direction == "BUY" else -1.0
        u, r = self.usd, self.risk
        if symbol == "XAUUSD" and u is not None:
            t = -u * sgn  # or monte quand le dollar baisse
            if r is not None:
                t = 0.7 * t + 0.3 * (-r * sgn)  # et quand le marché cherche un refuge
            return float(np.clip(t, -1, 1)), f"dollar {u:+.1f}, humeur {r:+.1f}" if r is not None else f"dollar {u:+.1f}"
        if symbol in ("NAS100", "QQQM") and r is not None:
            return float(np.clip(r * sgn, -1, 1)), f"humeur du marché {r:+.1f}"
        if u is not None and "USD" in symbol:
            side = 1.0 if symbol.startswith("USD") else -1.0  # USD___ : acheter = acheter du dollar
            return float(np.clip(u * side * sgn, -1, 1)), f"dollar {u:+.1f}"
        if symbol == "EURJPY" and r is not None:
            return float(np.clip(r * sgn * 0.6, -1, 1)), f"humeur du marché {r:+.1f} (yen refuge)"
        return 0.0, "pas d'inclinaison"


def compute(h1_views: dict) -> MacroView:
    """`h1_views` : FeatureView H1 par symbole (ceux qui existent suffisent)."""
    parts: dict[str, float] = {}
    for s in ("EURUSD", "USDCHF", "NAS100", "XAUUSD"):
        v = h1_views.get(s)
        if v is None and s == "NAS100":
            v = h1_views.get("QQQM")   # NASDAQ illisible chez ce broker : son ETF le remplace
        m = _move_atr(v) if v is not None else None
        if m is not None:
            parts[s] = round(m, 2)
    usd_bits = [x for x in (-(parts.get("EURUSD") if "EURUSD" in parts else None) if "EURUSD" in parts else None,
                            parts.get("USDCHF")) if x is not None]
    usd = round(float(np.mean(usd_bits)), 2) if usd_bits else None
    risk = None
    if "NAS100" in parts or "XAUUSD" in parts:
        risk = round(float(parts.get("NAS100", 0.0) - 0.5 * parts.get("XAUUSD", 0.0)), 2) if "NAS100" in parts \
            else round(float(-0.5 * parts["XAUUSD"]), 2)
    return MacroView(usd=usd, risk=risk, parts=parts)
