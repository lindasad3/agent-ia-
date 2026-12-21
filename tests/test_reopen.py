"""/reprise (choix de l'utilisateur le 21/12) : une position de l'agent fermée à la main en gain est rouverte aussitôt,
même sens, même stop, même objectif, même taille, et le gardien la suit comme si elle n'avait pas été fermée.
Fermée en perte, au stop, à l'objectif ou par le gardien : rien n'est rouvert."""
from datetime import timedelta

import pandas as pd
import pytest

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.brain.guardian import Guardian
from forex_agent.brain.present import PresentBrain
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import AccountInfo, OrderRequest, Position, Signal, Tick
from forex_agent.risk.engine import RiskEngine, RiskState
from forex_agent.storage.db import Store
from forex_agent.symbols import get_spec
from tests.conftest import make_m1
from tests.test_broker_sync import Spy


@pytest.fixture()
def rt(tmp_path):
    m1 = make_m1(days=60, seed=5)
    b = PaperBroker(ReplayMarket({"EURUSD": m1}, (m1.index[0] + pd.Timedelta(days=45)).to_pydatetime(),
                                 ("H1", "H4", "D1")), 10_000)
    b.connect()
    r = AgentRuntime(b, Store(f"sqlite:///{tmp_path}/r.db"), PresentBrain([]), telegram=Spy(), symbols=["EURUSD"],
                     active_mode=False)
    r.start(background=False)
    return r


def agent_position(rt, gain_pips: float, closed_by: str = ""):
    """Position de l'agent (BUY 0,10 lot) dont le prix d'entrée est réglé pour être en gain ou en perte de `gain_pips`."""
    b = rt.broker
    t = b.tick("EURUSD")
    sl, tp = round(t.bid - 0.0030, 5), round(t.bid + 0.0040, 5)
    res = b.place_market(OrderRequest("EURUSD", "BUY", 0.10, sl, tp, magic=rt.magic, comment="fxa test"))
    entry = round(t.bid - gain_pips * 0.0001, 5)
    b._pos[res.ticket].entry_price = entry   # gain ou perte fixé d'avance
    an = {"family": "moyen", "mode": "normal", "score": 70}
    if closed_by:
        an["closed_by"] = closed_by
    rt.store.open_trade(ticket=res.ticket, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1",
                        volume=0.10, entry_price=entry, requested_price=entry, slippage_pips=0.0, sl_initial=sl,
                        tp_initial=tp, sl=sl, tp=tp, open_time=rt.clock() - timedelta(hours=2), risk_amount=30.0,
                        risk_pct=0.3, mode="auto", broker=b.name, analysis=an, events=[])
    rt.guardian.state[str(res.ticket)] = {"peak": 0.6, "ext": 0}
    rt.cycle()   # l'agent la voit (le gardien peut déjà avoir remonté le stop ; stop et objectif mémorisés)
    p = next(x for x in b.positions(rt.magic) if x.ticket == res.ticket)
    return res.ticket, entry, p.sl, p.tp


def test_closed_by_hand_in_gain_is_reopened_like_before(rt):
    old, entry, sl, tp = agent_position(rt, gain_pips=10)
    rt.broker.close(old)                      # l'utilisateur ferme à la main, en gain
    rt.cycle()
    closed = rt.store.trade_by_ticket(old)
    assert closed["status"] == "closed" and closed["pnl"] > 0
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1 and pos[0].ticket != old, "rouverte aussitôt"
    p = pos[0]
    assert p.direction == "BUY" and p.volume == pytest.approx(0.10)
    msg = next(m for m in rt.telegram.msgs if "reprise" in m and "même stop" in m)
    assert f"même stop {sl}" in msg and f"même objectif {tp}" in msg, "rouverte avec le stop et l'objectif d'avant"
    assert p.sl >= sl and p.tp == tp, "ensuite le gardien peut seulement remonter le stop (jamais le baisser)"
    new = rt.store.trade_by_ticket(p.ticket)
    assert new["status"] == "open" and new["analysis"]["resume_of"] == old
    assert new["analysis"]["resume"]["entry"] == pytest.approx(entry), "référence : la position d'origine"
    assert new["risk_amount"] == pytest.approx(30.0), "1 R = celui de la position d'origine"
    assert rt.guardian.state[str(p.ticket)]["peak"] >= 0.6, "le gardien reprend où il en était"
    assert any("reprise" in m and "même stop" in m for m in rt.telegram.msgs)
    rt.cycle()
    assert len(rt.broker.positions(rt.magic)) == 1, "une seule position, pas de doublon"


def test_closed_by_hand_in_loss_stays_closed(rt):
    old, *_ = agent_position(rt, gain_pips=-10)
    rt.broker.close(old)
    rt.cycle()
    assert rt.store.trade_by_ticket(old)["pnl"] < 0
    assert rt.broker.positions(rt.magic) == []


def test_guardian_close_or_switch_off_is_not_reopened(rt):
    old, *_ = agent_position(rt, gain_pips=10, closed_by="gardien")
    rt.broker.close(old)
    rt.cycle()
    assert rt.broker.positions(rt.magic) == [], "fermée par le gardien : pas une décision de l'utilisateur"
    assert "Reprise OFF" in rt.set_reopen(False, "test")
    old, *_ = agent_position(rt, gain_pips=10)
    rt.broker.close(old)
    rt.cycle()
    assert rt.broker.positions(rt.magic) == [], "/reprise off : reste fermée"
    assert (rt.store.get("runtime") or {}).get("reopen") is False


def test_no_reopen_when_agent_is_paused(rt):
    old, *_ = agent_position(rt, gain_pips=10)
    rt.pause("test")
    rt.broker.close(old)
    rt.cycle()
    assert rt.broker.positions(rt.magic) == []
    assert any("pas rouverte" in m and "pause" in m for m in rt.telegram.msgs)


def test_guardian_reads_a_reopened_position_from_the_original_entry():
    t = {"ticket": 2, "entry_price": 1.1010, "sl_initial": 1.0970, "open_time": "2026-12-21T12:00:00+00:00",
         "analysis": {"resume": {"entry": 1.1000, "sl_initial": 1.0970, "open_time": "2026-12-21T10:00:00+00:00"}}}
    p = Position(2, "EURUSD", "BUY", 0.1, 1.1010, 1.0970, 1.1040, None)
    t2, p2 = Guardian._as_original(t, p)
    assert t2["entry_price"] == 1.1000 and t2["open_time"].startswith("2026-12-21T10") and p2.entry_price == 1.1000
    assert p2.sl == 1.0970 and p2.tp == 1.1040, "stop et objectif réels inchangés"
    plain = {"ticket": 3, "entry_price": 1.1, "sl_initial": 1.09, "analysis": {"family": "moyen"}}
    assert Guardian._as_original(plain, p) == (plain, p)


def test_risk_engine_counts_the_banked_gain_for_a_reopened_position_only():
    """Petit gain rouvert à +0,3 R : l'objectif restant (0,7 R) est plus court que le stop (1,3 R) ; seul, l'ordre serait
    refusé (ratio < 0,8). Avec le gain déjà encaissé, le trade complet garde son ratio d'origine."""
    spec = get_spec("EURUSD")
    tick = Tick("EURUSD", 1.1003, 1.1004, None)
    sig = Signal("EURUSD", "M15", "BUY", "session_breakout", 1.1004, 1.0974, 1.1024, 70, 0.0, 0.7, 0.0, "", [], "")
    acct = AccountInfo(10_000, 10_000, 10_000, currency="USD")
    state = RiskState(10_000, 10_000, 10_000)
    vf = lambda s, px: 100_000.0  # noqa: E731
    eng = RiskEngine()
    rr = lambda d: next(c for c in d.checks if c.name == "Ratio Risk/Reward")  # noqa: E731
    assert not rr(eng.evaluate(sig, acct, [], tick, state, vf, spec=spec)).ok
    sig.resume_banked = 0.0009   # +9 pips déjà encaissés sur la position fermée à la main
    d = eng.evaluate(sig, acct, [], tick, state, vf, spec=spec)
    assert rr(d).ok and "reprise" in rr(d).detail
    assert d.risk_pct <= 0.5 + 1e-9, "le risque maximum par trade reste jugé sur l'ordre lui-même"


def test_close_seen_only_after_a_restart_is_not_reopened(rt):
    """Fermée pendant que l'agent était arrêté (vue au redémarrage) : le prix n'est plus celui de la clôture."""
    b = rt.broker
    t = b.tick("EURUSD")
    res = b.place_market(OrderRequest("EURUSD", "BUY", 0.10, round(t.bid - 0.003, 5), round(t.bid + 0.004, 5),
                                      magic=rt.magic, comment="fxa test"))
    b._pos[res.ticket].entry_price = round(t.bid - 0.001, 5)
    rt.store.open_trade(ticket=res.ticket, symbol="EURUSD", direction="BUY", strategy="momentum", timeframe="H1",
                        volume=0.10, entry_price=round(t.bid - 0.001, 5), sl_initial=round(t.bid - 0.003, 5),
                        tp_initial=round(t.bid + 0.004, 5), sl=round(t.bid - 0.003, 5), tp=round(t.bid + 0.004, 5),
                        open_time=rt.clock() - timedelta(hours=2), risk_amount=30.0, mode="auto",
                        analysis={"family": "moyen", "mode": "normal"}, events=[])
    b.close(res.ticket)          # aucun cycle de l'agent entre l'ouverture et la clôture
    rt.cycle()
    assert rt.store.trade_by_ticket(res.ticket)["pnl"] > 0
    assert b.positions(rt.magic) == []
