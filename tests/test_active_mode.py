"""Mode actif (essai libéré) : plusieurs positions à la fois mais jamais deux sur un même instrument, ~0,3 % par trade,
plus d'occasions (petits gains devises, prix parti jusqu'à 0,4 R, quotas 5), plus d'arrêt de la journée propre au mode actif (21/12), essai
jugé au bout de 7 jours (retour automatique si la moyenne est négative)."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.analysis.macro import MacroView
from forex_agent.brain.active import ActiveConfig, ActiveMode
from forex_agent.brain.present import PresentBrain, PresentConfig
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import AccountInfo, Position, Signal, Tick
from forex_agent.risk.engine import RiskConfig, RiskEngine, RiskState
from forex_agent.storage.db import Store
from forex_agent.symbols import value_per_price_unit
from tests.conftest import make_m1
from tests.test_agent_api import AlwaysBuy
from tests.test_present import TUE_10, opp

NOW = TUE_10


def active_brain() -> PresentBrain:
    b = PresentBrain([], PresentConfig())
    b.active = ActiveConfig()
    return b


def gold(ticket, direction="BUY"):
    return Position(ticket, "XAUUSD", direction, 0.05, 2900, 2890 if direction == "BUY" else 2910, 2920, NOW)


def gold_opp(family, direction="BUY"):
    return opp(symbol="XAUUSD", direction=direction, entry=2900.0, sl=2894.0 if direction == "BUY" else 2906.0,
               tp=2906.0 if direction == "BUY" else 2894.0, family=family)


# ---------- cerveau ----------
def test_never_two_positions_on_one_instrument_in_either_mode():
    for b in (active_brain(), PresentBrain([], PresentConfig())):
        for p in (gold(1), gold(1, "SELL")):
            ok, why = b.eligible(gold_opp("grand"), [p], {"petit": 1})
            assert not ok and "jamais deux" in why, "or déjà en position : pas de 2e position sur l'or"
        ok, _ = b.eligible(opp(symbol="EURJPY", entry=160.0, sl=159.5, tp=161.0), [gold(1)], {"petit": 1})
        assert ok, "un autre instrument peut s'ouvrir en même temps"


def test_active_mode_quota_and_currency_bets():
    b = active_brain()
    ok, why = b.eligible(gold_opp("moyen"), [], {"moyen": 5})
    assert not ok and "quota" in why
    ok, _ = b.eligible(gold_opp("moyen"), [], {"moyen": 4})
    assert ok, "quota de 5 par famille en mode actif"
    # or BUY + EURUSD BUY : 2 instruments contre le dollar ; mode normal : 2 au plus, mode actif : 4 (4 x 0,3 % < 1,5 %)
    pos = [gold(1), Position(3, "EURUSD", "BUY", 0.2, 1.10, 1.098, 1.104, NOW)]
    usdchf = opp(symbol="USDCHF", direction="SELL", entry=0.88, sl=0.882, tp=0.876)
    ok, why = PresentBrain([], PresentConfig()).eligible(usdchf, pos, {})
    assert not ok and "USD" in why, "mode normal : 2 au plus"
    pos.append(Position(4, "GBPUSD", "BUY", 0.2, 1.27, 1.268, 1.274, NOW))
    ok, why = b.eligible(usdchf, pos, {})
    assert ok, why
    pos.append(Position(5, "AUDUSD", "BUY", 0.2, 0.66, 0.659, 0.662, NOW))
    ok, why = b.eligible(usdchf, pos, {})
    assert not ok and "USD" in why, "un 5e pari contre le dollar : refusé"


def test_freed_trial_gives_more_chances_in_active_mode_only():
    from tests.test_present import TUE_15, _Bars, _Fixed, ev
    strategies = [_Fixed("momentum"), _Fixed("session_breakout")]
    normal, actif = PresentBrain(strategies, PresentConfig()), PresentBrain(strategies, PresentConfig())
    actif.active = ActiveConfig()
    assert not normal.detect("EURUSD", "M15", _Bars(TUE_15), 0, TUE_15), "mode normal : pas de petits gains devises"
    got = actif.detect("EURUSD", "M15", _Bars(TUE_15), 0, TUE_15)
    assert got and all(o.family == "petit" for o in got), "essai libéré : petits gains devises à Londres/New York"
    late = NOW.replace(hour=18)
    assert not actif.detect("EURUSD", "M15", _Bars(late), 0, late), "hors de Londres + New York"
    # prix déjà parti de 0,3 R vers l'objectif : trop tard en mode normal, encore pris pendant l'essai libéré
    o1, o2 = opp(), opp()
    ev(normal, o1, 1.1006, 1.10062)
    ev(actif, o2, 1.1006, 1.10062)
    assert o1.status == "écartée" and "trop tard" in o1.status_reason
    assert o2.status == "prête", o2.status_reason
    assert actif.new_per_round() == 3 and normal.new_per_round() == 2


def test_active_mode_signal_is_smaller_and_tagged():
    b = active_brain()
    o = opp(family="moyen")
    o.cost_r, o.tilt = 0.05, 0.0
    sig = b.to_signal(o, 1.0, MacroView(), NOW)
    assert sig.risk_scale == pytest.approx(0.6) and sig.analysis["mode"] == "actif"
    sig = b.to_signal(o, 0.5, MacroView(), NOW)            # discipline : taille ÷2 après une perte
    assert sig.risk_scale == pytest.approx(0.3)
    sig = PresentBrain([], PresentConfig()).to_signal(o, 1.0, MacroView(), NOW)
    assert sig.risk_scale == 1.0 and sig.analysis["mode"] == "normal"


# ---------- Risk Engine ----------
def vfn(spec, px):
    return value_per_price_unit(spec, px, "USD", {"USDJPY": 150.0})


def risk_eval(engine, positions, recent=None, strategy="test", tf="H1"):
    s = Signal("EURUSD", tf, "BUY", strategy, 1.1000, 1.0980, 1.1040, 70, 0.5, 2.0, 0.2, "RANGE", [], "", created_at=NOW)
    s.risk_scale = 0.6
    return engine.evaluate(s, AccountInfo(10_000, 10_000, 10_000), positions, Tick("EURUSD", 1.1, 1.10008, NOW),
                           RiskState(10_000, 10_000, 10_000), vfn, recent=recent, now=NOW)


def checks(rd):
    return {c.name: c.ok for c in rd.checks}


def test_risk_engine_never_allows_two_positions_on_one_instrument():
    e = RiskEngine()
    rd = risk_eval(e, [])
    assert rd.approved, rd.rejections
    assert rd.risk_pct == pytest.approx(0.3, abs=0.03), "mise du mode actif : environ 0,3 % du compte"
    for d in ("BUY", "SELL"):
        one = [Position(1, "EURUSD", d, 0.1, 1.10, 1.098 if d == "BUY" else 1.102, 1.104 if d == "BUY" else 1.096, NOW)]
        assert not checks(risk_eval(e, one))["Protection doublons"], "une position sur l'instrument suffit à refuser"
    nine = [Position(1, "GBPUSD", "BUY", 0.01, 1.27, 1.269, 1.272, NOW),
            Position(2, "AUDUSD", "BUY", 0.01, 0.66, 0.659, 0.662, NOW),
            Position(3, "NZDUSD", "BUY", 0.01, 0.60, 0.599, 0.602, NOW),
            Position(4, "XAUUSD", "BUY", 0.01, 2900, 2890, 2920, NOW),
            Position(5, "USDJPY", "SELL", 0.01, 150.0, 150.2, 149.6, NOW),
            Position(6, "XAGUSD", "BUY", 0.01, 62.0, 61.9, 62.2, NOW),
            Position(7, "USDCAD", "SELL", 0.01, 1.37, 1.371, 1.368, NOW),
            Position(8, "EURJPY", "BUY", 0.01, 160.0, 159.9, 160.2, NOW),
            Position(9, "USDCHF", "SELL", 0.01, 0.88, 0.881, 0.878, NOW)]
    assert checks(risk_eval(e, nine))["Positions simultanées"], "9 positions ouvertes : une 10e est permise"
    ten = nine + [Position(10, "NAS100", "BUY", 0.01, 21000, 20990, 21020, NOW)]
    assert not checks(risk_eval(e, ten))["Positions simultanées"], "au plus 10 positions (une par instrument)"
    prev = Signal("EURUSD", "H1", "BUY", "momentum", 1.1, 1.098, 1.104, 70, 0.5, 2.0, 0.2, "RANGE", [], "", created_at=NOW)
    prev.status = "executed"
    assert not checks(risk_eval(e, [], [prev], strategy="trend_breakout"))["Protection doublons"], "signal récent"


def test_saved_risk_settings_from_an_older_version_still_load():
    cfg = RiskConfig.from_dict({"risk_per_trade_pct": 0.4, "active_max_per_symbol": 5, "active_max_open_positions": 8,
                                "max_per_symbol": 3})
    assert cfg.risk_per_trade_pct == 0.4
    assert cfg.max_per_symbol == 1, "jamais deux fois le même instrument : ne se règle pas"


# ---------- la journée et l'essai ----------
def closed_trade(pnl, when, r=None, mode="actif"):
    return {"pnl": pnl, "pnl_r": r if r is not None else pnl / 30, "close_time": when.isoformat(),
            "open_time": when.isoformat(),
            "analysis": {"family": "moyen", "mode": mode}}


def test_no_day_stop_by_default_but_thresholds_still_work():
    """Choix de l'utilisateur : plus d'arrêt côté gains (20/12, avant +3 R) ni côté pertes (21/12, avant -2 R)."""
    m = ActiveMode(True)
    m.begin(NOW)
    assert m.cfg.day_win_r == 0 and m.cfg.day_loss_r == 0 and m.cfg.day_limits() == ""
    yesterday = NOW - timedelta(days=1)
    assert m.day_stop([closed_trade(-100, yesterday), closed_trade(20, NOW)], NOW, 30) == ""
    assert m.day_stop([closed_trade(20, NOW), closed_trade(12, NOW)], NOW, 30) == "", "+1 R : la journée continue"
    assert m.day_stop([closed_trade(50, NOW), closed_trade(42, NOW)], NOW, 30) == "", "+3 R : plus d'arrêt (20/12)"
    assert m.day_stop([closed_trade(-30, NOW), closed_trade(-31, NOW)], NOW, 30) == "", "-2 R : plus d'arrêt (21/12)"
    assert m.day_stop([closed_trade(-150, NOW)], NOW, 30) == "", "-5 R : seul le Risk Engine (-3 %/jour) arrête"
    assert m.day["r"] == pytest.approx(-5.0, abs=0.01), "le résultat du jour reste suivi et affiché"
    m.cfg.day_win_r, m.cfg.day_loss_r = 3.0, 2.0     # remis si on le veut un jour
    assert m.cfg.day_limits() == "+3 R ou -2 R"
    assert "gagnante" in m.day_stop([closed_trade(50, NOW), closed_trade(42, NOW)], NOW, 30)
    assert "perdante" in m.day_stop([closed_trade(-30, NOW), closed_trade(-31, NOW)], NOW, 30)
    assert m.day["r"] == pytest.approx(-61 / 30, abs=0.01)


def test_trial_is_judged_with_conditions_fixed_in_advance():
    t0 = NOW
    m = ActiveMode(True)
    assert m.begin(t0) == "lancé" and not m.begin(t0 + timedelta(days=1)), "l'essai ne commence qu'une fois"
    assert m.on
    losers = [closed_trade(-6, t0, r=-0.2) for _ in range(80)]
    assert m.judge(losers, t0 + timedelta(days=6)) == "", "80 trades en 6 jours : l'essai dure 7 jours quoi qu'il arrive"
    assert m.judge(losers[:9], t0 + timedelta(days=8)) == "", "7 jours mais moins de 10 trades : on attend"
    msg = m.judge(losers + [closed_trade(50, t0, r=1.0, mode="normal")], t0 + timedelta(days=7))
    assert "retour automatique" in msg and not m.on and m.state["status"] == "arrêté"
    assert m.progress["n"] == 80, "seuls les trades du mode actif comptent"
    k = ActiveMode(True)
    k.begin(t0)
    msg = k.judge([closed_trade(9, t0, r=0.3) for _ in range(12)], t0 + timedelta(days=7))
    assert "gardé" in msg and k.on and k.state["status"] == "gardé"
    assert k.judge([], t0 + timedelta(days=60)) == "", "jugé une seule fois"
    assert not ActiveMode(False, {"status": "essai"}).on, "FXA_ACTIVE_MODE=false : mode normal"


def test_trial_starts_again_when_the_rules_change():
    t0 = NOW
    old = {"since": (t0 - timedelta(days=10)).isoformat(), "status": "arrêté", "verdict": "ancienne règle"}
    m = ActiveMode(True, old)
    assert m.begin(t0) == "relancé" and m.on and m.state["rules"] == m.cfg.rules
    before = [closed_trade(-6, t0 - timedelta(days=2), r=-0.2) for _ in range(5)]
    after = [closed_trade(9, t0 + timedelta(hours=k), r=0.3) for k in range(2)]
    assert m.measure(before + after, t0 + timedelta(days=1))["n"] == 2, "seuls les trades ouverts depuis comptent"
    assert not ActiveMode(True, dict(m.state)).begin(t0 + timedelta(days=1)), "mêmes règles : l'essai continue"


# ---------- dans la boucle ----------
@pytest.fixture()
def rt_active(tmp_path):
    m1 = make_m1(days=60, seed=3)
    start = m1.index[0] + pd.Timedelta(days=45)
    broker = PaperBroker(ReplayMarket({"EURUSD": m1}, start.to_pydatetime(), tfs=("H1", "H4", "D1")), 10_000)
    store = Store(f"sqlite:///{tmp_path}/t.db")
    brain = PresentBrain([AlwaysBuy(), AlwaysBuy(name="trend_breakout")],
                         PresentConfig(trade_tfs=("H1",), priority_symbols=()))
    r = AgentRuntime(broker, store, brain, symbols=["EURUSD"], scan_tfs=["H1"], sim_minutes_per_cycle=60,
                     auto_trading=True, active_mode=True)
    r.start(background=False)
    return r


def test_loop_opens_one_position_per_instrument_with_small_size(rt_active):
    rt = rt_active
    assert (rt.store.get("active_mode") or {}).get("status") == "essai"
    assert any("essai lancé" in e["message"] for e in rt.store.events(50, category="system"))
    assert rt.discipline.cfg.loss_pause_min == 20 and rt.discipline.cfg.strategy_stop_losses == 3, "discipline courte"
    rt.cycle()
    rt.cycle()
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1, "deux recettes d'accord sur EURUSD : une seule position quand même"
    trades = rt.store.trades(status="open")
    assert all(t["analysis"]["mode"] == "actif" and t["risk_pct"] == pytest.approx(0.3, abs=0.05) for t in trades)
    assert rt.status()["active_mode"]["on"]


def test_no_daily_limit_on_gains_or_losses(rt_active):
    """Choix de l'utilisateur : plus d'arrêt de la journée côté gains (20/12, avant +3 R) ni côté pertes (21/12,
    avant -2 R). La limite journalière du Risk Engine reste (tests/test_risk.py)."""
    rt = rt_active
    assert rt.active.cfg.day_win_r == 0 and rt.active.cfg.day_loss_r == 0
    assert rt.active.day_stop([{"pnl": 500.0, "close_time": rt.clock().isoformat()}], rt.clock(), 30.0) == ""
    assert rt.active.day_stop([{"pnl": -60.0, "close_time": rt.clock().isoformat()}], rt.clock(), 30.0) == ""
    assert rt.risk.cfg.max_daily_loss_pct == 3.0


def test_loop_stops_new_entries_once_the_day_is_won(rt_active):
    """Le seuil côté gains reste possible si on le remet (ActiveConfig.day_win_r > 0)."""
    rt = rt_active
    rt.active.cfg.day_win_r = 3.0
    rt.broker.market.advance(10 * 60)   # jeudi 10 h UTC
    now = rt.clock()
    rt.store.open_trade(ticket=99, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1", volume=0.1,
                        entry_price=1.1, sl=1.09, tp=1.12, open_time=now - timedelta(hours=3), status="closed",
                        close_time=now - timedelta(hours=1), close_reason="tp", pnl=95.0, pnl_r=3.17, risk_amount=30.0,
                        analysis={"family": "moyen", "mode": "actif"})
    rt.cycle()
    assert not rt.broker.positions(rt.magic), "+3 R réalisés aujourd'hui : plus de nouvelle position"
    assert any("journée gagnante" in (o.get("reason") or "") for o in rt.opportunity_board())
    assert any("Mode actif : journée gagnante" in e["message"] for e in rt.store.events(50, category="discipline"))


def test_negative_trial_returns_to_normal_settings(rt_active):
    rt = rt_active
    rt.active.state["since"] = (rt.clock() - timedelta(days=8)).isoformat()
    old = rt.clock() - timedelta(days=5)   # trades ouverts depuis le début de l'essai
    for k in range(40):
        rt.store.open_trade(ticket=1000 + k, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1",
                            volume=0.1, entry_price=1.1, sl=1.09, tp=1.12, open_time=old, status="closed",
                            close_time=old, pnl=-6.0, pnl_r=-0.2, risk_amount=30.0,
                            analysis={"family": "moyen", "mode": "actif"})
    rt.cycle()
    assert (rt.store.get("active_mode") or {}).get("status") == "arrêté" and not rt.active.on
    assert rt.brain.active is None
    assert rt.discipline.cfg.loss_pause_min == 45 and rt.discipline.cfg.strategy_stop_losses == 2, "discipline normale"
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1, "retour au mode normal : une seule position par instrument"
    assert rt.store.trade_by_ticket(pos[0].ticket)["analysis"]["mode"] == "normal"
    assert any("retour automatique" in e["message"] for e in rt.store.events(50, category="system"))
