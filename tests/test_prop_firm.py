"""Compte d'une société de financement : sa journée (17 h New York) et le coupe-circuit avant ses limites.

Les calculs suivent la FAQ de Funded Trader Markets (Instant Standard, lue le 14/12/2026) ; sans réglage dans le .env,
l'agent du démo ne change pas."""
from datetime import date, datetime, timezone

import pandas as pd
import pytest

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.brain.present import PresentBrain, PresentConfig
from forex_agent.config import Settings
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.main import build_firm
from forex_agent.risk.prop import DayClock, FirmGuard, FirmRules
from forex_agent.storage.db import Store
from tests.conftest import make_m1
from tests.test_agent_api import AlwaysBuy

UTC = timezone.utc
NY = DayClock.parse("17:00 America/New_York")


def test_day_clock_default_is_midnight_utc():
    c = DayClock.parse("")
    assert not c.custom and c.day(datetime(2026, 12, 14, 23, 59, tzinfo=UTC)) == date(2026, 12, 14)


def test_firm_day_starts_at_17h_new_york_summer_and_winter():
    # hiver : 17 h New York = 22 h UTC = 23 h à Paris
    assert NY.day(datetime(2026, 12, 14, 21, 59, tzinfo=UTC)) == date(2026, 12, 13)
    assert NY.day(datetime(2026, 12, 14, 22, 1, tzinfo=UTC)) == date(2026, 12, 14)
    # été : 17 h New York = 21 h UTC
    assert NY.day(datetime(2026, 7, 1, 20, 59, tzinfo=UTC)) == date(2026, 6, 30)
    assert NY.day(datetime(2026, 7, 1, 21, 1, tzinfo=UTC)) == date(2026, 7, 1)
    assert NY.label().startswith("17:00 America/New_York (") and "à Paris" in NY.label()


def test_unreadable_day_start_is_refused():
    with pytest.raises(ValueError):
        DayClock.parse("17h New York")


T0 = datetime(2026, 12, 15, 12, tzinfo=UTC)


def test_total_line_follows_the_highest_balance_like_the_firm():
    """FAQ, exemple 1 : solde 103 000 -> limite 98 000, qui reste à 98 000 quand le solde redescend à 101 000."""
    g = FirmGuard(FirmRules(100_000, 0, 5), NY)
    assert g.check(100_000, 100_000, T0)[0] == ""
    assert g.check(103_000, 103_000, T0)[0] == "" and g.lines()["total"] == 98_000
    assert g.check(101_000, 98_500, T0)[0] == "" and g.lines()["total"] == 98_000
    assert g.check(101_000, 98_000, T0)[0] == "total"   # les fonds (positions ouvertes) suffisent


def test_day_line_starts_from_the_higher_of_balance_and_equity():
    # FAQ, exemple 2 : à 17 h, solde 105 000 et fonds 103 000 -> limite 102 000
    g = FirmGuard(FirmRules(100_000, 3, 0), NY)
    assert g.check(105_000, 103_000, T0)[0] == "" and g.lines()["day"] == 102_000
    assert g.check(105_000, 102_000, T0)[0] == "day"
    # FAQ, exemple 3 : à 17 h, solde 101 000 et fonds 106 000 -> limite 103 000, le solde est déjà dessous
    g = FirmGuard(FirmRules(100_000, 3, 0), NY)
    assert g.check(101_000, 106_000, T0)[0] == "day"


def test_new_firm_day_takes_a_new_reference():
    g = FirmGuard(FirmRules(25_000, 2.5, 0), NY)
    g.check(25_000, 25_000, datetime(2026, 12, 15, 21, tzinfo=UTC))          # 16 h à New York
    assert g.check(25_000, 24_450, datetime(2026, 12, 15, 21, 30, tzinfo=UTC))[0] == ""   # -550 $ : sous 625 $
    g.check(25_400, 25_400, datetime(2026, 12, 15, 22, 30, tzinfo=UTC))      # 17 h 30 à New York : leur nouvelle journée
    assert g.state["day"] == "2026-12-15" and g.lines()["day"] == 24_775


def test_day_line_amounts_for_the_25k_account():
    g = FirmGuard(FirmRules(25_000, 2.5, 4.5), NY)
    g.check(25_000, 25_000, T0)
    assert g.lines() == {"day": 24_375, "total": 23_875}
    assert g.check(25_000, 24_380, T0)[0] == ""
    assert g.check(25_000, 24_375, T0)[0] == "day"


def test_withdrawal_resets_the_total_line_like_the_firm():
    g = FirmGuard(FirmRules(25_000, 0, 4.5), NY)
    g.check(25_000, 25_000, T0, login=1, balance_ops=25_000)
    g.check(27_000, 27_000, T0, login=1, balance_ops=25_000)
    assert g.lines()["total"] == 25_875
    # versement de la firme : les 2 000 $ de gain quittent le compte
    assert g.check(25_000, 25_000, T0, login=1, balance_ops=23_000)[0] == ""
    assert g.lines()["total"] == 23_875 and "retrait" in g.state["notes"][0]


def test_another_account_starts_from_zero():
    g = FirmGuard(FirmRules(25_000, 0, 4.5), NY)
    g.check(30_000, 30_000, T0, login=1)
    assert g.check(25_000, 25_000, T0, login=2)[0] == "" and g.lines()["total"] == 23_875


# ---------- dans la boucle de l'agent ----------
def _runtime(tmp_path, firm=True):
    m1 = make_m1(days=60, seed=3)
    start = m1.index[0] + pd.Timedelta(days=45)
    broker = PaperBroker(ReplayMarket({"EURUSD": m1}, start.to_pydatetime(), tfs=("H1", "H4", "D1")), 10_000)
    store = Store(f"sqlite:///{tmp_path}/t.db")
    brain = PresentBrain([AlwaysBuy()], PresentConfig(trade_tfs=("H1",), priority_symbols=()))
    kw = dict(day_clock=NY, firm=FirmGuard(FirmRules(10_000, 2.5, 4.5), NY)) if firm else {}
    r = AgentRuntime(broker, store, brain, symbols=["EURUSD"], scan_tfs=["H1"], sim_minutes_per_cycle=60,
                     auto_trading=True, **kw)
    r.running = True
    r.connect()
    return r


def test_demo_agent_unchanged_without_firm_settings(tmp_path):
    rt = _runtime(tmp_path, firm=False)
    rt.cycle()
    s = rt.status()
    assert s["firm"] is None and s["day_start"] == "minuit UTC"
    assert (rt.store.get("risk_state") or {})["day"] == rt.clock().strftime("%Y-%m-%d")
    assert rt.store.get("firm") is None


def test_day_cut_closes_agent_positions_blocks_until_next_firm_day(tmp_path):
    rt = _runtime(tmp_path)
    rt.cycle()
    assert rt.broker.positions(rt.magic)
    eq = rt.broker.account().equity
    rt.firm.state["day_ref"] = eq + 300       # la journée a déjà rendu 300 $ : la ligne (250 $) est dépassée
    rt.cycle()
    assert not rt.broker.positions(rt.magic), "le coupe-circuit ferme les positions de l'agent"
    assert rt.halted and rt.halt_reason.startswith("Limite journalière de la firme")
    assert any("coupe-circuit" in e["message"] for e in rt.store.events(limit=20))
    # /reset le même jour : le compte est toujours sous la ligne -> l'arrêt revient
    rt.reset_safety("test")
    rt.firm.state["day_ref"] = rt.broker.account().equity + 300
    rt.cycle()
    assert rt.halted and not rt.broker.positions(rt.magic)
    # leur journée suivante (17 h New York) : nouvelle référence, reprise automatique
    for _ in range(30):
        rt.broker.market.advance(60)
        rt.cycle()
        if not rt.halted:
            break
    assert not rt.halted
    assert (rt.store.get("risk_state") or {})["day"] == NY.day(rt.clock()).isoformat()


def test_total_cut_waits_for_a_manual_check(tmp_path):
    rt = _runtime(tmp_path)
    rt.cycle()
    rt.firm.state["peak_balance"] = rt.broker.account().balance + 500   # plancher : plus haut solde - 450 $
    rt.cycle()
    assert rt.halted and rt.halt_reason.startswith("Drawdown de la firme")
    assert not rt.broker.positions(rt.magic)
    assert "refusée" in rt.resume("test")


def test_firm_settings_from_env(tmp_path):
    store = Store(f"sqlite:///{tmp_path}/t.db")
    st = Settings(_env_file=None, firm_day_start="17:00 America/New_York", firm_initial_balance=25_000,
                  firm_cut_day_pct=2.5, firm_cut_total_pct=4.5,
                  firm_risk={"max_drawdown_pct": 2, "max_total_risk_pct": 2.3})
    firm, clock = build_firm(st, store)
    assert firm is not None and clock.custom and firm.rules.cut_total_pct == 4.5
    assert build_firm(Settings(_env_file=None), store) == (None, DayClock())
    with pytest.raises(ValueError):
        build_firm(Settings(_env_file=None, firm_cut_day_pct=2.5), store)
    with pytest.raises(ValueError):
        build_firm(Settings(_env_file=None, firm_risk={"oups": 1}), store)


def test_firm_risk_settings_applied_at_start(tmp_path):
    rt = _runtime(tmp_path)
    rt.firm_risk = {"max_drawdown_pct": 2, "max_total_risk_pct": 2.3}
    rt.start(background=False)
    assert rt.risk.cfg.max_drawdown_pct == 2 and rt.risk.cfg.max_total_risk_pct == 2.3
    assert rt.store.get("risk_config")["max_drawdown_pct"] == 2
    assert any("société de financement" in e["message"] for e in rt.store.events(limit=30))
