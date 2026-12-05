"""Lecture du marché pour une position ouverte : ce que regarde un trader devant son écran.

Uniquement des bougies clôturées (la bougie en cours n'est jamais lue) :
  * le dernier creux (achat) / sommet (vente) confirmé, et s'il vient d'être cassé contre nous ;
  * une grosse bougie contraire ;
  * l'escalier : le dernier creux plus haut (achat) / sommet plus bas (vente) formé depuis l'entrée ;
  * la volatilité actuelle comparée à celle du moment de l'entrée (calme / normal / nerveux) ;
  * la force du mouvement sur les dernières bougies ;
  * les obstacles (supports / résistances touchés plusieurs fois) entre le prix et l'objectif.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from ..analysis import indicators as ind
from ..analysis import price_action as pa

TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
TF_RANK = {"M5": 0, "M15": 1, "M30": 2, "H1": 3, "H4": 4, "D1": 5}
# unité de surveillance : un cran plus fin que l'unité du trade, pour réagir vite sans bruit excessif
WATCH_TF = {"M5": "M5", "M15": "M15", "M30": "M15", "H1": "M15", "H4": "H1", "D1": "H4"}


@dataclass
class ReadConfig:
    pivot: int = 3                  # creux / sommet confirmé : 3 bougies de chaque côté
    break_body_atr: float = 0.5     # cassure franche : corps de la bougie >= 0,5 x la volatilité
    break_margin_atr: float = 0.1   # ... et clôture au-delà du creux d'au moins 0,1 x la volatilité
    big_bar_atr: float = 1.2        # grosse bougie contraire : corps >= 1,2 x la volatilité
    momentum_bars: int = 3          # force du mouvement mesurée sur les 3 dernières bougies
    calm_ratio: float = 0.75        # volatilité <= 75 % de celle de l'entrée : marché calme
    nervous_ratio: float = 1.4      # volatilité >= 140 % de celle de l'entrée : marché nerveux
    obstacle_touches: int = 2       # un obstacle = niveau touché au moins 2 fois


@dataclass
class MarketRead:
    tf: str
    bar_time: str                   # dernière bougie clôturée lue (ISO)
    atr: float                      # volatilité actuelle (ATR 14) en prix
    atr0: float                     # volatilité au moment de l'entrée
    vol: str                        # "calme" | "normal" | "nerveux"
    momentum: float                 # mouvement net des dernières bougies, en ATR ; + = dans le sens du trade
    last_pivot: float | None        # dernier creux (achat) / sommet (vente) confirmé AVANT la dernière bougie
    structure_level: float | None   # dernier creux / sommet confirmé formé DEPUIS l'entrée (l'escalier)
    broke: bool                     # la dernière bougie clôture franchement au-delà de last_pivot, contre nous
    weak_break: bool                # mèche ou clôture timide au-delà de last_pivot
    big_bar_against: bool           # grosse bougie contraire (sans cassure franche)
    bar_extreme: float              # plus bas (achat) / plus haut (vente) de la dernière bougie
    bar_body_atr: float             # corps de la dernière bougie en ATR ; + = dans le sens du trade

    @property
    def vol_ratio(self) -> float:
        return self.atr / self.atr0 if self.atr0 > 0 else 1.0


def _ts(x, index: pd.DatetimeIndex) -> pd.Timestamp:
    t = pd.Timestamp(x)
    if index.tz is not None and t.tzinfo is None:
        t = t.tz_localize("UTC")
    elif index.tz is None and t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    return t


def read_market(bars: pd.DataFrame | None, direction: str, open_time: datetime | str, tf: str = "M15",
                atr0: float | None = None, cfg: ReadConfig | None = None) -> MarketRead | None:
    """`bars` : bougies CLÔTURÉES de l'unité de surveillance, index = heure d'ouverture de la bougie."""
    cfg = cfg or ReadConfig()
    if bars is None or len(bars) < 30:
        return None
    df = bars[["open", "high", "low", "close"]].astype(float)
    o, h, l, c = (df[k].to_numpy() for k in ("open", "high", "low", "close"))
    atr = ind.atr(df, 14).to_numpy()
    t = len(c) - 1
    a = float(atr[t])
    if not np.isfinite(a) or a <= 0:
        return None
    sgn = 1.0 if direction == "BUY" else -1.0
    idx = df.index
    step = pd.Timedelta(minutes=TF_MINUTES.get(tf, 15))
    opened = _ts(open_time, idx)
    if atr0 is None or not atr0 > 0:
        known = np.where((idx + step) <= opened)[0]
        atr0 = float(atr[known[-1]]) if len(known) and np.isfinite(atr[known[-1]]) else a
    ratio = a / atr0 if atr0 > 0 else 1.0
    vol = "calme" if ratio <= cfg.calm_ratio else "nerveux" if ratio >= cfg.nervous_ratio else "normal"

    sw = pa.swings(h, l, cfg.pivot, cfg.pivot)
    piv, piv_idx = (sw["last_sl"], sw["last_sl_idx"]) if sgn > 0 else (sw["last_sh"], sw["last_sh_idx"])
    last_pivot = float(piv[t - 1]) if t >= 1 and np.isfinite(piv[t - 1]) else None
    j = int(piv_idx[t])
    structure_level = float(piv[t]) if j >= 0 and np.isfinite(piv[t]) and idx[j] >= opened else None

    after_entry = (idx[t] + step) > opened
    body = (c[t] - o[t]) * sgn / a
    bar_extreme = float(l[t] if sgn > 0 else h[t])
    broke = weak = False
    if after_entry and last_pivot is not None:
        beyond_close = (last_pivot - c[t]) * sgn
        if beyond_close >= cfg.break_margin_atr * a and -body >= cfg.break_body_atr:
            broke = True
        elif (last_pivot - bar_extreme) * sgn > 0:
            weak = True
    big = bool(after_entry and not broke and -body >= cfg.big_bar_atr)
    k = min(cfg.momentum_bars, t)
    momentum = float((c[t] - c[t - k]) * sgn / a) if k > 0 else 0.0
    return MarketRead(tf, idx[t].isoformat(), a, float(atr0), vol, momentum, last_pivot, structure_level,
                      broke, weak, big, bar_extreme, float(body))


def obstacles(bars: pd.DataFrame | None, direction: str, price: float, tp: float,
              cfg: ReadConfig | None = None) -> tuple[list[float], float] | None:
    """Supports / résistances solides entre le prix et l'objectif, du plus proche au plus lointain,
    avec la volatilité de l'unité du trade."""
    cfg = cfg or ReadConfig()
    if bars is None or len(bars) < 30 or not tp:
        return None
    df = bars[["open", "high", "low", "close"]].astype(float)
    a = float(ind.atr(df, 14).iloc[-1])
    if not np.isfinite(a) or a <= 0:
        return None
    sgn = 1.0 if direction == "BUY" else -1.0
    cands = [lv["price"] for lv in pa.sr_levels(df, a, lookback=300)
             if lv["touches"] >= cfg.obstacle_touches
             and (lv["price"] - price) * sgn > 0.1 * a and (tp - lv["price"]) * sgn > 0.1 * a]
    if not cands:
        return None
    return sorted(cands, key=lambda x: abs(x - price)), a
