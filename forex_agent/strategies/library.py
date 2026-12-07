"""Bibliothèque de stratégies — version épurée : seulement ce qui a fait ses preuves, plus la cassure d'ouverture.

Chaque stratégie lit la clôture de la barre i et propose des niveaux SL/TP réalistes (1 à 3 R).
Le signal est évalué à la clôture de la barre ; l'entrée se fait au prix de marché suivant.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..analysis.regime import TRANSITION, TREND_DOWN, TREND_UP
from ..models import Candidate
from .base import FeatureView, Strategy, ok


def chased(c: float, level: float, sgn: int, a: float, max_atr: float) -> bool:
    """Prix déjà parti : la bougie de cassure clôture à plus de `max_atr` volatilités au-delà du niveau cassé.
    Acheter là, c'est acheter le sommet d'une bougie géante : le stop se retrouve au niveau cassé ou presque,
    et un simple retour vers le niveau suffit à le toucher. On n'entre pas."""
    return max_atr > 0 and (c - level) * sgn > max_atr * a


@dataclass
class TrendPullback(Strategy):
    name: str = "trend_pullback"
    label: str = "Repli dans la tendance"
    description: str = ("Suit la tendance H4/H1 : achat sur repli vers l'EMA20/50 avec bougie de reprise "
                        "(inverse en vente). Objectif 2 R.")
    hypothesis: str = ("En tendance établie (ADX>=23, HTF alignés), un repli sur la moyenne mobile "
                       "suivi d'une reprise continue plus souvent qu'il n'échoue.")
    regimes: tuple[str, ...] = (TREND_UP, TREND_DOWN)
    params: dict = field(default_factory=lambda: {"rr": 2.0, "sl_atr": 0.4, "min_sl_atr": 1.0, "rsi_lo": 38, "rsi_hi": 68})

    def evaluate(self, F: FeatureView, i: int) -> Candidate | None:
        p = self.params
        c, o, h, l, a = F["close"][i], F["open"][i], F["high"][i], F["low"][i], F["atr"][i]
        if not ok(a) or a <= 0 or i < 2:
            return None
        e20, e50, rsi = F["ema20"][i], F["ema50"][i], F["rsi"][i]
        h4, h1 = F["htf2_trend"][i], F["htf1_structure"][i]
        for d, sgn in (("BUY", 1), ("SELL", -1)):
            regime_ok = F["regime"][i] == (TREND_UP if sgn > 0 else TREND_DOWN)
            if not regime_ok or h4 != sgn:
                continue
            touched = (l <= e20 + 0.2 * a) if sgn > 0 else (h >= e20 - 0.2 * a)
            held = (c > e50) if sgn > 0 else (c < e50)
            trigger = ((c > o) and (c > F["high"][i - 1] or F["engulf"][i] == 1 or F["pin"][i] == 1)) if sgn > 0 else \
                      ((c < o) and (c < F["low"][i - 1] or F["engulf"][i] == -1 or F["pin"][i] == -1))
            rsi_ok = (p["rsi_lo"] <= rsi <= p["rsi_hi"]) if sgn > 0 else (100 - p["rsi_hi"] <= rsi <= 100 - p["rsi_lo"])
            if not (touched and held and trigger and rsi_ok):
                continue
            swing = F["last_sl"][i] if sgn > 0 else F["last_sh"][i]
            extreme = min(l, swing) if (sgn > 0 and ok(swing)) else max(h, swing) if ok(swing) else (l if sgn > 0 else h)
            sl = extreme - p["sl_atr"] * a if sgn > 0 else extreme + p["sl_atr"] * a
            if abs(c - sl) < p["min_sl_atr"] * a:
                sl = c - p["min_sl_atr"] * a if sgn > 0 else c + p["min_sl_atr"] * a
            lv = self._levels(d, c, sl, p["rr"])
            if not lv:
                continue
            score = 55.0
            reasons = [f"Tendance {'haussière' if sgn > 0 else 'baissière'} confirmée (ADX {F['adx'][i]:.0f})",
                       "Contexte H4 aligné", "Repli sur l'EMA20 tenu", "Bougie de reprise"]
            if h1 == sgn:
                score += 8; reasons.append("Structure H1 alignée")
            if F["liquidity"][i] >= 2:
                score += 5; reasons.append(f"Session liquide ({F['session'][i]})")
            return Candidate(self.name, d, c, lv[0], lv[1], min(score, 95), reasons)
        return None


@dataclass
class MomentumContinuation(Strategy):
    name: str = "momentum"
    label: str = "Accélération (momentum)"
    description: str = "Impulsion MACD dans une tendance forte (ADX>30) : entrée sur reprise du momentum. Objectif 1,8 R."
    hypothesis: str = ("Quand l'ADX dépasse 30 et que l'histogramme MACD repasse dans le sens de la tendance, "
                       "la continuation atteint l'objectif plus souvent que le stop.")
    regimes: tuple[str, ...] = (TREND_UP, TREND_DOWN)
    params: dict = field(default_factory=lambda: {"adx_min": 30, "sl_atr": 1.5, "rr": 1.8})

    def evaluate(self, F: FeatureView, i: int) -> Candidate | None:
        p = self.params
        if i < 2:
            return None
        c, a = F["close"][i], F["atr"][i]
        if not ok(a) or a <= 0 or F["adx"][i] < p["adx_min"]:
            return None
        mh, mh1 = F["macd_hist"][i], F["macd_hist"][i - 1]
        for d, sgn in (("BUY", 1), ("SELL", -1)):
            if F["regime"][i] != (TREND_UP if sgn > 0 else TREND_DOWN):
                continue
            cross = (mh > 0 >= mh1) if sgn > 0 else (mh < 0 <= mh1)
            if not cross or (c - F["ema20"][i]) * sgn <= 0 or F["htf1_trend"][i] != sgn:
                continue
            sl = c - p["sl_atr"] * a if sgn > 0 else c + p["sl_atr"] * a
            lv = self._levels(d, c, sl, p["rr"])
            if not lv:
                continue
            score = 55.0
            reasons = [f"Tendance forte (ADX {F['adx'][i]:.0f})", "Reprise du momentum MACD", "H1 aligné"]
            if F["htf2_trend"][i] == sgn:
                score += 7; reasons.append("H4 aligné")
            if F["liquidity"][i] >= 2:
                score += 5; reasons.append(f"Session liquide ({F['session'][i]})")
            return Candidate(self.name, d, c, lv[0], lv[1], min(score, 95), reasons)
        return None


@dataclass
class TrendBreakoutTrail(Strategy):
    name: str = "trend_trail"
    label: str = "Cassure + stop suiveur"
    description: str = ("Cassure du plus haut/bas 55 barres dans le sens du contexte supérieur ; objectif 3 R, "
                        "stop suiveur : les gains courent, les pertes sont coupées.")
    hypothesis: str = ("Les rendements de change présentent du momentum : une cassure de canal 55 barres "
                       "suivie au stop suiveur capte les tendances qui durent.")
    regimes: tuple[str, ...] = (TREND_UP, TREND_DOWN, TRANSITION)
    params: dict = field(default_factory=lambda: {"sl_atr": 2.0, "trail_atr": 3.0, "cap_rr": 3.0,
                                                  "max_chase_atr": 1.0})

    def evaluate(self, F: FeatureView, i: int) -> Candidate | None:
        p = self.params
        if i < 60:
            return None
        c, a = F["close"][i], F["atr"][i]
        hi, lo = F["dc55_high"][i - 1], F["dc55_low"][i - 1]
        if not (ok(a) and ok(hi) and ok(lo)) or a <= 0:
            return None
        for d, sgn in (("BUY", 1), ("SELL", -1)):
            broke = c > hi if sgn > 0 else c < lo
            fresh = (F["close"][i - 1] <= hi) if sgn > 0 else (F["close"][i - 1] >= lo)
            if not (broke and fresh) or F["htf2_trend"][i] != sgn:
                continue
            if chased(c, hi if sgn > 0 else lo, sgn, a, p.get("max_chase_atr", 1.0)):
                continue
            sl = c - p["sl_atr"] * a if sgn > 0 else c + p["sl_atr"] * a
            lv = self._levels(d, c, sl, p["cap_rr"])
            if not lv:
                continue
            score = 60.0
            reasons = [f"Cassure du canal 55 barres ({'plus haut' if sgn > 0 else 'plus bas'})",
                       "Contexte supérieur aligné", f"Stop suiveur {p['trail_atr']:.1f} ATR"]
            if F["htf1_trend"][i] == sgn:
                score += 6; reasons.append("Contexte intermédiaire aligné")
            if F["adx"][i] >= 20:
                score += 4; reasons.append(f"ADX {F['adx'][i]:.0f}")
            return Candidate(self.name, d, c, lv[0], lv[1], min(score, 95), reasons, trail=p["trail_atr"] * a)
        return None


@dataclass
class TrendBreakoutN(Strategy):
    """Suivi de tendance long terme (H4) : cassure du canal N barres, stop initial et stop suiveur en ATR."""
    name: str = "trend_breakout"
    label: str = "Tendance longue"
    description: str = ("Cassure du plus haut/bas des N dernières barres dans le sens de la tendance de fond ; "
                        "objectif 3 R puis stop suiveur : les tendances de plusieurs semaines sont conservées.")
    hypothesis: str = ("Sur devises et or, les tendances de plusieurs semaines persistent ; à ces horizons, "
                       "spread et commission pèsent peu par rapport au stop.")
    regimes: tuple[str, ...] = (TREND_UP, TREND_DOWN, TRANSITION)
    params: dict = field(default_factory=lambda: {"n": 55.0, "sl_atr": 2.0, "trail_atr": 3.0, "cap_rr": 3.0,
                                                  "htf_filter": 1.0, "max_chase_atr": 1.0})

    def evaluate(self, F: FeatureView, i: int) -> Candidate | None:
        p = self.params
        n = int(p["n"])
        if i < max(n + 2, 60):
            return None
        c, a = F["close"][i], F["atr"][i]
        if not ok(a) or a <= 0:
            return None
        high, low, close = F["high"], F["low"], F["close"]
        hi, lo = float(np.max(high[i - n:i])), float(np.min(low[i - n:i]))
        hi_prev, lo_prev = float(np.max(high[i - n - 1:i - 1])), float(np.min(low[i - n - 1:i - 1]))
        for d, sgn in (("BUY", 1), ("SELL", -1)):
            broke = c > hi if sgn > 0 else c < lo
            fresh = close[i - 1] <= hi_prev if sgn > 0 else close[i - 1] >= lo_prev
            if not (broke and fresh):
                continue
            if p.get("htf_filter", 1.0) and F["htf2_trend"][i] != sgn:
                continue
            if chased(c, hi if sgn > 0 else lo, sgn, a, p.get("max_chase_atr", 1.0)):
                continue
            sl = c - p["sl_atr"] * a if sgn > 0 else c + p["sl_atr"] * a
            lv = self._levels(d, c, sl, p["cap_rr"])
            if not lv:
                continue
            reasons = [f"Cassure du canal {n} barres ({'plus haut' if sgn > 0 else 'plus bas'})",
                       "Tendance de fond alignée", f"Stop suiveur {p['trail_atr']:.1f} ATR"]
            return Candidate(self.name, d, c, lv[0], lv[1], 65.0, reasons, trail=p["trail_atr"] * a)
        return None


@dataclass
class SessionOpenBreakout(Strategy):
    """Petits gains sur l'or et le NASDAQ : cassure du range des 2 dernières heures pendant la fenêtre de session.
    Le cerveau n'autorise cette stratégie que sur les instruments prioritaires, dans leur fenêtre horaire."""
    name: str = "session_breakout"
    label: str = "Cassure de session (petits gains)"
    description: str = ("Cassure du range des 8 dernières bougies M15 pendant la session active "
                        "(or : Londres+New York ; NASDAQ : ouverture américaine). Objectif 1 R, sortie en fin de fenêtre.")
    hypothesis: str = ("À l'ouverture d'une grande session, la cassure du range récent avec volume prolonge le "
                       "mouvement assez pour 1 R avant la fin de la session.")
    regimes: tuple[str, ...] = ()
    params: dict = field(default_factory=lambda: {"bars": 8.0, "rr": 1.0, "min_sl_atr": 0.8, "max_sl_atr": 2.5,
                                                  "vol_z": 0.0, "max_chase_atr": 1.0})

    def evaluate(self, F: FeatureView, i: int) -> Candidate | None:
        p = self.params
        n = int(p["bars"])
        if i < n + 2:
            return None
        c, a = F["close"][i], F["atr"][i]
        if not ok(a) or a <= 0 or F["vol_z"][i] < p["vol_z"]:
            return None
        hi = float(np.max(F["high"][i - n:i]))
        lo = float(np.min(F["low"][i - n:i]))
        for d, sgn in (("BUY", 1), ("SELL", -1)):
            broke = (c > hi and F["close"][i - 1] <= hi) if sgn > 0 else (c < lo and F["close"][i - 1] >= lo)
            if not broke or F["htf1_trend"][i] == -sgn:
                continue
            if chased(c, hi if sgn > 0 else lo, sgn, a, p.get("max_chase_atr", 1.0)):
                continue
            sl = max(lo, c - p["max_sl_atr"] * a) if sgn > 0 else min(hi, c + p["max_sl_atr"] * a)
            if abs(c - sl) < p["min_sl_atr"] * a:
                sl = c - p["min_sl_atr"] * a if sgn > 0 else c + p["min_sl_atr"] * a
            lv = self._levels(d, c, sl, p["rr"], min_rr=0.8)
            if not lv:
                continue
            score = 55.0
            reasons = [f"Cassure du range des {n} dernières bougies ({'haut' if sgn > 0 else 'bas'})",
                       "Session active (fenêtre de l'instrument)", "Objectif court : 1 R"]
            if F["htf1_trend"][i] == sgn:
                score += 6; reasons.append("Contexte H1 aligné")
            if F["vol_z"][i] > 0.5:
                score += 5; reasons.append(f"Volume relatif z={F['vol_z'][i]:.1f}")
            return Candidate(self.name, d, c, lv[0], lv[1], min(score, 95), reasons)
        return None


ALL_STRATEGIES = [TrendPullback, MomentumContinuation, TrendBreakoutTrail, TrendBreakoutN, SessionOpenBreakout]


def default_strategies() -> list[Strategy]:
    return [cls() for cls in ALL_STRATEGIES]


def by_name(name: str) -> type[Strategy]:
    for cls in ALL_STRATEGIES:
        if cls().name == name:
            return cls
    raise KeyError(name)
