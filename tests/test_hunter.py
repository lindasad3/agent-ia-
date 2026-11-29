"""Opportunity Hunter : classement global, espérance nette au prix actuel, timing, conflits, intégration agent."""
from datetime import datetime, timedelta, timezone

import pandas as pd

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.brain.hunter import (ENTER, SKIP, WAIT_CONFIRM, WAIT_PULLBACK, WAIT_SPREAD, HunterConfig, Opportunity,
                                      OpportunityHunter)
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.storage.db import Store
from forex_agent.strategies.library import default_strategies
from forex_agent.symbols import get_spec
from tests.conftest import make_m1

NOW = datetime(2025, 3, 3, 10, tzinfo=timezone.utc)


def cell(n, wins, sum_r):
    return {"n": n, "wins": wins, "sum_r": sum_r}


PERF = {  # trend_trail en M15 : très bon sur GBPUSD, moyen sur EURUSD ; momentum@M5 : aucun historique
    "trend_trail@M15": {"by_symbol_all": {"EURUSD": cell(80, 36, 6.0), "GBPUSD": cell(80, 40, 24.0)},
                        "by_regime": {"TRANSITION": cell(160, 76, 30.0)}, "by_symbol": {}},
}


def opp(symbol="EURUSD", tf="M15", strategy="trend_trail", direction="BUY", entry=1.1000, sl=1.0980, tp=1.1060, trail=0.0):
    return Opportunity(symbol, tf, strategy, direction, entry, sl, tp, trail, 70.0, ["test"], "TRANSITION",
                       NOW - timedelta(minutes=15), NOW, NOW + timedelta(hours=1))


def hunter():
    return OpportunityHunter(default_strategies(), PERF, HunterConfig())


def ev(o, bid, spread=0.00008, ctx=None):
    h = hunter()
    return h.evaluate(o, bid, bid + spread, get_spec(o.symbol), 100_000.0, 100.0, ctx=ctx)


def test_global_ranking_across_pairs_by_net_expectancy():
    h = hunter()
    a = h.evaluate(opp("EURUSD"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    b = h.evaluate(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, 1.27012, get_spec("GBPUSD"), 100_000.0, 100.0)
    ranked = h.rank([a, b])
    assert ranked[0].symbol == "GBPUSD" and ranked[0].rank == 1 and ranked[0].ev_now > ranked[1].ev_now
    assert ranked[0].expected_gain > 0  # gain attendu en devise pour le risque standard


def test_no_history_means_no_edge():
    o = ev(opp(tf="M5", strategy="momentum"), 1.1000)
    ok, why = hunter().eligible(o)
    assert o.n_hist == 0 and not ok and "aucun historique" in why


def test_wide_spread_reduces_net_expectancy_and_waits():
    normal = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, spread=0.00012)
    wide = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, spread=0.0006)
    assert wide.ev_now < normal.ev_now and wide.cost_r_now > normal.cost_r_now
    assert wide.timing == WAIT_SPREAD and normal.timing == ENTER


def test_timing_rules():
    chased = ev(opp(), 1.1020)  # 1/3 du chemin vers l'objectif déjà parcouru
    assert chased.timing == WAIT_PULLBACK and chased.limit_price == 1.1000
    near_sl = ev(opp(), 1.0983)
    assert near_sl.timing == SKIP
    ctx = {"ema20": 1.0990, "atr": 0.0005, "open": 1.1001, "close": 1.1000, "time": pd.Timestamp(NOW)}
    stretched = ev(opp(), 1.1000, ctx=ctx)  # 2 ATR M5 au-dessus de l'EMA20
    assert stretched.timing == WAIT_PULLBACK and stretched.limit_price < 1.1000
    ctx2 = {"ema20": 1.1000, "atr": 0.0005, "open": 1.1006, "close": 1.1000, "time": pd.Timestamp(NOW)}
    against = ev(opp(), 1.1000, ctx=ctx2)  # bougie M5 baissière de 1.2 ATR
    assert against.timing == WAIT_CONFIRM


def test_conflicting_directions_on_same_pair():
    h = hunter()
    a = h.evaluate(opp("EURUSD", direction="BUY"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    b = h.evaluate(opp("EURUSD", direction="SELL", entry=1.1000, sl=1.1020, tp=1.0940), 1.1000, 1.10008,
                   get_spec("EURUSD"), 100_000.0, 100.0)
    h.rank([a, b])
    assert a.status == "rejetée" and b.status == "rejetée"  # même espérance : abstention


def test_runtime_hunt_picks_best_pair_not_first_in_list(tmp_path):
    m1 = {s: make_m1(days=60, seed=k, base=b) for k, (s, b) in enumerate([("EURUSD", 1.10), ("GBPUSD", 1.27)])}
    start = m1["EURUSD"].index[0] + pd.Timedelta(days=45)
    br = PaperBroker(ReplayMarket(m1, start.to_pydatetime(), ("H1", "H4", "D1")), 10_000)

    class Eng:
        strategies, perf, meta = default_strategies(), PERF, None

    rt = AgentRuntime(br, Store(f"sqlite:///{tmp_path}/h.db"), Eng(), {"version": "t"}, symbols=["EURUSD", "GBPUSD"],
                      mode="auto", auto_trading=True, scan_tfs=["M15"])
    rt.running = True
    rt.connect()

    def fake_detect(symbol, tf, F, i, now, precomputed=None):
        t = br.tick(symbol)
        px = t.ask
        return [Opportunity(symbol, tf, "trend_trail", "BUY", px, px - 0.0040, px + 0.0120, 0.0, 70.0, ["test"],
                            "TRANSITION", now - timedelta(minutes=15), now, now + timedelta(hours=1))]
    rt.hunter.detect = fake_detect
    ranked = rt.hunt()
    assert len(ranked) == 2 and ranked[0].symbol == "GBPUSD"
    pos = br.positions(None)
    assert len(pos) == 1 and pos[0].symbol == "GBPUSD"  # une seule entrée par tour : la meilleure, pas la 1re de la liste
    t = rt.store.trades(status="open")[0]
    assert t["timeframe"] == "M15" and "Opportunity Hunter" in (t["analysis"] or {}).get("explanation", "")
    board = rt.opportunity_board()
    assert board[0]["symbol"] in ("EURUSD", "GBPUSD") and any(b["status"] == "exécutée" for b in board)


def test_strategy_losing_on_a_timeframe_is_only_watched():
    """Constat v6/v7 : une stratégie perdante après coûts sur une unité de temps (toutes paires) n'y est pas tradée,
    même si une paire isolée affiche une bonne série (malédiction du gagnant)."""
    perf = {"smc_sweep@M5": {"all": cell(3000, 900, -600.0), "by_symbol_all": {"EURUSD": cell(200, 90, 40.0)},
                             "by_regime": {}, "by_symbol": {}}}
    h = OpportunityHunter(default_strategies(), perf, HunterConfig())
    o = h.evaluate(opp(tf="M5", strategy="smc_sweep"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    ok, why = h.eligible(o)
    assert o.ev_pool < 0 and not ok and "perd en M5" in why
    assert o.ev_hist < 40.0 / 220  # la bonne série locale est ramenée vers le constat global


def test_timing_disabled_by_learning_enters_immediately():
    h = OpportunityHunter(default_strategies(), PERF, HunterConfig(use_timing=False))
    o = h.evaluate(opp(), 1.1020, 1.10208, get_spec("EURUSD"), 100_000.0, 100.0)
    assert o.timing == ENTER and o.limit_price is None
    near_sl = h.evaluate(opp(), 1.0983, 1.09838, get_spec("EURUSD"), 100_000.0, 100.0)
    assert near_sl.timing == SKIP  # la protection « trop près du stop » reste active


def test_tradable_opportunities_rank_first_and_skipped_have_no_rank():
    perf = {**PERF, "smc_sweep@M15": {"all": cell(3000, 900, -300.0), "by_symbol_all": {"USDJPY": cell(300, 160, 120.0)},
                                      "by_regime": {}, "by_symbol": {}}}
    h = OpportunityHunter(default_strategies(), perf, HunterConfig())
    losing_tf = h.evaluate(opp("USDJPY", strategy="smc_sweep", entry=150.00, sl=149.80, tp=150.60), 150.00, 150.01,
                           get_spec("USDJPY"), 100_000.0, 100.0)
    good = h.evaluate(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, 1.27012, get_spec("GBPUSD"), 100_000.0, 100.0)
    skipped = h.evaluate(opp("EURUSD"), 1.0983, 1.09838, get_spec("EURUSD"), 100_000.0, 100.0)
    skipped.rank = 7  # rang d'un tour précédent
    ranked = h.rank([losing_tf, good, skipped])
    assert ranked[0] is good and h.eligible(good)[0] and not h.eligible(losing_tf)[0]
    assert skipped.timing == SKIP and skipped.rank == 0 and skipped not in ranked


def test_too_few_trades_on_timeframe_is_not_tradable():
    perf = {"orderflow_absorption@H1": {"all": cell(3, 2, 3.2), "by_symbol_all": {}, "by_regime": {}, "by_symbol": {}}}
    h = OpportunityHunter(default_strategies(), perf, HunterConfig())
    o = h.evaluate(opp(tf="H1", strategy="orderflow_absorption"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    ok, why = h.eligible(o)
    assert o.ev_hist > 0.05 and not ok and "insuffisant" in why


def _rt_two_pairs(tmp_path, **kw):
    m1 = {s: make_m1(days=60, seed=k, base=b) for k, (s, b) in enumerate([("EURUSD", 1.10), ("GBPUSD", 1.27)])}
    start = m1["EURUSD"].index[0] + pd.Timedelta(days=45)
    br = PaperBroker(ReplayMarket(m1, start.to_pydatetime(), ("H1", "H4", "D1")), 10_000)

    class Eng:
        strategies, perf, meta = default_strategies(), PERF, None

    rt = AgentRuntime(br, Store(f"sqlite:///{tmp_path}/h.db"), Eng(), {"version": "t"}, symbols=["EURUSD", "GBPUSD"],
                      scan_tfs=["M15"], **kw)
    rt.running = True
    rt.connect()

    def fake_detect(symbol, tf, F, i, now, precomputed=None):
        px = br.tick(symbol).ask
        return [Opportunity(symbol, tf, "trend_trail", "BUY", px, px - 0.0040, px + 0.0120, 0.0, 70.0, ["test"],
                            "TRANSITION", now - timedelta(minutes=15), now, now + timedelta(hours=1)),
                Opportunity(symbol, tf, "momentum", "BUY", px, px - 0.0040, px + 0.0120, 0.0, 70.0, ["test"],
                            "TRANSITION", now - timedelta(minutes=15), now, now + timedelta(hours=1))]
    rt.hunter.detect = fake_detect
    return rt, br


def test_hourly_stats_count_unique_opportunities_and_reasons(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunt()
    assert rt.hunter_hourly(1)[0]["accepted"] == 1  # une entrée par cycle
    rt.hunt()  # cycle suivant : la 2e paire éligible est prise ; aucune opportunité comptée deux fois
    h = rt.hunter_hourly(1)[0]
    assert h["detected"] == 4 and h["evaluated"] == 4 and h["accepted"] == 2 and h["ignored"] == 2
    reasons = dict(h["reasons"])
    assert reasons.get("historique insuffisant (momentum@M15)") == 2  # momentum@M15 sans historique : jamais tradée
    assert rt.store.get("hunt_hourly")  # persistées en base (survivent au redémarrage)
    assert rt.hunter.tradable(["M15"]) == ["trend_trail@M15"]


def test_paused_agent_records_why_nothing_is_opened(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._halt("Limite hebdomadaire atteinte (6.10%)")
    rt.hunt()
    h = rt.hunter_hourly(1)[0]
    assert h["accepted"] == 0 and h["blocked"]
    assert any("arrêt de sécurité (Limite hebdomadaire" in r for r, _ in h["reasons"])
    assert not br.positions(None)


def test_weekly_limit_reset_also_lifts_the_pause(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._halt("Limite hebdomadaire atteinte (6.10%)")
    assert rt.paused and rt.halted
    rs = rt.store.get("risk_state") or {}
    rt.store.set("risk_state", {**rs, "week": "2000-W01", "day": "2000-01-01"})  # la semaine a changé
    rt._risk_limits(br.account())
    assert not rt.paused and not rt.halted


def test_restart_expires_pending_signals_left_in_database(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="manual", auto_trading=False)
    rt.hunt()
    assert len(rt.pending) == 1 and rt.store.signals(5, status="pending")
    assert rt.store.expire_pending("redémarrage de l'agent") == 1 and not rt.store.signals(5, status="pending")


def test_profile_switch_changes_hunter_and_risk_then_restores(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    assert rt.profile == "prudent" and rt.hunter.cfg.require_edge
    before = rt.risk.cfg.to_dict()
    msg = rt.set_profile("opportunites", "test")
    assert "Machine à opportunités" in msg and rt.profile == "opportunites"
    assert not rt.hunter.cfg.require_edge and rt.hunter.cfg.max_cost_r == 0.10 and rt.hunter.cfg.max_new_per_round == 3
    assert rt.risk.cfg.risk_per_trade_pct == 0.5 and rt.risk.cfg.max_open_positions == 6
    assert rt.store.get("runtime")["profile"] == "opportunites"  # survit au redémarrage
    ranked = rt.hunt()
    # sans exigence d'historique : momentum@M15 (aucune statistique) devient tradable si les frais restent faibles
    assert any(o.strategy == "momentum" and o.status in ("exécutée", "en attente de validation") for o in ranked) or \
        len(br.positions(None)) >= 2
    rt.set_profile("prudent", "test")
    assert rt.risk.cfg.to_dict() == before and rt.hunter.cfg.require_edge


def test_aggressive_profile_allowed_on_real_account_with_warning(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._is_demo = lambda: False
    msg = rt.set_profile("opportunites", "test")
    assert rt.profile == "opportunites" and "compte RÉEL" in msg
    assert any("compte RÉEL" in e["message"] for e in rt.store.events(5, category="contrôle"))


def test_asymmetric_filter_requires_big_target_or_trailing():
    h = OpportunityHunter(default_strategies(), PERF, HunterConfig(require_edge=False, min_payoff_rr=2.0, min_score=0))
    small = h.evaluate(opp(entry=1.1000, sl=1.0980, tp=1.1030), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    big = h.evaluate(opp(entry=1.1000, sl=1.0980, tp=1.1060), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    trail = h.evaluate(opp(entry=1.1000, sl=1.0980, tp=1.1030, trail=0.003), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    assert not h.eligible(small)[0] and "gain potentiel" in h.eligible(small)[1]
    assert h.eligible(big)[0] and h.eligible(trail)[0]


def test_profile_filters_timeframe_and_cost_share():
    h = OpportunityHunter(default_strategies(), PERF, HunterConfig(require_edge=False, min_score=0, max_cost_r=0.10,
                                                                   allowed_tfs=("H1", "M15")))
    m5 = h.evaluate(opp(tf="M5"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    assert not h.eligible(m5)[0] and "non tradée" in h.eligible(m5)[1]
    tight = h.evaluate(opp(tf="M15", entry=1.1000, sl=1.0995, tp=1.1015), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    wide = h.evaluate(opp(tf="M15", entry=1.1000, sl=1.0970, tp=1.1090), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0)
    assert tight.cost_r_now > 0.10 and not h.eligible(tight)[0] and "frais" in h.eligible(tight)[1]
    assert wide.cost_r_now < 0.10 and h.eligible(wide)[0]
