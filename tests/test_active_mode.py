"""Mode actif : 3 positions par instrument (familles différentes, même sens), ~0,3 % par trade, arrêt de la journée
à +1 R / -2 R, essai jugé avec des conditions fixées à l'avance (retour automatique si la moyenne est négative)."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.analysis.macro import MacroView
from forex_agent.brain.active import ActiveConfig, ActiveMode
from forex_agent.brain.present import PresentBrain, PresentConfig
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import AccountInfo, Position, Signal, Tick
from forex_agent.risk.engine import RiskEngine, RiskState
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
def test_active_mode_stacks_families_on_one_instrument_same_direction_only():
    b = active_brain()
    pos, fams = [gold(1)], {1: "petit"}
    ok, _ = b.eligible(gold_opp("moyen"), pos, {"petit": 1}, fams)
    assert ok, "un moyen s'ajoute au petit sur l'or, dans le même sens"
    ok, why = b.eligible(gold_opp("petit"), pos, {"petit": 1}, fams)
    assert not ok and "Petit gain" in why
    ok, why = b.eligible(gold_opp("moyen", "SELL"), pos, {"petit": 1}, fams)
    assert not ok and "sens inverse" in why
    ok, why = b.eligible(gold_opp("moyen"), pos, {}, {})   # position manuelle (sans famille)
    assert not ok and "manuelle" in why
    eu = [Position(k, "EURUSD", "BUY", 0.1, 1.10, 1.098, 1.104, NOW) for k in (1, 2, 3)]
    ok, why = b.eligible(opp(symbol="EURUSD", family="moyen"), eu, {}, {1: "petit", 2: "grand", 3: "autre"})
    assert not ok and "max 3" in why, "devises : 3 positions au plus (l'or va jusqu'à 5 en renfort)"
    # mode normal : toujours une seule position par instrument
    ok, why = PresentBrain([], PresentConfig()).eligible(gold_opp("moyen"), pos, {"petit": 1}, fams)
    assert not ok and "une seule" in why


def test_active_mode_quota_and_currency_bets_count_instruments_not_positions():
    b = active_brain()
    ok, why = b.eligible(gold_opp("moyen"), [], {"moyen": 3}, {})
    assert not ok and "quota" in why
    ok, _ = b.eligible(gold_opp("moyen"), [], {"moyen": 2}, {})
    assert ok, "quota de 3 par famille en mode actif"
    # or BUY (2 positions) + EURUSD BUY : 2 instruments contre le dollar
    pos = [gold(1), gold(2), Position(3, "EURUSD", "BUY", 0.2, 1.10, 1.098, 1.104, NOW)]
    fams = {1: "petit", 2: "moyen", 3: "moyen"}
    ok, _ = b.eligible(gold_opp("grand"), pos, {}, fams)
    assert ok, "un 3e gain sur l'or n'est pas un nouveau pari contre le dollar"
    ok, why = b.eligible(opp(symbol="USDCHF", direction="SELL", entry=0.88, sl=0.882, tp=0.876), pos, {}, fams)
    assert not ok and "USD" in why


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


def test_risk_engine_limits_follow_the_mode():
    one = [Position(1, "EURUSD", "BUY", 0.1, 1.10, 1.098, 1.104, NOW)]
    e = RiskEngine()
    assert not checks(risk_eval(e, one))["Protection doublons"], "mode normal : une seule position par instrument"
    e.active = True
    rd = risk_eval(e, one)
    assert rd.approved, rd.rejections
    assert rd.risk_pct == pytest.approx(0.3, abs=0.03), "environ 0,3 % du compte par trade"
    five = one + [Position(k, "EURUSD", "BUY", 0.1, 1.10, 1.101, 1.104, NOW) for k in (2, 3, 4, 5)]
    assert not checks(risk_eval(e, five))["Protection doublons"], "au plus 5 dans le même sens (renfort or)"
    eight = [Position(k, "GBPUSD", "BUY", 0.01, 1.27, 1.269, 1.272, NOW) for k in range(8)]
    assert not checks(risk_eval(e, eight))["Positions simultanées"], "au plus 8 positions en mode actif"
    # un signal identique récent (même stratégie, même unité de temps) reste un doublon ; une autre famille passe
    prev = Signal("EURUSD", "H1", "BUY", "momentum", 1.1, 1.098, 1.104, 70, 0.5, 2.0, 0.2, "RANGE", [], "", created_at=NOW)
    prev.status = "executed"
    assert not checks(risk_eval(e, [], [prev], strategy="momentum"))["Protection doublons"]
    assert checks(risk_eval(e, [], [prev], strategy="trend_breakout"))["Protection doublons"]


# ---------- la journée et l'essai ----------
def closed_trade(pnl, when, r=None, mode="actif"):
    return {"pnl": pnl, "pnl_r": r if r is not None else pnl / 30, "close_time": when.isoformat(),
            "analysis": {"family": "moyen", "mode": mode}}


def test_day_stops_at_plus_one_r_or_minus_two_r():
    m = ActiveMode(True)
    m.begin(NOW)
    yesterday = NOW - timedelta(days=1)
    assert m.day_stop([closed_trade(-100, yesterday), closed_trade(20, NOW)], NOW, 30) == ""
    assert "gagnante" in m.day_stop([closed_trade(20, NOW), closed_trade(12, NOW)], NOW, 30)
    assert "perdante" in m.day_stop([closed_trade(-30, NOW), closed_trade(-31, NOW)], NOW, 30)
    assert m.day["r"] == pytest.approx(-61 / 30, abs=0.01)


def test_trial_is_judged_with_conditions_fixed_in_advance():
    t0 = NOW
    m = ActiveMode(True)
    assert m.begin(t0) and not m.begin(t0 + timedelta(days=1)), "l'essai ne commence qu'une fois"
    assert m.on
    losers = [closed_trade(-6, t0, r=-0.2) for _ in range(39)]
    assert m.judge(losers, t0 + timedelta(days=5)) == "", "39 trades, 5 jours : trop tôt pour juger"
    assert m.judge(losers[:9], t0 + timedelta(days=22)) == "", "3 semaines mais moins de 10 trades : on attend"
    msg = m.judge(losers + [closed_trade(-6, t0, r=-0.2), closed_trade(50, t0, r=1.0, mode="normal")], t0 + timedelta(days=6))
    assert "retour automatique" in msg and not m.on and m.state["status"] == "arrêté"
    assert m.progress["n"] == 40, "seuls les trades du mode actif comptent"
    k = ActiveMode(True)
    k.begin(t0)
    msg = k.judge([closed_trade(9, t0, r=0.3) for _ in range(12)], t0 + timedelta(days=21))
    assert "gardé" in msg and k.on and k.state["status"] == "gardé"
    assert k.judge([], t0 + timedelta(days=60)) == "", "jugé une seule fois"
    assert not ActiveMode(False, {"status": "essai"}).on, "FXA_ACTIVE_MODE=false : mode normal"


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


def test_loop_opens_two_families_on_one_instrument_with_small_size(rt_active):
    rt = rt_active
    assert (rt.store.get("active_mode") or {}).get("status") == "essai"
    assert any("essai lancé" in e["message"] for e in rt.store.events(50, category="system"))
    rt.cycle()
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 2 and {p.direction for p in pos} == {"BUY"}
    trades = rt.store.trades(status="open")
    assert {t["analysis"]["family"] for t in trades} == {"moyen", "grand"}
    assert all(t["analysis"]["mode"] == "actif" and t["risk_pct"] == pytest.approx(0.3, abs=0.05) for t in trades)
    assert rt.status()["active_mode"]["on"]


def test_loop_stops_new_entries_once_the_day_is_won(rt_active):
    rt = rt_active
    rt.broker.market.advance(10 * 60)   # jeudi 10 h UTC
    now = rt.clock()
    rt.store.open_trade(ticket=99, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1", volume=0.1,
                        entry_price=1.1, sl=1.09, tp=1.12, open_time=now - timedelta(hours=3), status="closed",
                        close_time=now - timedelta(hours=1), close_reason="tp", pnl=35.0, pnl_r=1.17, risk_amount=30.0,
                        analysis={"family": "moyen", "mode": "actif"})
    rt.cycle()
    assert not rt.broker.positions(rt.magic), "+1 R réalisé aujourd'hui : plus de nouvelle position"
    assert any("journée gagnante" in (o.get("reason") or "") for o in rt.opportunity_board())
    assert any("Mode actif : journée gagnante" in e["message"] for e in rt.store.events(50, category="discipline"))


def test_negative_trial_returns_to_normal_settings(rt_active):
    rt = rt_active
    old = rt.clock() - timedelta(days=3)
    for k in range(40):
        rt.store.open_trade(ticket=1000 + k, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1",
                            volume=0.1, entry_price=1.1, sl=1.09, tp=1.12, open_time=old, status="closed",
                            close_time=old, pnl=-6.0, pnl_r=-0.2, risk_amount=30.0,
                            analysis={"family": "moyen", "mode": "actif"})
    rt.cycle()
    assert (rt.store.get("active_mode") or {}).get("status") == "arrêté" and not rt.active.on
    assert rt.brain.active is None and not rt.risk.active
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1, "retour au mode normal : une seule position par instrument"
    assert rt.store.trade_by_ticket(pos[0].ticket)["analysis"]["mode"] == "normal"
    assert any("retour automatique" in e["message"] for e in rt.store.events(50, category="system"))


# ---------- renfort sur l'or ----------
def protected_gold(ticket, sl=2901.0):
    return Position(ticket, "XAUUSD", "BUY", 0.05, 2900, sl, 2930, NOW)


def test_gold_renfort_adds_when_everything_open_can_no_longer_lose():
    b = active_brain()
    ok, why = b.eligible(gold_opp("grand"), [protected_gold(1)], {"grand": 1}, {1: "grand"})
    assert ok and why == "renfort", "un 2e gros gain s'ajoute : le premier ne peut plus perdre"
    ok, why = b.eligible(gold_opp("grand"), [gold(1)], {"grand": 1}, {1: "grand"})
    assert not ok and "Gros gain" in why, "premier gros gain pas encore protégé : pas de renfort"
    mixed = [protected_gold(1), gold(2)]
    ok, _ = b.eligible(gold_opp("moyen"), mixed, {"grand": 1, "moyen": 1}, {1: "grand", 2: "moyen"})
    assert not ok, "une seule position non protégée suffit à bloquer le renfort"
    ok, why = b.eligible(gold_opp("petit"), [protected_gold(1)], {"petit": 1}, {1: "petit"})
    assert not ok, "les petits gains ne renforcent pas"
    five = [protected_gold(k) for k in range(1, 6)]
    ok, why = b.eligible(gold_opp("grand"), five, {"grand": 5}, {k: "grand" for k in range(1, 6)})
    assert not ok and "max 5" in why
    ok, why = b.eligible(gold_opp("grand"), five[:4], {"grand": 3}, {k: "grand" for k in range(1, 5)})
    assert ok and why == "renfort", "le quota par famille ne bloque pas un renfort"
    # pas de renfort sur les devises
    eu = [Position(1, "EURUSD", "BUY", 0.1, 1.10, 1.101, 1.104, NOW)]
    ok, why = b.eligible(opp(symbol="EURUSD", family="grand"), eu, {"grand": 1}, {1: "grand"})
    assert not ok and "Gros gain" in why


def test_risk_engine_allows_five_on_one_instrument_in_active_mode_only():
    e = RiskEngine()
    e.active = True
    four = [Position(k, "EURUSD", "BUY", 0.1, 1.10, 1.101, 1.104, NOW) for k in range(4)]   # protégées : risque 0
    assert checks(risk_eval(e, four))["Protection doublons"]
    assert not checks(risk_eval(e, four + [four[0]]))["Protection doublons"]
    e.active = False
    assert not checks(risk_eval(e, four[:1]))["Protection doublons"]
