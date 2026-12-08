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
