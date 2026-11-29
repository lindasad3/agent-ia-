"""Synchronisation avec le compte : ordres externes (MT5 manuel, tests) visibles, notifiés, jamais modifiés."""
import pandas as pd

from forex_agent.agent.runtime import AgentRuntime
from forex_agent.execution.paper import PaperBroker, ReplayMarket
from forex_agent.models import OrderRequest
from forex_agent.storage.db import Store
from forex_agent.strategies.library import default_strategies
from tests.conftest import make_m1


class Engine:
    strategies, perf = default_strategies(), {}

    def decide(self, *a, **kw):  # aucune décision : on teste uniquement la synchronisation
        from forex_agent.brain.decision import Decision
        F, i = a[1], a[2]
        return Decision(a[0], pd.Timestamp(F.index[i]).to_pydatetime(), "RANGE", "NORMAL", "Londres")


class Spy:
    enabled, connected, sent, last_error = True, True, 0, ""

    def __init__(self):
        self.msgs, self.handlers, self.callback_handler, self.on_security = [], {}, None, None

    def send(self, text, buttons=None):
        self.msgs.append(text)

    def start(self):
        pass


def test_external_orders_synced_notified_and_not_managed(tmp_path):
    m1 = make_m1(days=60, seed=5)
    b = PaperBroker(ReplayMarket({"EURUSD": m1}, (m1.index[0] + pd.Timedelta(days=45)).to_pydatetime(), ("H1", "H4", "D1")))
    b.connect()
    # Ordre de test passé AVANT le démarrage de l'agent puis clôturé (comme mt5_check --test-order)
    t = b.tick("EURUSD")
    old = b.place_market(OrderRequest("EURUSD", "BUY", 0.01, t.bid - 0.002, t.ask + 0.004, magic=1, comment="test"))
    b.close(old.ticket)
    tg = Spy()
    rt = AgentRuntime(b, Store(f"sqlite:///{tmp_path}/s.db"), Engine(), {"version": "t"}, telegram=tg, symbols=["EURUSD"])
    rt.start(background=False)
    hist = rt.store.trades(source="externe")
    assert len(hist) == 1 and hist[0]["status"] == "closed" and hist[0]["ticket"] == old.ticket  # importé, sans notification
    # Ordre manuel pendant que l'agent tourne
    t = b.tick("EURUSD")
    man = b.place_market(OrderRequest("EURUSD", "SELL", 0.02, t.ask + 0.003, t.bid - 0.006, magic=0, comment="manuel"))
    n = len(tg.msgs)
    rt.cycle()
    ext = [x for x in rt.store.trades(status="open") if x["ticket"] == man.ticket]
    assert ext and ext[0]["source"] == "externe" and any("Ordre externe détecté" in m for m in tg.msgs[n:])
    sl_before = b.positions(None)[0].sl
    rt.manage_positions()
    assert b.positions(None)[0].sl == sl_before  # jamais modifié par l'agent
    b.close(man.ticket)
    rt.cycle()
    closed = rt.store.trade_by_ticket(man.ticket)
    assert closed["status"] == "closed" and closed["pnl"] is not None
    assert any("Position clôturée" in m for m in tg.msgs)
    assert rt.performance()["n_trades"] == 0  # les statistiques de l'agent excluent les ordres externes


def test_origin_of_external_orders():
    from forex_agent.agent.runtime import origin_of
    assert "test" in origin_of("fxagent test", 0)
    assert "manuel" in origin_of("", 0)
    assert "autre programme" in origin_of("Scalper EA", 123456) and "Scalper EA" in origin_of("Scalper EA", 123456)
    assert "agent" in origin_of("fxa trend_trail ab12cd", 770077)
