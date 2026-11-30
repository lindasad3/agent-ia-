"""Opportunity Hunter + cerveau adaptatif : classement global, espérance au prix actuel, décision (Thompson /
prudent), apprentissage en direct, garde-fous du présent, intégration à l'agent."""
import statistics
from datetime import datetime, timedelta, timezone

import pandas as pd

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.brain.bandit import LiveLearner, draw_z, p_positive, posterior
from forex_agent.brain.hunter import (ENTER, SKIP, WAIT_CONFIRM, WAIT_PULLBACK, WAIT_SPREAD, HunterConfig, Opportunity,
                                      OpportunityHunter)
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import AccountInfo, Signal, Tick
from forex_agent.risk.engine import RiskConfig, RiskEngine, RiskState
from forex_agent.storage.db import Store
from forex_agent.strategies.library import default_strategies
from forex_agent.symbols import get_spec, value_per_price_unit
from tests.conftest import make_m1

NOW = datetime(2025, 3, 3, 10, tzinfo=timezone.utc)


def cell(n, wins, sum_r):
    return {"n": n, "wins": wins, "sum_r": sum_r}


PERF = {  # trend_trail en M15 : très bon sur GBPUSD, moyen sur EURUSD ; momentum@M15 : aucun historique
    "trend_trail@M15": {"by_symbol_all": {"EURUSD": cell(80, 36, 6.0), "GBPUSD": cell(80, 40, 24.0)},
                        "by_regime": {"TRANSITION": cell(160, 76, 30.0)}, "by_symbol": {}},
    "smc_sweep@M5": {"all": cell(5000, 1500, -1350.0), "by_symbol_all": {}, "by_regime": {}, "by_symbol": {}},
}


def opp(symbol="EURUSD", tf="M15", strategy="trend_trail", direction="BUY", entry=1.1000, sl=1.0980, tp=1.1060, trail=0.0):
    from forex_agent.analysis.features import TF_MINUTES
    return Opportunity(symbol, tf, strategy, direction, entry, sl, tp, trail, 70.0, ["test"], "TRANSITION",
                       NOW - timedelta(minutes=TF_MINUTES[tf]), NOW, NOW + timedelta(hours=1))


def hunter(**kw):
    return OpportunityHunter(default_strategies(), PERF, HunterConfig(**{"mode": "prudent", **kw}))


def ev(o, bid, spread=0.00008, ctx=None, h=None):
    h = h or hunter(use_timing=True)
    return h.evaluate(o, bid, bid + spread, get_spec(o.symbol), 100_000.0, 100.0, ctx=ctx, now=NOW)


# ----------------------------------------------------------------------------- bandit
def test_posterior_mixes_capped_history_with_live_results():
    mu, sd = posterior(-0.2, 50, 0, 0.0, 1.2)
    assert mu == -0.2 and abs(sd - 1.2 / 50 ** 0.5) < 1e-12
    mu2, sd2 = posterior(-0.2, 50, 50, 50 * 0.4, 1.2)  # 50 trades réels à +0,4 R : l'historique ne pèse plus que moitié
    assert abs(mu2 - 0.1) < 1e-12 and sd2 < sd
    assert p_positive(0.0, 0.2) == 0.5 and p_positive(0.3, 0.1) > 0.99


def test_thompson_draw_is_stable_per_opportunity_and_standard_normal():
    assert draw_z("abc") == draw_z("abc")
    zs = [draw_z(f"opp{k}") for k in range(4000)]
    assert abs(statistics.mean(zs)) < 0.06 and abs(statistics.pstdev(zs) - 1) < 0.05


def test_live_learner_forgets_old_results():
    ln = LiveLearner(half_life_days=60)
    ln.add("x@H1", 1.0, NOW - timedelta(days=60))
    ln.add("x@H1", 1.0, NOW)
    n, s, k = ln.stats("x@H1", NOW)
    assert k == 2 and abs(n - 1.5) < 1e-9 and abs(s - 1.5) < 1e-9
    ln.rebuild([{"strategy": "x", "timeframe": "H1", "pnl_r": -1.0, "close_time": NOW.isoformat(), "source": "agent"},
                {"strategy": "x", "timeframe": "H1", "pnl_r": 5.0, "close_time": NOW.isoformat(), "source": "externe"}])
    assert ln.stats("x@H1", NOW)[2] == 1  # seuls les trades de l'agent apprennent


def test_adaptive_plays_each_strategy_as_often_as_its_confidence():
    """Exploration : une stratégie perdante sur l'historique est encore testée, à la fréquence de sa confiance."""
    h = OpportunityHunter(default_strategies(), PERF, HunterConfig(mode="adaptive", max_cost_r=0.0))
    taken, confs = 0, []
    for k in range(600):
        o = opp(tf="M5", strategy="smc_sweep")
        o.id = f"t{k}"
        h.evaluate(o, 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
        taken += h.eligible(o)[0]
        confs.append(o.p_edge)
    conf = statistics.mean(confs)
    assert 0.02 < conf < 0.25 and abs(taken / 600 - conf) < 0.05
    o = opp(tf="M5", strategy="smc_sweep")
    h.evaluate(o, 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    if o.decision != "écartée":
        assert o.decision == "tester" and o.risk_frac < 0.5  # un test se fait petit


def test_live_results_change_the_decision():
    """Le présent prime : des gains réels rendent confiante une stratégie perdante sur l'historique, et l'inverse."""
    h = hunter()
    losing = h.evaluate(opp(tf="M5", strategy="smc_sweep"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    assert losing.p_edge < 0.2 and not h.eligible(losing)[0]
    for k in range(80):
        h.learner.add("smc_sweep@M5", 0.8, NOW - timedelta(hours=k))
    again = h.evaluate(opp(tf="M5", strategy="smc_sweep"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    assert again.p_edge > 0.9 and again.n_live == 80 and h.eligible(again)[0] and again.risk_frac == 1.0
    good = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, h=h)
    assert h.eligible(good)[0]
    for k in range(120):
        h.learner.add("trend_trail@M15", -1.0, NOW - timedelta(hours=k))
    bad = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, h=h)
    assert bad.p_edge < 0.01 and not h.eligible(bad)[0] and "confiance" in h.eligible(bad)[1]


def test_unknown_strategy_starts_uncertain():
    o = ev(opp(tf="M15", strategy="momentum"), 1.1000)
    assert o.n_hist == 0 and 0.3 < o.p_edge < 0.5 and o.sd_post > 0.4


# ----------------------------------------------------------------------------- évaluation au prix actuel
def test_global_ranking_across_pairs_by_net_expectancy():
    h = hunter()
    a = h.evaluate(opp("EURUSD"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    b = h.evaluate(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, 1.27012, get_spec("GBPUSD"), 100_000.0, 100.0, now=NOW)
    ranked = h.rank([a, b])
    assert ranked[0].symbol == "GBPUSD" and ranked[0].rank == 1 and ranked[0].ev_now > ranked[1].ev_now
    assert ranked[0].expected_gain > 0


def test_wide_spread_reduces_net_expectancy_and_waits():
    normal = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, spread=0.00012)
    wide = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, spread=0.0006)
    assert wide.ev_now < normal.ev_now and wide.cost_r_now > normal.cost_r_now
    assert wide.timing == WAIT_SPREAD and normal.timing == ENTER


def test_costs_too_heavy_for_the_stop_are_refused():
    h = hunter(max_cost_r=0.10)
    tight = ev(opp(entry=1.1000, sl=1.0995, tp=1.1015), 1.1000, h=h)
    wide = ev(opp(entry=1.1000, sl=1.0970, tp=1.1090), 1.1000, h=h)
    assert tight.cost_r_now > 0.10 and not h.eligible(tight)[0] and "frais" in h.eligible(tight)[1]
    assert wide.cost_r_now < 0.10


def test_timing_rules_when_enabled():
    chased = ev(opp(), 1.1020)  # 1/3 du chemin vers l'objectif déjà parcouru
    assert chased.timing == WAIT_PULLBACK and chased.limit_price == 1.1000
    assert ev(opp(), 1.0983).timing == SKIP
    ctx = {"ema20": 1.0990, "atr": 0.0005, "open": 1.1001, "close": 1.1000, "time": pd.Timestamp(NOW)}
    stretched = ev(opp(), 1.1000, ctx=ctx)
    assert stretched.timing == WAIT_PULLBACK and stretched.limit_price < 1.1000
    ctx2 = {"ema20": 1.1000, "atr": 0.0005, "open": 1.1006, "close": 1.1000, "time": pd.Timestamp(NOW)}
    assert ev(opp(), 1.1000, ctx=ctx2).timing == WAIT_CONFIRM


def test_default_enters_immediately_only_close_to_the_signal():
    h = hunter(use_timing=False)
    o = ev(opp(), 1.1003, h=h)  # +0,15 R : encore près du signal
    assert o.timing == ENTER and o.limit_price is None
    late = ev(opp(), 1.1020, h=h)  # +1 R vers l'objectif : trop tard
    assert late.timing == SKIP and "trop tard" in late.timing_reason and late.decision == "écartée"
    assert ev(opp(), 1.0983, h=h).timing == SKIP  # la protection « trop près du stop » reste active


def test_falling_knife_is_never_rewarded():
    """Leçon du 30/11/2026 : un prix qui file vers le stop après le signal ne rend pas l'opportunité meilleure."""
    h = hunter(use_timing=False)
    at_signal = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, h=h)
    knife = ev(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2692, h=h)  # −0,4 R depuis le signal
    assert knife.rr_now > at_signal.rr_now  # le R/R « paraît » meilleur…
    assert knife.ev_now <= at_signal.ev_now + 1e-9  # …mais l'espérance n'est jamais gonflée
    assert knife.timing == SKIP and "vers le stop" in knife.timing_reason and knife.decision == "écartée"


def test_stale_signal_is_not_traded():
    h = hunter(use_timing=False)
    o = h.evaluate(opp(), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW + timedelta(minutes=40))
    assert o.timing == SKIP and "périmé" in o.timing_reason


def test_m5_is_observed_not_traded_in_the_profiles():
    h = OpportunityHunter(default_strategies(), PERF, HunterConfig(mode="adaptive", trade_tfs=("M15", "H1", "H4")))
    o = h.evaluate(opp(tf="M5", strategy="smc_sweep"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    ok, why = h.eligible(o)
    assert not ok and "observée seulement" in why


def test_conflicting_directions_on_same_pair():
    h = hunter()
    a = h.evaluate(opp("EURUSD", direction="BUY"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    b = h.evaluate(opp("EURUSD", direction="SELL", entry=1.1000, sl=1.1020, tp=1.0940), 1.1000, 1.10008,
                   get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    h.rank([a, b])
    assert a.status == "rejetée" and b.status == "rejetée"


def test_decided_opportunities_rank_first_and_skipped_have_no_rank():
    h = hunter()
    bad = h.evaluate(opp("USDJPY", tf="M5", strategy="smc_sweep", entry=150.0, sl=149.8, tp=150.6), 150.0, 150.01,
                     get_spec("USDJPY"), 100_000.0, 100.0, now=NOW)
    good = h.evaluate(opp("GBPUSD", entry=1.2700, sl=1.2680, tp=1.2760), 1.2700, 1.27012, get_spec("GBPUSD"), 100_000.0, 100.0, now=NOW)
    skipped = h.evaluate(opp("EURUSD"), 1.0983, 1.09838, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    skipped.rank = 7
    ranked = h.rank([bad, good, skipped])
    assert ranked[0] is good and h.eligible(good)[0] and not h.eligible(bad)[0]
    assert skipped.timing == SKIP and skipped.rank == 0 and skipped not in ranked


def test_risk_engine_sizes_by_requested_confidence_and_never_above_max():
    eng = RiskEngine(RiskConfig(risk_per_trade_pct=1.0, min_score=0, min_rr=1.0))
    acct, tick = AccountInfo(10_000, 10_000, 10_000), Tick("EURUSD", 1.1000, 1.10008, NOW)
    vols = {}
    for scale in (0.25, 1.0, 3.0):
        s = Signal("EURUSD", "H1", "BUY", "trend_trail", 1.10008, 1.0960, 1.1100, 70, 0.5, 2.0, 0.1, "TRANSITION", [], "",
                   created_at=NOW, risk_scale=scale)
        d = eng.evaluate(s, acct, [], tick, RiskState(10_000, 10_000, 10_000), lambda sp, px: value_per_price_unit(sp, px),
                         spec=get_spec("EURUSD"), now=NOW)
        vols[scale] = d.volume
    assert vols[0.25] < vols[1.0] and vols[3.0] == vols[1.0]  # le cerveau peut réduire, jamais dépasser le maximum


# ----------------------------------------------------------------------------- intégration agent
def _rt_two_pairs(tmp_path, profile="prudent", **kw):
    m1 = {s: make_m1(days=60, seed=k, base=b) for k, (s, b) in enumerate([("EURUSD", 1.10), ("GBPUSD", 1.27)])}
    start = m1["EURUSD"].index[0] + pd.Timedelta(days=45)
    br = PaperBroker(ReplayMarket(m1, start.to_pydatetime(), ("H1", "H4", "D1")), 10_000)

    class Eng:
        strategies, perf, meta = default_strategies(), PERF, None

    rt = AgentRuntime(br, Store(f"sqlite:///{tmp_path}/h.db"), Eng(), {"version": "t"}, symbols=["EURUSD", "GBPUSD"],
                      scan_tfs=["M15"], **kw)
    rt.running = True
    rt.connect()
    rt.set_profile(profile, "test")

    def fake_detect(symbol, tf, F, i, now, precomputed=None):
        px = br.tick(symbol).ask
        return [Opportunity(symbol, tf, "trend_trail", "BUY", px, px - 0.0040, px + 0.0120, 0.0, 70.0, ["test"],
                            "TRANSITION", now - timedelta(minutes=15), now, now + timedelta(hours=1)),
                Opportunity(symbol, tf, "momentum", "BUY", px, px - 0.0040, px + 0.0120, 0.0, 70.0, ["test"],
                            "TRANSITION", now - timedelta(minutes=15), now, now + timedelta(hours=1))]
    rt.hunter.detect = fake_detect
    return rt, br


def test_runtime_hunt_takes_the_best_pair_first(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunter.cfg.max_new_per_round = 1
    ranked = rt.hunt()
    assert ranked[0].symbol == "GBPUSD"
    pos = br.positions(None)
    assert len(pos) == 1 and pos[0].symbol == "GBPUSD"  # la meilleure, pas la première de la liste
    t = rt.store.trades(status="open")[0]
    assert t["timeframe"] == "M15" and "Décision : EXPLOITER" in (t["analysis"] or {}).get("explanation", "")
    assert t["analysis"]["profile"] == "prudent"


def test_hourly_stats_count_unique_opportunities_and_reasons(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunt()
    rt.hunt()  # réévaluation au cycle suivant : aucune opportunité comptée deux fois
    h = rt.hunter_hourly(1)[0]
    assert h["detected"] == 4 and h["evaluated"] == 4 and h["accepted"] == 2 and h["ignored"] == 2
    assert dict(h["reasons"]).get("confiance insuffisante (profil prudent)") == 2  # momentum : aucun historique
    assert rt.store.get("hunt_hourly")


def test_observation_only_without_validated_model_on_real_account(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True, trading_allowed=False)
    rt.hunt()
    assert not br.positions(None)
    assert any("observation seulement" in r for r, _ in rt.hunter_hourly(1)[0]["reasons"])


def test_paused_agent_records_why_nothing_is_opened(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._halt("Limite hebdomadaire atteinte (6.10%)")
    rt.hunt()
    h = rt.hunter_hourly(1)[0]
    assert h["accepted"] == 0 and h["blocked"] and not br.positions(None)
    assert any("arrêt de sécurité (Limite hebdomadaire" in r for r, _ in h["reasons"])


def test_weekly_limit_reset_also_lifts_the_pause(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._halt("Limite hebdomadaire atteinte (6.10%)")
    rs = rt.store.get("risk_state") or {}
    rt.store.set("risk_state", {**rs, "week": "2000-W01", "day": "2000-01-01"})
    rt._risk_limits(br.account())
    assert not rt.paused and not rt.halted


def test_restart_expires_pending_signals_left_in_database(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="manual", auto_trading=False)
    rt.hunt()
    assert rt.pending and rt.store.signals(5, status="pending")
    assert rt.store.expire_pending("redémarrage de l'agent") >= 1 and not rt.store.signals(5, status="pending")


def test_profiles_adaptive_by_default_prudent_on_demand_and_legacy_names(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, profile="adaptatif", mode="auto", auto_trading=True)
    assert rt.profile == "adaptatif" and rt.hunter.cfg.mode == "adaptive"
    assert rt.risk.cfg.max_open_positions == 8 and rt.risk.cfg.sl_limit("EURUSD") == 300.0
    rt.set_profile("prudent", "test")
    assert rt.hunter.cfg.mode == "prudent" and rt.store.get("runtime")["profile"] == "prudent"
    assert "Adaptatif" in rt.set_profile("opportunites", "test") and rt.profile == "adaptatif"  # ancien nom


def test_first_start_of_the_adaptive_brain_switches_profile_once(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)  # profil prudent choisi
    rt.store.set("brain_version", None)
    rt.start(background=False)
    assert rt.profile == "adaptatif" and rt.store.get("brain_version") == "adaptatif-3"
    rt.set_profile("prudent", "utilisateur")
    rt.start(background=False)
    assert rt.profile == "prudent"  # le choix de l'utilisateur est ensuite respecté
    # mise à jour depuis la 1re version du cerveau : profil conservé, nouvelles limites (indices) appliquées
    rt.store.set("brain_version", "adaptatif-1")
    rt.risk.cfg.max_sl_pips = {"DEFAULT": 300.0}
    rt.start(background=False)
    assert rt.profile == "prudent" and rt.risk.cfg.sl_limit("NAS100") == 2000.0
    rt.stop()


def test_profile_allowed_on_real_account_with_warning(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt._is_demo = lambda: False
    msg = rt.set_profile("adaptatif", "test")
    assert rt.profile == "adaptatif" and "compte RÉEL" in msg


def test_small_requested_size_uses_min_lot_within_max_risk():
    eng = RiskEngine(RiskConfig(risk_per_trade_pct=0.5, min_score=0, min_rr=1.0, max_sl_pips={"DEFAULT": 3000.0}))
    acct, tick = AccountInfo(10_000, 10_000, 10_000), Tick("XAUUSD", 2000.0, 2000.3, NOW)
    s = Signal("XAUUSD", "H4", "BUY", "trend_trail", 2000.3, 1960.0, 2100.0, 70, 0.5, 3.0, 0.1, "TRANSITION", [], "",
               created_at=NOW, risk_scale=0.15)  # 0,075 % = 7,5 alors que 0,01 lot risque 40 (0,40 % <= 0,5 %)
    d = eng.evaluate(s, acct, [], tick, RiskState(10_000, 10_000, 10_000), lambda sp, px: value_per_price_unit(sp, px),
                     spec=get_spec("XAUUSD"), now=NOW)
    assert d.approved and d.volume == get_spec("XAUUSD").min_lot and d.risk_pct <= 0.5

    s2 = Signal("XAUUSD", "H4", "BUY", "trend_trail", 2000.3, 1900.0, 2200.0, 70, 0.5, 2.0, 0.1, "TRANSITION", [], "",
                created_at=NOW, risk_scale=0.15)  # 0,01 lot risquerait 1 % > 0,5 % : refus
    d2 = eng.evaluate(s2, acct, [], tick, RiskState(10_000, 10_000, 10_000), lambda sp, px: value_per_price_unit(sp, px),
                      spec=get_spec("XAUUSD"), now=NOW)
    assert not d2.approved


def test_thought_journal_explains_each_decision_once(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunt()
    rt.hunt()  # même situation : rien de nouveau à journaliser
    th = rt.store.events(50, category="réflexion")
    assert len(th) == 4  # 2 paires × 2 stratégies, une ligne chacune
    orders = [t for t in th if t["data"]["outcome"] == "ordre"]
    assert len(orders) == 2 and all("✅ ordre exécuté" in t["message"] and "historique" in t["message"] for t in orders)
    out = [t for t in th if t["data"]["outcome"] == "écartée"]
    assert out and all("ÉCARTÉE" in t["message"] and "aucun historique" in t["message"] for t in out)
    assert {"confidence", "ev", "theta", "size", "live_n"} <= set(orders[0]["data"])


def test_behaviour_gauges_tell_if_the_agent_overdoes_it(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunt()
    b = rt.behaviour()
    assert b["verdict"] in ("normal", "soutenu", "à surveiller") and b["today"]["orders"] == 2
    labels = {g["label"]: g for g in b["gauges"]}
    assert labels["Positions ouvertes"]["value"] == 2 and labels["Positions ouvertes"]["limit"] == 8
    assert 0 < labels["Risque ouvert"]["value"] <= rt.risk.cfg.max_total_risk_pct
    rt._halt("Limite journalière atteinte (3.10%)")
    assert rt.behaviour()["verdict"] == "bloqué par sécurité"


def test_on_demand_test_order_takes_best_opportunity_at_minimum_size(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    assert "Aucune opportunité" in rt.force_best("test")  # rien encore détecté
    rt.paused = True
    rt.hunt()  # détection et évaluation, mais entrées bloquées
    assert not br.positions(None)
    rt.paused = False
    msg = rt.force_best("test")
    pos = br.positions(None)
    assert "Ordre de test exécuté" in msg and len(pos) == 1 and pos[0].symbol == "GBPUSD"
    t = rt.store.trades(status="open")[0]
    assert t["risk_pct"] <= rt.risk.cfg.risk_per_trade_pct * rt.hunter.cfg.risk_floor * 1.5 + 1e-9  # taille minimale
    assert any("ordre de TEST" in e["message"] for e in rt.store.events(10, category="réflexion"))
    rt._halt("Arrêt d'urgence test")
    assert "Risk Engine" in rt.force_best("test") or "Aucune" in rt.force_best("test")  # la sécurité s'applique toujours


def test_priority_instruments_explored_first_and_fx_only_on_clear_opportunities():
    perf = {"smc_sweep@M15": {"all": cell(400, 140, -20.0), "by_symbol_all": {}, "by_regime": {}, "by_symbol": {}}}
    h = OpportunityHunter(default_strategies(), perf, HunterConfig(mode="adaptive", max_cost_r=0.0,
                                                                   priority_symbols=("XAUUSD", "NAS100")))
    gold_taken = fx_taken = 0
    for k in range(300):
        g = opp("XAUUSD", strategy="smc_sweep", entry=2000.0, sl=1990.0, tp=2030.0)
        g.id = f"g{k}"
        h.evaluate(g, 2000.0, 2000.25, get_spec("XAUUSD"), 100.0, 100.0, now=NOW)
        gold_taken += h.eligible(g)[0]
        f = opp("EURUSD", strategy="smc_sweep")
        f.id = f"f{k}"
        h.evaluate(f, 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
        ok, why = h.eligible(f)
        fx_taken += ok
    assert 0.2 < gold_taken / 300 < 0.6  # prioritaire : testé à hauteur de sa confiance
    assert fx_taken == 0 and "instrument secondaire" in why  # devise : seulement si l'opportunité est claire
    for k in range(60):
        h.learner.add("smc_sweep@M15", 0.9, NOW - timedelta(hours=k))
    f = h.evaluate(opp("EURUSD", strategy="smc_sweep"), 1.1000, 1.10008, get_spec("EURUSD"), 100_000.0, 100.0, now=NOW)
    assert h.eligible(f)[0]  # devenue claire grâce aux résultats réels : la devise est jouée
    g = h.evaluate(opp("XAUUSD", strategy="smc_sweep", entry=2000.0, sl=1990.0, tp=2030.0), 2000.0, 2000.25,
                   get_spec("XAUUSD"), 100.0, 100.0, now=NOW)
    g.decision, f.decision = "exploiter", "exploiter"
    assert h.rank([f, g])[0].symbol == "XAUUSD"  # à décision égale, le prioritaire passe devant


def test_instrument_missing_at_broker_is_dropped_once_with_instructions(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    br.missing_symbols = ["NAS100"]
    rt.symbols = rt.symbols + ["NAS100"]
    rt.start(background=False)
    assert "NAS100" not in rt.symbols
    assert any("NAS100" in e["message"] and "FXA_MT5_SYMBOL_MAP" in e["message"] for e in rt.store.events(20))
    rt.stop()


def test_priority_instruments_show_watch_lines_and_data_problems(tmp_path):
    rt, br = _rt_two_pairs(tmp_path, mode="auto", auto_trading=True)
    rt.hunter.cfg.priority_symbols = ("EURUSD",)
    rt.hunter.detect = lambda symbol, tf, F, i, now, precomputed=None: []  # aucun signal
    real_bars = br.bars

    def bars(sym, tf, n):
        if sym == "GBPUSD":
            raise ConnectionError("symbole indisponible")
        return real_bars(sym, tf, n)
    br.bars = bars
    rt.hunt()
    th = rt.store.events(20, category="réflexion")
    veille = [t for t in th if t["data"]["outcome"] == "veille"]
    assert len(veille) == 1 and veille[0]["data"]["symbol"] == "EURUSD" and "aucune configuration" in veille[0]["message"]
    assert any("GBPUSD M15 : pas de bougies" in e["message"] for e in rt.store.events(20, category="hunter"))
    rt.hunter.cfg.priority_symbols = ("EURUSD", "GBPUSD")
    rt._data_alerts.clear()
    rt.hunt()
    assert any(t["data"]["outcome"] == "données" and t["data"]["symbol"] == "GBPUSD"
               for t in rt.store.events(20, category="réflexion"))
    rt.hunt()  # même bougie : pas de nouvelle ligne de veille, alerte données au plus 1 fois par heure
    assert len([t for t in rt.store.events(50, category="réflexion") if t["data"]["outcome"] in ("veille", "données")]) == 2
