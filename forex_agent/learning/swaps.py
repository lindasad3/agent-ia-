"""Coût de portage (swaps) d'une position tenue plusieurs nuits, exprimé en R.

Les valeurs viennent du broker (MT5 : symbol_info.swap_mode / swap_long / swap_short / swap_rollover3days).
Seules les valeurs ACTUELLES sont disponibles : les appliquer à tout l'historique est une approximation (les taux
d'intérêt ont beaucoup varié depuis 2011). La recherche tendance publie donc ses résultats avec et sans swaps et
juge sur le moins bon des deux.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd

# ENUM_SYMBOL_SWAP_MODE de MetaTrader 5
POINTS, BASE_CCY, MARGIN_CCY, DEPOSIT_CCY, INTEREST_CURRENT, INTEREST_OPEN, REOPEN_CURRENT, REOPEN_BID, PROFIT_CCY = 1, 2, 3, 4, 5, 6, 7, 8, 9
SERVER_OFFSET_H = 2  # minuit serveur (GMT+2/+3) = heure du « rollover »


@dataclass
class SwapSpec:
    mode: int
    long: float
    short: float
    triple_day: int = 3        # jour du triple swap, numérotation MT5 (0 = dimanche, 3 = mercredi)
    point: float = 0.00001
    vpu_lot: float = 0.0       # valeur d'une unité de prix pour 1 lot, en devise du compte (modes en devise)

    def to_dict(self) -> dict:
        return asdict(self)


def from_mt5_info(info, vpu_lot: float = 0.0) -> SwapSpec:
    return SwapSpec(int(getattr(info, "swap_mode", 0)), float(getattr(info, "swap_long", 0.0)),
                    float(getattr(info, "swap_short", 0.0)), int(getattr(info, "swap_rollover3days", 3)),
                    float(getattr(info, "point", 0.00001)), float(vpu_lot))


def weighted_nights(entry: pd.Series, exit_: pd.Series, triple_day: int = 3) -> np.ndarray:
    """Nombre de swaps facturés entre l'entrée et la sortie (lun-ven ; triple le jour indiqué, rien le week-end)."""
    off = pd.Timedelta(hours=SERVER_OFFSET_H)
    a = (pd.to_datetime(entry, utc=True) + off).dt.tz_localize(None).dt.normalize().to_numpy().astype("datetime64[D]")
    b = (pd.to_datetime(exit_, utc=True) + off).dt.tz_localize(None).dt.normalize().to_numpy().astype("datetime64[D]")
    b = np.maximum(a, b)
    days = np.busday_count(a, b)                    # chaque minuit franchi facture la journée qui se termine
    py_wd = (triple_day - 1) % 7                    # MT5 0=dimanche -> Python 0=lundi
    mask = "".join("1" if k == py_wd else "0" for k in range(7))
    triples = np.busday_count(a, b, weekmask=mask) if "1" in mask[:5] else np.zeros_like(days)
    return days + 2 * triples


def swap_r(spec: SwapSpec | None, direction: pd.Series, entry_time: pd.Series, exit_time: pd.Series,
           entry_price: pd.Series, risk_price: pd.Series) -> np.ndarray:
    """Swap total de chaque trade en R (positif = crédit, négatif = coût)."""
    n = len(direction)
    if spec is None or n == 0 or spec.mode == 0:
        return np.zeros(n)
    nights = weighted_nights(entry_time, exit_time, spec.triple_day)
    buy = (pd.Series(direction).to_numpy() == "BUY")
    rate = np.where(buy, spec.long, spec.short)
    risk = np.maximum(pd.Series(risk_price).to_numpy(dtype=float), 1e-12)
    px = pd.Series(entry_price).to_numpy(dtype=float)
    if spec.mode == POINTS:
        per_night = rate * spec.point / risk
    elif spec.mode in (BASE_CCY, MARGIN_CCY, DEPOSIT_CCY, PROFIT_CCY):
        # montant par lot et par nuit -> en R (approximation : conversion au taux actuel du broker)
        per_night = rate / (risk * spec.vpu_lot) if spec.vpu_lot > 0 else np.zeros(n)
    elif spec.mode in (INTEREST_CURRENT, INTEREST_OPEN):
        per_night = px * rate / 100.0 / 360.0 / risk
    else:  # réouverture de position : coût non modélisable simplement
        per_night = np.zeros(n)
    return nights * per_night
