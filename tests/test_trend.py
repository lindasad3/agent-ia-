"""Recherche tendance H4/D1 : stratégie paramétrable, swaps, sélection sur le passé, critères, intégration."""
import json
from datetime import timedelta

import numpy as np
import pandas as pd

from forex_agent.analysis.features import resample
from forex_agent.learning import registry
from forex_agent.learning.forward import run_forward
from forex_agent.learning.swaps import SwapSpec, swap_r, weighted_nights
from forex_agent.learning.trend_research import GRID, MIN_TRADES, cfg_id, criteria, select, strategy_for
from forex_agent.main import version_risk_config
from forex_agent.storage.db import Store
from forex_agent.strategies.base import FeatureView
from forex_agent.strategies.library import TrendBreakoutN, default_strategies
from tests.conftest import make_m1


def test_trend_strategy_disabled_by_default_and_breaks_channel():
    assert not next(s for s in default_strategies() if s.name == "trend_breakout").enabled  # versions existantes inchangées
    n = 120
    close = np.r_[np.full(n - 1, 1.10), 1.13]  # cassure nette à la dernière barre
    F = FeatureView(pd.DataFrame({"close": close, "high": close + 0.001, "low": close - 0.001, "atr": np.full(n, 0.005),
                                  "htf2_trend": np.ones(n)}, index=pd.date_range("2024-01-01", periods=n, freq="D", tz="UTC")))
    st = strategy_for(("D1", 55, 2.0, 3.0))
    c = st.evaluate(F, n - 1)
    assert c is not None and c.direction == "BUY" and abs(c.sl - (1.13 - 0.010)) < 1e-9 and abs(c.trail - 0.015) < 1e-9
    assert st.evaluate(F, n - 2) is None
    F2 = FeatureView(F.df.assign(htf2_trend=-1.0))
    assert st.evaluate(F2, n - 1) is None  # contre la tendance de fond : pas de trade


def test_grid_is_the_preregistered_twelve():
    assert len(GRID) == 12 and {g[0] for g in GRID} == {"H4", "D1"} and {g[1] for g in GRID} == {20, 55, 100}


def test_swap_nights_and_cost_in_r():
    e = pd.Series(pd.to_datetime(["2026-03-02 10:00", "2026-03-06 10:00"], utc=True))  # lundi, vendredi
    x = pd.Series(pd.to_datetime(["2026-03-09 10:00", "2026-03-09 10:00"], utc=True))  # lundi suivant
    assert list(weighted_nights(e, x, 3)) == [7, 1]  # 5 nuits + triple du mercredi ; vendredi -> lundi : 1
    r = swap_r(SwapSpec(1, -5.0, 2.0, 3, 0.00001), pd.Series(["BUY", "SELL"]), e, x, pd.Series([1.1, 1.1]),
               pd.Series([0.002, 0.002]))
    assert np.allclose(r, [-7 * 5e-5 / 0.002, 1 * 2e-5 / 0.002])


def test_selection_uses_only_past_trades_and_requires_positive_edge():
    t0 = pd.Timestamp("2020-01-01", tz="UTC")

    def raw(exp_past, exp_future):
        st = [t0 + timedelta(days=5 * k) for k in range(80)]
        r = [exp_past if s < pd.Timestamp("2020-12-01", tz="UTC") else exp_future for s in st]
        return pd.DataFrame({"signal_time": st, "close_time": [s + timedelta(days=2) for s in st], "r_swap": r})
    raws = {"A": raw(0.2, -5.0), "B": raw(0.1, 9.0), "C": raw(-0.1, 0.0)}
    best, table = select(raws, t0, pd.Timestamp("2020-12-01", tz="UTC"))
    assert best == "A" and table["C"]["exp_r"] < 0  # le futur (B excellent ensuite) n'influence pas le choix
    none, _ = select({"C": raws["C"]}, t0, pd.Timestamp("2020-12-01", tz="UTC"))
    assert none is None  # aucun réglage positif : pas de trading


def test_criteria_reject_single_instrument_dependence():
    rows = []
    for y in range(2018, 2024):
        for k in range(10):
            rows.append({"symbol": "XAUUSD", "close_time": pd.Timestamp(f"{y}-03-{k + 1:02d}", tz="UTC"), "pnl": 900.0, "risk_amount": 500.0})
            for s in ("EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD"):
                rows.append({"symbol": s, "close_time": pd.Timestamp(f"{y}-06-{k + 1:02d}", tz="UTC"), "pnl": -110.0 if k % 2 else 100.0,
                             "risk_amount": 500.0})
    ok, why, m = criteria(pd.DataFrame(rows), "pnl")
    assert not ok and any("hors XAUUSD" in w for w in why) and m["pf_ex_top"] < 1.0


def test_version_risk_overrides_applied_once(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/r.db")
    info = {"version": "v9-trend", "risk_overrides": {"risk_per_trade_pct": 0.5, "max_sl_pips": {"DEFAULT": 2000.0}}}
    cfg = version_risk_config(store, info)
    assert cfg.risk_per_trade_pct == 0.5 and cfg.sl_limit("EURUSD") == 2000.0
    store.set("risk_config", {**cfg.to_dict(), "risk_per_trade_pct": 0.3})  # réglage ensuite modifié dans l'application
    assert version_risk_config(store, info).risk_per_trade_pct == 0.3  # conservé au redémarrage


def test_forward_runs_a_daily_trend_version(monkeypatch, tmp_path):
    """Version « tendance D1 » : bougies D1 du broker (contexte long), chemin du prix fin, durée de détention longue."""
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    monkeypatch.setattr("forex_agent.brain.factory.ROOT", tmp_path)
    monkeypatch.setattr("forex_agent.learning.forward.ROOT", tmp_path)
    (tmp_path / "m").mkdir()
    st = strategy_for(("D1", 20, 2.0, 3.0))
    (tmp_path / "m" / "strategies.json").write_text(json.dumps({st.name: {"params": st.params, "enabled": True}}))
    cell = {"n": 100, "wins": 40, "sum_r": 20.0}
    (tmp_path / "m" / "perf_matrix.json").write_text(json.dumps({"trend_breakout@D1": {"all": cell, "by_symbol_all": {"EURUSD": cell},
                                                                                       "by_regime": {}, "by_symbol": {}}}))
    registry.save({"active": None, "versions": [{"version": "vT", "status": "candidate", "kind": "hunter", "scan_tfs": ["D1"],
                                                 "entry_tf": "D1", "symbols": ["EURUSD"], "artifacts": "m", "capital": 100000.0,
                                                 "exec_params": {"max_hold_min": 525600, "be_trigger_r": 0.0},
                                                 "hunter_config": {"min_ev_r": 0.0, "min_score": 0.0, "max_new_per_round": 9},
                                                 "risk_config": {"max_sl_pips": {"DEFAULT": 2000.0}}, "oos_metrics": {}}]})
    m1 = make_m1(days=520, seed=21)
    start = m1.index[0] + timedelta(days=470)
    calls = []

    def loader(sym, tf, a, b):
        calls.append(tf)
        return resample(m1[(m1.index >= pd.Timestamp(a)) & (m1.index < pd.Timestamp(b))], tf)
    r = run_forward("vT", loader, start.to_pydatetime(), m1.index[-1].to_pydatetime(), register=False, log=lambda *_: None)
    assert "D1" in calls and r["scan_tfs"] == ["D1"] and r["coverage"]["EURUSD"] > 0.9 and "n_trades" in r["metrics"]


def test_cfg_ids_are_unique():
    assert len({cfg_id(g) for g in GRID}) == 12 and MIN_TRADES == 30 and isinstance(TrendBreakoutN(), TrendBreakoutN)


def test_forward_runs_the_adaptive_brain_with_online_learning(monkeypatch, tmp_path):
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    monkeypatch.setattr("forex_agent.brain.factory.ROOT", tmp_path)
    monkeypatch.setattr("forex_agent.learning.forward.ROOT", tmp_path)
    (tmp_path / "p").mkdir()
    from forex_agent.strategies.library import adaptive_strategies
    (tmp_path / "p" / "strategies.json").write_text(json.dumps({s.name: {"params": s.params, "enabled": True}
                                                                 for s in adaptive_strategies()}))
    (tmp_path / "p" / "perf_matrix.json").write_text("{}")  # aucun historique : le cerveau part de zéro et apprend
    registry.save({"active": None, "versions": [{"version": "vA", "status": "candidate", "kind": "adaptive",
                                                 "scan_tfs": ["M15", "H1"], "entry_tf": "H1", "symbols": ["EURUSD"],
                                                 "artifacts": "p", "hunter_config": {"mode": "adaptive"}, "oos_metrics": {}}]})
    m1 = make_m1(days=470, seed=31)
    start = m1.index[0] + timedelta(days=440)

    def loader(sym, tf, a, b):
        return resample(m1[(m1.index >= pd.Timestamp(a)) & (m1.index < pd.Timestamp(b))], tf)
    r = run_forward("vA", loader, start.to_pydatetime(), m1.index[-1].to_pydatetime(), register=False, log=lambda *_: None)
    assert r["kind"] == "adaptive" and r["scan_tfs"] == ["M15", "H1"] and r["metrics"]["n_trades"] > 0
