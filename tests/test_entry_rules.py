"""Entrées : pas d'achat au sommet d'une bougie géante.

Les 2 trades or perdants du 7/12/2026 (session_breakout M15) ont été achetés à la clôture de bougies géantes,
1,5 et 1,25 volatilité AU-DESSUS du plus haut cassé : le stop se retrouvait au niveau cassé, et le simple
retour du prix vers ce niveau a suffi à les sortir. Ces tests rejouent les vraies bougies M15 de ce jour-là.
"""
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from forex_agent.analysis.features import build_features
from forex_agent.strategies.base import FeatureView
from forex_agent.strategies.library import SessionOpenBreakout, TrendBreakoutN, TrendBreakoutTrail, chased

DATA = Path(__file__).parent / "data" / "xauusd_m15_2026-12-04_07.json"
AGG = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}


def gold_features() -> pd.DataFrame:
    rows = json.loads(DATA.read_text())
    df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close"])
    df.index = pd.to_datetime(df.pop("time"), unit="s", utc=True)
    df = df.assign(volume=100.0)
    htf = [(tf, df.resample(rule).agg(AGG).dropna()) for tf, rule in (("H1", "1h"), ("H4", "4h"))]
    return build_features(df, htf, "M15")


@pytest.mark.parametrize("bar", ["2026-12-07 08:00", "2026-12-07 14:45"])
def test_session_breakout_refuses_top_of_giant_candle_dec7(bar):
    f = gold_features()
    F, i = FeatureView(f), f.index.get_loc(pd.Timestamp(bar, tz="UTC"))
    level = float(np.max(F["high"][i - 8:i]))
    assert (F["close"][i] - level) / F["atr"][i] > 1.0, "la bougie de cassure clôture loin au-dessus du niveau"
    # sans la règle, la recette achetait (c'est ce qui s'est passé sur le VPS)
    old = SessionOpenBreakout().with_params(max_chase_atr=0.0).evaluate(F, i)
    assert old is not None and old.direction == "BUY"
    # avec la règle : pas d'entrée
    assert SessionOpenBreakout().evaluate(F, i) is None


def _breakout_frame(last_close: float, n: int = 80) -> pd.DataFrame:
    """Range calme 1.0990-1.1010 puis une bougie de cassure qui clôture à `last_close`."""
    idx = pd.date_range("2025-03-03", periods=n, freq="1h", tz="UTC")
    o = np.full(n, 1.1000)
    c = o + np.where(np.arange(n) % 2 == 0, 0.0004, -0.0004)
    h, l = np.maximum(o, c) + 0.0006, np.minimum(o, c) - 0.0006          # plus haut du range : 1.1010
    o[-1], c[-1] = 1.1004, last_close
    h[-1], l[-1] = last_close + 0.0001, 1.1003
    f = pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)
    f["atr"] = 0.0010
    f["dc55_high"], f["dc55_low"] = f["high"].rolling(55).max(), f["low"].rolling(55).min()
    f["htf1_trend"] = f["htf2_trend"] = 1
    f["adx"], f["vol_z"] = 25.0, 0.0
    return f


@pytest.mark.parametrize("cls", [TrendBreakoutTrail, TrendBreakoutN])
def test_trend_breakouts_refuse_chasing_but_keep_normal_breakouts(cls):
    normal = _breakout_frame(1.1016)          # 0,6 ATR au-dessus du niveau cassé : entrée normale
    giant = _breakout_frame(1.1025)           # 1,5 ATR au-dessus : sommet d'une bougie géante
    i = len(normal) - 1
    cand = cls().evaluate(FeatureView(normal), i)
    assert cand is not None and cand.direction == "BUY"
    assert cls().evaluate(FeatureView(giant), i) is None


def test_chased_rule_both_directions():
    assert chased(1.1025, 1.1010, 1, 0.0010, 1.0)
    assert not chased(1.1016, 1.1010, 1, 0.0010, 1.0)
    assert chased(1.0975, 1.0990, -1, 0.0010, 1.0)
    assert not chased(1.0984, 1.0990, -1, 0.0010, 1.0)
    assert not chased(1.1025, 1.1010, 1, 0.0010, 0.0), "0 désactive la règle"
