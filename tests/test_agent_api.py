"""Flux complet de l'agent épuré : bougie -> idée -> présent -> Risk Engine -> exécution vérifiée -> gardien -> API."""
from dataclasses import dataclass

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.api.app import create_app
from forex_agent.api.auth import Auth, hash_password
from forex_agent.brain.present import PresentBrain, PresentConfig
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import Candidate
from forex_agent.storage.db import Store
from forex_agent.strategies.base import Strategy
from tests.conftest import make_m1


@dataclass
class AlwaysBuy(Strategy):
    """Stratégie factice : propose un achat 2 R sur chaque bougie H1."""
    name: str = "trend_pullback"
    label: str = "Test"

    def evaluate(self, F, i):
        c, a = float(F["close"][i]), float(F["atr"][i])
        if not a or a != a:
            return None
        return Candidate(self.name, "BUY", c, c - 1.5 * a, c + 3 * a, 75, ["test"])


@pytest.fixture()
def rt(tmp_path):
    m1 = make_m1(days=60, seed=3)
    start = m1.index[0] + pd.Timedelta(days=45)
    broker = PaperBroker(ReplayMarket({"EURUSD": m1}, start.to_pydatetime(), tfs=("H1", "H4", "D1")), 10_000)
    store = Store(f"sqlite:///{tmp_path}/t.db")
    brain = PresentBrain([AlwaysBuy()], PresentConfig(trade_tfs=("H1",), priority_symbols=()))
    r = AgentRuntime(broker, store, brain, symbols=["EURUSD"], scan_tfs=["H1"], sim_minutes_per_cycle=60,
                     auto_trading=True)
    r.running = True
    r.connect()
    return r


def test_auto_flow_end_to_end(rt):
    rt.cycle()
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1 and pos[0].volume > 0, "l'agent doit exécuter seul la meilleure idée"
    t = rt.store.trade_by_ticket(pos[0].ticket)
    assert t["status"] == "open" and (t["analysis"] or {}).get("family") == "moyen"
    # une seule position par instrument : les idées suivantes sont bloquées
    rt.broker.market.advance(60)
    rt.cycle()
    assert len(rt.broker.positions(rt.magic)) == 1
    # avance jusqu'à la clôture (SL, TP ou gardien) sur les données rejouées
    for _ in range(24 * 30):
        rt.broker.market.advance(60)
        rt.cycle()
        if not rt.broker.positions(rt.magic):
            break
        rt.emergency_stop(True, "fin de test") if _ == 24 * 30 - 1 else None
    rt.cycle()
    closed = rt.store.trades(status="closed")
    assert closed and closed[0]["pnl"] is not None and closed[0]["close_reason"]
    assert rt.performance()["n_trades"] >= 1


def test_risk_limits_halt(rt):
    rt.store.set("risk_state", {"day": rt.clock().strftime("%Y-%m-%d"), "day_start_equity": 11_000,
                                "week": "%d-W%02d" % rt.clock().isocalendar()[:2], "week_start_equity": 11_000,
                                "peak_equity": 11_000})
    rt.cycle()
    assert rt.halted and rt.paused


def test_auto_off_blocks_entries(rt):
    rt.set_auto(False, "test")
    rt.cycle()
    assert not rt.broker.positions(rt.magic)
    assert any(o["status"] == "bloquée" for o in rt.opportunity_board(10))


def test_emergency_stop_closes_positions(rt):
    rt.cycle()
    assert rt.broker.positions(rt.magic)
    msg = rt.emergency_stop(True, "test")
    assert "urgence" in msg and not rt.broker.positions(rt.magic) and not rt.auto_trading and rt.halted


def test_api_auth_and_endpoints(rt):
    app = create_app(rt, Auth("admin", hash_password("pw"), "secret"), quantower_token="qt")
    c = TestClient(app)
    assert c.get("/api/status").status_code == 401
    assert c.post("/api/auth/login", json={"username": "admin", "password": "bad"}).status_code == 401
    assert any("Échec de connexion" in e["message"] for e in rt.store.events(20))
    tok = c.post("/api/auth/login", json={"username": "admin", "password": "pw"}).json()["token"]
    h = {"Authorization": f"Bearer {tok}"}
    rt.cycle()
    st = c.get("/api/status", headers=h).json()
    assert st["open_positions"] == 1 and st["mode"] == "auto"
    assert len(c.get("/api/positions", headers=h).json()["positions"]) == 1
    for path in ["/api/dashboard", "/api/risk", "/api/trades", "/api/performance", "/api/events",
                 "/api/decisions", "/api/calendar"]:
        assert c.get(path, headers=h).status_code == 200, path
    d = c.get("/api/dashboard", headers=h).json()
    assert d["positions"][0]["family"] == "moyen" and "watch" in d and "decisions" in d
    assert c.put("/api/risk", headers=h, json={"risk_per_trade_pct": 50}).status_code == 400
    assert c.put("/api/risk", headers=h, json={"risk_per_trade_pct": 0.4}).json()["config"]["risk_per_trade_pct"] == 0.4
    assert c.post("/api/quantower/ingest", json={"symbol": "6E", "delta": 10}).status_code == 401
    rt.quantower_map = {"EURUSD": "6E"}
    ok = c.post("/api/quantower/ingest", headers={"X-Bridge-Token": "qt"},
                json={"items": [{"symbol": "6E", "delta": 120, "dom_bid": 300, "dom_ask": 100}]})
    assert ok.json()["received"] == 1 and rt.orderflow.get("EURUSD").dom_imbalance == pytest.approx(0.5)
    assert c.get("/api/quantower/status").status_code == 401
    st = c.get("/api/quantower/status", headers={"X-Bridge-Token": "qt"}).json()
    assert st["connected"] and st["feeds"]["EURUSD"]["delta"] == 120
    assert c.post("/api/control/emergency_stop", headers=h, json={"close_all": True}).json()["ok"]
    assert c.get("/").status_code == 200 and c.get("/manifest.webmanifest").status_code == 200


def test_symbol_refused_by_broker_is_no_longer_traded(rt):
    """Code MT5 10017 (trading désactivé) : l'instrument reste lu pour le fondamental mais ne reçoit plus d'idées."""
    from forex_agent.models import OrderResult
    rt.broker.place_market = lambda req: OrderResult(False, retcode=10017,
                                                     message="order_check : Trading désactivé sur ce compte/symbole")
    rt.cycle()
    assert not rt.broker.positions(rt.magic) and rt.no_trade == {"EURUSD"}
    msgs = [e["message"] for e in rt.store.events(50, category="connexion")]
    assert any("trading désactivé par le broker" in m for m in msgs)
    n = len(rt.board)
    rt.broker.market.advance(60)
    rt.cycle()
    assert len(rt.board) == n, "plus aucune nouvelle idée sur cet instrument"
    assert "EURUSD" in rt.symbols and rt.status()["no_trade"] == ["EURUSD"]


def test_backup_copies_database_and_keeps_recent(tmp_path):
    import sqlite3
    store = Store(f"sqlite:///{tmp_path}/a.db")
    store.set("heartbeat", {"ts": "x"})
    dest = store.backup(tmp_path / "backups" / "agent-1.db", keep=2)
    with sqlite3.connect(dest) as c:
        assert c.execute("select count(*) from kv").fetchone()[0] >= 1
    for k in (2, 3):
        store.backup(tmp_path / "backups" / f"agent-{k}.db", keep=2)
    assert sorted(f.name for f in (tmp_path / "backups").glob("agent-*.db")) == ["agent-2.db", "agent-3.db"]


def test_backup_failure_is_retried_hourly_not_every_cycle(rt, tmp_path):
    rt.backup_dir = tmp_path / "x"
    rt.store.backup = lambda dest, keep=14: (_ for _ in ()).throw(OSError("unable to open database file"))
    rt._last_backup = 0
    rt.cycle()
    rt.broker.market.advance(60)
    rt.cycle()
    msgs = [e["message"] for e in rt.store.events(100, category="sauvegarde")]
    assert len(msgs) == 1 and "nouvel essai dans 1 h" in msgs[0]


def test_backup_timer_follows_last_copy_not_restarts(tmp_path):
    """Une mise à jour (redémarrage) ne repousse plus la sauvegarde : elle suit la date de la dernière copie."""
    import os
    import time as _t
    m1 = make_m1(days=60, seed=3)
    broker = PaperBroker(ReplayMarket({"EURUSD": m1}, (m1.index[0] + pd.Timedelta(days=45)).to_pydatetime(),
                                      tfs=("H1", "H4", "D1")), 10_000)
    bdir = tmp_path / "backups"
    bdir.mkdir()
    old = bdir / "agent-20261128-1319.db"
    old.write_bytes(b"x")
    os.utime(old, (_t.time() - 10 * 86400, _t.time() - 10 * 86400))
    r = AgentRuntime(broker, Store(f"sqlite:///{tmp_path}/b.db"), PresentBrain([]), symbols=["EURUSD"],
                     backup_dir=str(bdir))
    assert _t.time() - r._last_backup > r.backup_every - 601, "dernière copie vieille de 10 jours : sauvegarde 10 min après le départ"
    fresh = bdir / "agent-20261208-1200.db"
    fresh.write_bytes(b"x")
    r2 = AgentRuntime(broker, Store(f"sqlite:///{tmp_path}/b.db"), PresentBrain([]), symbols=["EURUSD"],
                      backup_dir=str(bdir))
    assert r2._last_backup >= fresh.stat().st_mtime - 1, "copie récente : prochaine sauvegarde 24 h après elle"


def test_stop_hit_lesson_applies_in_the_same_cycle(rt):
    """Journal VPS du 8/12 : stop touché (-10,67) puis rachat 0,2 s plus tard. La perte doit d'abord être
    enregistrée, puis la discipline (pause 45 min) appliquée, dans le même cycle."""
    rt.cycle()
    pos = rt.broker.positions(rt.magic)
    assert len(pos) == 1
    orig = rt.broker.closed_deal

    def losing(ticket):
        d = orig(ticket)
        if d is not None:
            d.profit, d.reason = -40.0, "sl"
        return d
    rt.broker.closed_deal = losing
    rt.broker.market.advance(60)          # nouvelle bougie : une nouvelle idée d'achat est prête
    rt.broker.close(pos[0].ticket)        # le stop est touché chez le broker
    rt.cycle()
    assert rt.store.trade_by_ticket(pos[0].ticket)["status"] == "closed"
    assert not rt.broker.positions(rt.magic), "pas de rachat immédiat après une perte"
    assert any("discipline" in (o.get("reason") or "") for o in rt.opportunity_board())


def test_no_entry_while_a_close_is_not_yet_recorded(rt):
    rt.cycle()
    pos = rt.broker.positions(rt.magic)
    rt.broker.closed_deal = lambda ticket: None   # le broker ne montre pas encore la clôture
    rt.broker.market.advance(60)
    rt.broker.close(pos[0].ticket)
    rt.cycle()
    assert not rt.broker.positions(rt.magic)
    assert any("clôture en cours" in (o.get("reason") or "") for o in rt.opportunity_board())


def test_market_closed_today_stops_retries_until_tomorrow(rt):
    """Code MT5 10018 (marché fermé, ex. jour férié américain pour QQQM) : un seul essai et un seul message par jour,
    l'instrument reste suivi et retente le lendemain."""
    from forex_agent.models import OrderResult
    calls = []

    def closed(req):
        calls.append(req.symbol)
        return OrderResult(False, retcode=10018, message="Market closed")
    rt.broker.place_market = closed
    sent = []
    rt.telegram.send = lambda text, *a, **k: sent.append(text) if "Erreur" in text else None
    rt.cycle()
    assert calls == ["EURUSD"] and len(sent) == 1
    rt.broker.market.advance(60)
    rt.cycle()
    assert calls == ["EURUSD"] and len(sent) == 1, "pas de nouvel essai ni de message d'erreur le même jour"
    assert any("marché fermé aujourd'hui" in (o.get("reason") or "") for o in rt.opportunity_board())
    assert rt.no_trade == set(), "pas coupé pour de bon : il retente le lendemain"


def test_algo_trading_off_ideas_wait_and_resume(rt):
    """Bouton « Algo Trading » coupé dans MT5 (vu le 10/12 après le changement de compte : 3 ordres annoncés puis
    refusés, idées perdues) : aucun ordre tenté, un seul message, les idées attendent et sont prises à la réactivation."""
    sent, calls = [], []
    rt.telegram.send = lambda text, *a, **k: sent.append(text)
    algo = {"on": False}
    rt.broker.algo_trading = lambda: algo["on"]
    real = rt.broker.place_market
    rt.broker.place_market = lambda req: (calls.append(req.symbol), real(req))[1]
    rt.cycle()
    rt.cycle()
    assert rt.algo_off and calls == [] and not rt.broker.positions(rt.magic)
    assert sum("Algo Trading coupé" in s for s in sent) == 1
    board = rt.opportunity_board()
    assert board and all(o["status"] == "bloquée" and "Algo Trading" in o["reason"] for o in board), "en attente"
    algo["on"] = True
    rt.cycle()
    assert not rt.algo_off and calls == ["EURUSD"] and len(rt.broker.positions(rt.magic)) == 1
    assert sum("✅ Algo Trading réactivé" in s for s in sent) == 1


def test_algo_trading_refusal_from_broker_keeps_the_idea(rt):
    """Refus 10027 sans que le terminal l'ait signalé avant : un seul message, l'idée reste en attente."""
    from forex_agent.models import OrderResult
    rt.broker.place_market = lambda req: OrderResult(False, retcode=10027, message="AutoTrading disabled by client")
    sent = []
    rt.telegram.send = lambda text, *a, **k: sent.append(text)
    rt.cycle()
    rt.cycle()
    assert rt.algo_off and sum("Algo Trading coupé" in s for s in sent) == 1
    assert not any("Erreur" in s for s in sent)
    assert any(o["status"] == "bloquée" and "Algo Trading" in o["reason"] for o in rt.opportunity_board())


class _Equity:
    """Équité lue chez le broker forcée à une valeur (None = la vraie), le reste du compte inchangé."""
    def __init__(self, rt, value=None):
        self.real, self.value = rt.broker.account, value

    def __call__(self):
        a = self.real()
        if self.value is not None:
            a.equity = self.value
        return a


def test_absurd_account_reading_never_halts_the_agent(rt):
    """Un raté de lecture (équité absurde le temps de quelques cycles) ne déclenche pas d'arrêt et ne devient pas
    une référence : il bloque les entrées le temps du doute, puis tout reprend."""
    from forex_agent.agent.runtime import EQUITY_CONFIRM_CYCLES
    rt.cycle()
    eq = rt.broker.account().equity
    acc = rt.broker.account = _Equity(rt, 72.52)
    rt.cycle()
    rt.cycle()
    assert not rt.halted and "variation brutale" in rt.account_doubt
    rs = rt.store.get("risk_state")
    assert rs["day_start_equity"] > 0.5 * eq and rs["peak_equity"] >= eq, "jamais une référence absurde"
    assert any("Variation brutale" in e["message"] for e in rt.store.events(50, category="sécurité"))
    acc.value = None                       # la lecture redevient normale
    rt.cycle()
    assert not rt.account_doubt and not rt.halted and not rt.paused
    # une nouvelle équité qui tient ~5 min (dépôt, retrait) devient la référence
    acc.value = eq * 1.5
    for _ in range(EQUITY_CONFIRM_CYCLES - 1):
        rt.cycle()
    assert rt.account_doubt
    rt.cycle()
    assert not rt.account_doubt and rt.store.get("risk_state")["last_equity"] == pytest.approx(eq * 1.5)


def test_absurd_reading_blocks_entries_until_it_clears(rt):
    acc = rt.broker.account = _Equity(rt)
    rt.cycle()
    assert len(rt.broker.positions(rt.magic)) == 1
    pos = rt.broker.positions(rt.magic)[0]
    rt.broker.close(pos.ticket)
    rt.store.update_trade(pos.ticket, status="closed", pnl=0.0, close_time=rt.clock())
    acc.value = 72.52
    rt.broker.market.advance(60)
    rt.cycle()
    assert not rt.broker.positions(rt.magic), "aucune entrée sur une lecture suspecte"
    assert any("variation brutale du compte" in (o.get("reason") or "") for o in rt.opportunity_board())


def test_real_drawdown_still_halts(rt):
    """Une vraie baisse (lectures cohérentes d'un cycle à l'autre) déclenche toujours l'arrêt de sécurité."""
    rt.risk.cfg.max_daily_loss_pct = rt.risk.cfg.max_weekly_loss_pct = 50.0
    rt.cycle()
    eq = rt.broker.account().equity
    acc = rt.broker.account = _Equity(rt)
    for k in range(1, 4):
        acc.value = eq * (1 - 0.04 * k)
        rt.cycle()
    assert rt.halted and rt.halt_reason.startswith("Drawdown") and "équité" in rt.halt_reason
    assert "Reprise refusée" in rt.resume("test")
    acc.value = None
    msg = rt.telegram.handlers["/reset"]([])
    assert "entrées reprises" in msg and not rt.halted and not rt.paused


def test_real_crash_from_outside_trades_keeps_the_agent_halted(rt):
    """Vu le 10/12 : tests extérieurs sur le même compte démo, équité réellement tombée à ~70 €. Une fois la chute
    confirmée, elle compte : arrêt de sécurité, références conservées, rien ne reprend sans /reset."""
    from forex_agent.agent.runtime import EQUITY_CONFIRM_CYCLES
    rt.cycle()
    rs0 = dict(rt.store.get("risk_state"))
    acc = rt.broker.account = _Equity(rt, 70.0)
    for _ in range(EQUITY_CONFIRM_CYCLES):
        rt.cycle()
    assert rt.halted and rt.halt_reason.startswith("Drawdown") and not rt.account_doubt
    rs = rt.store.get("risk_state")
    assert rs["peak_equity"] == rs0["peak_equity"] and rs["week_start_equity"] == rs0["week_start_equity"]
    n = len(rt.broker.positions(rt.magic))
    rt.broker.market.advance(60)
    rt.cycle()
    assert rt.halted and len(rt.broker.positions(rt.magic)) <= n, "aucune nouvelle entrée"
    assert "Reprise refusée" in rt.resume("telegram")
    acc.value = None


def test_absurd_first_reading_after_restart_is_not_trusted(rt, tmp_path):
    """Redémarrage : la première lecture est comparée aux références enregistrées (médiane : une seule peut être
    fausse, comme le « début de jour 72,52 » du 10/12)."""
    rt.cycle()
    eq = rt.broker.account().equity
    rs = rt.store.get("risk_state")
    rs.pop("last_equity")
    rs["day_start_equity"] = 72.52
    rt.store.set("risk_state", rs)
    r2 = AgentRuntime(rt.broker, rt.store, rt.brain, symbols=["EURUSD"], scan_tfs=["H1"], auto_trading=True)
    r2.broker.account = _Equity(r2, 72.52)
    r2.running = True
    r2.cycle()
    assert not r2.halted and r2.account_doubt
    r2.broker.account.value = None
    r2.cycle()
    assert not r2.halted and not r2.account_doubt and r2.store.get("risk_state")["last_equity"] == pytest.approx(eq)


def test_evening_small_gains_switch(rt, tmp_path):
    """/soir (choix de l'utilisateur le 18/12, « débloque-le quand même ») : petits gains de l'or, de l'argent et des
    devises jusqu'à 20:30 UTC au lieu de 16:30 ; NASDAQ inchangé ; allumé par défaut ; /soir off = robot du 11/12."""
    from datetime import datetime, timezone
    from forex_agent.brain.guardian import Guardian
    from forex_agent.brain.present import in_window
    from forex_agent.data.calendar import EconomicCalendar
    from forex_agent.notify import formatter as fmt
    from forex_agent.notify.telegram import SENSITIVE
    at = lambda h, m=0: datetime(2026, 12, 17, h, m, tzinfo=timezone.utc)  # noqa: E731
    for sym in ("XAUUSD", "XAGUSD", "EURUSD"):
        assert not in_window(sym, at(18)) and in_window(sym, at(18), True) and in_window(sym, at(20, 30), True)
        assert not in_window(sym, at(20, 31), True) and not in_window(sym, at(6, 59), True)
    assert in_window("QQQM", at(15), True) and not in_window("QQQM", at(18), True), "séance américaine inchangée"
    assert "/soir" in SENSITIVE
    assert rt.evening and rt.brain.evening and rt.guardian.evening, "allumé par défaut"
    assert "21 h 30" in fmt.status_msg(rt.status())
    g = Guardian(None, Store(f"sqlite:///{tmp_path}/g.db"), EconomicCalendar(None))
    t = {"symbol": "XAUUSD"}
    assert "fenêtre" in g._should_close(t, "petit", 0.1, 0.2, at(18)), "sans /soir : fermé à 16:30 comme le 11/12"
    g.evening = True
    assert g._should_close(t, "petit", 0.1, 0.2, at(18)) == "" and "fenêtre" in g._should_close(t, "petit", 0.1, 0.2, at(20, 31))
    assert "17 h 30" in rt.telegram.handlers["/soir"](["off"])
    assert not (rt.evening or rt.brain.evening or rt.guardian.evening) and rt.store.get("runtime")["evening"] is False
    again = AgentRuntime(rt.broker, rt.store, rt.brain, symbols=["EURUSD"], scan_tfs=["H1"])
    assert not again.evening and not again.brain.evening, "gardé après un redémarrage"
    rt.telegram.handlers["/soir"](["on"])
    assert rt.evening and rt.store.get("runtime")["evening"] is True


def test_spread_refused_by_risk_engine_keeps_the_idea_waiting(rt):
    """Le cerveau suit le spread habituel du broker (firme, 17/12) ; si le Risk Engine refuse encore ce spread, l'idée
    attend qu'il se resserre au lieu d'être perdue. Le Risk Engine reste seul juge : aucun ordre tant qu'il refuse."""
    calls = []
    real = rt.broker.place_market
    rt.broker.place_market = lambda req: (calls.append(req.symbol), real(req))[1]
    rt.risk.cfg.max_spread_pips["EURUSD"] = 0.01
    rt.cycle()
    rt.cycle()
    assert calls == [] and not rt.broker.positions(rt.magic)
    board = rt.opportunity_board()
    assert board and all(o["status"] == "bloquée" and "spread" in o["reason"] for o in board), "en attente, pas perdue"
    rt.risk.cfg.max_spread_pips["EURUSD"] = 2.5
    rt.cycle()
    assert calls == ["EURUSD"] and len(rt.broker.positions(rt.magic)) == 1


def test_secure_switch(rt):
    """/securise (choix de l'utilisateur le 28/12) : allumé par défaut, protégé par le PIN, gardé après un redémarrage ;
    /securise off = le gardien de la version du 18/12."""
    from forex_agent.notify import formatter as fmt
    from forex_agent.notify.telegram import SENSITIVE
    assert "/securise" in SENSITIVE
    assert rt.secure and rt.guardian.secure, "allumé par défaut"
    assert "Gain sécurisé" in fmt.status_msg(rt.status())
    assert "18/12" in rt.telegram.handlers["/securise"](["off"])
    assert not rt.secure and not rt.guardian.secure and rt.store.get("runtime")["secure"] is False
    again = AgentRuntime(rt.broker, rt.store, rt.brain, symbols=["EURUSD"], scan_tfs=["H1"])
    assert not again.secure and not again.guardian.secure, "gardé après un redémarrage"
    rt.telegram.handlers["/securise"](["on"])
    assert rt.secure and rt.guardian.secure and rt.store.get("runtime")["secure"] is True
