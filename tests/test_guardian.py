"""Gardien : SL/TP adaptatifs en plein trade — peur humaine mais pas trop."""
from datetime import datetime, timezone

import pytest

from forex_agent.brain.guardian import Guardian, GuardianConfig
from forex_agent.models import OrderResult, Position, Tick
from forex_agent.storage.db import Store
from forex_agent.symbols import get_spec

TUE_10 = datetime(2025, 3, 4, 10, 0, tzinfo=timezone.utc)
TUE_18 = datetime(2025, 3, 4, 18, 0, tzinfo=timezone.utc)
FRI_21 = datetime(2025, 3, 7, 21, 0, tzinfo=timezone.utc)


class FakeBroker:
    def __init__(self, price):
        self.price = price
        self.modified: list[tuple] = []
        self.closed: list[int] = []

    def tick(self, symbol):
        return Tick(symbol, self.price, self.price + 0.00008, TUE_10)

    def symbol_spec(self, symbol):
        return get_spec(symbol)

    def modify(self, ticket, sl, tp):
        self.modified.append((ticket, sl, tp))
        return OrderResult(True, True, ticket, sl=sl or 0.0, tp=tp or 0.0)

    def close(self, ticket, volume=None):
        self.closed.append(ticket)
        return OrderResult(True, True, ticket)


class NoNews:
    def block_reason(self, symbol, now=None):
        return None


class News:
    def block_reason(self, symbol, now=None):
        return "NFP dans 20 min"


def mk(tmp_path, price, calendar=None, **cfg):
    b = FakeBroker(price)
    store = Store(f"sqlite:///{tmp_path}/g.db")
    return Guardian(b, store, calendar or NoNews(), GuardianConfig(**cfg)), b, store


def trade(store, ticket=1, symbol="EURUSD", entry=1.1000, sl=1.0980, tp=1.1040, family="moyen", trail=0.0):
    store.open_trade(ticket=ticket, symbol=symbol, direction="BUY", strategy="momentum", timeframe="H1",
                     volume=0.2, entry_price=entry, requested_price=entry, slippage_pips=0, sl_initial=sl,
                     tp_initial=tp, sl=sl, tp=tp, open_time=TUE_10, risk_amount=40.0, mode="auto", broker="test",
                     analysis={"family": family}, trail=trail, events=[])
    return store.trades(status="open")[0]


def pos(t, sl=None, tp=None):
    return {t["ticket"]: Position(t["ticket"], t["symbol"], "BUY", 0.2, t["entry_price"],
                                  sl if sl is not None else t["sl"], tp if tp is not None else t["tp"], TUE_10)}


def test_breakeven_at_half_r(tmp_path):
    g, b, store = mk(tmp_path, 1.1011)  # +0,55 R
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    assert b.modified and b.modified[0][1] == pytest.approx(1.1001, abs=1e-4), "SL au prix d'entrée dès +0,5 R"


def test_telegram_message_when_the_position_can_no_longer_lose(tmp_path):
    g, b, store = mk(tmp_path, 1.1011)  # +0,55 R : stop au prix d'entrée
    sent = []
    g.event = lambda cat, msg, level="info", data=None, notify=False: sent.append((msg, notify))
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    locked = [m for m, n in sent if n and m.startswith("🔒")]
    assert len(locked) == 1 and "ne peut plus perdre" in locked[0] and "au-dessus du prix d'entrée" in locked[0]
    sent.clear()
    b.price = 1.1030   # +1,5 R : le stop monte encore, mais il était déjà protégé -> pas de 2e message
    g.manage([t], pos(t, sl=b.modified[-1][1]), TUE_10)
    assert not [m for m, n in sent if m.startswith("🔒")]


def test_ratchet_keeps_half_of_peak_and_never_goes_down(tmp_path):
    g, b, store = mk(tmp_path, 1.1030)  # +1,5 R
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    assert b.modified[-1][1] == pytest.approx(1.1015, abs=1e-4), "garde 50 % du sommet (1,5 R -> stop à +0,75 R)"
    # le prix retombe : le stop ne redescend JAMAIS
    b.price = 1.1016
    n = len(b.modified)
    g.manage([t], pos(t, sl=1.1015), TUE_10)
    assert len(b.modified) == n


def test_fade_closes_the_trade(tmp_path):
    g, b, store = mk(tmp_path, 1.1030)
    t = trade(store)
    g.manage([t], pos(t), TUE_10)          # sommet à 1,5 R
    b.price = 1.1012                        # retombé à +0,6 R (chute de 0,9 R)
    g.manage([t], pos(t, sl=1.1015), TUE_10)
    assert b.closed == [1], "le gain s'essouffle : l'agent encaisse"
    t2 = store.trade_by_ticket(1)
    assert (t2["analysis"] or {}).get("closed_by") == "gardien"


def test_small_family_closed_at_session_end(tmp_path):
    g, b, store = mk(tmp_path, 2901.0)
    t = trade(store, symbol="XAUUSD", entry=2900.0, sl=2894.0, tp=2906.0, family="petit")
    g.manage([t], pos(t), TUE_18)           # 18h UTC : fenêtre Londres+NY terminée
    assert b.closed == [1]


def test_weekend_close_small_and_medium(tmp_path):
    g, b, store = mk(tmp_path, 1.1005)
    t = trade(store, family="moyen")
    g.manage([t], pos(t), FRI_21)
    assert b.closed == [1], "vendredi soir : les moyens ne passent pas le week-end"


def test_grand_family_keeps_weekend_and_extends_tp(tmp_path):
    g, b, store = mk(tmp_path, 1.1005)
    t = trade(store, family="grand", tp=1.1060, trail=0.004)
    g.manage([t], pos(t), FRI_21)
    assert not b.closed, "un gros gain (tendance) garde sa position le week-end"
    # mouvement fort près de l'objectif : le TP est repoussé d'1 R
    b.price = 1.1056  # +2,8 R, objectif 3 R
    g.manage([t], pos(t), TUE_10)
    tps = [m[2] for m in b.modified if m[2]]
    assert tps and tps[-1] == pytest.approx(1.1080, abs=1e-4)


def test_news_takes_small_profit(tmp_path):
    g, b, store = mk(tmp_path, 2901.5, calendar=News())
    t = trade(store, symbol="XAUUSD", entry=2900.0, sl=2894.0, tp=2906.0, family="petit")
    g.manage([t], pos(t), TUE_10)           # +0,25 R, annonce imminente
    assert b.closed == [1], "petit gain encaissé avant la tempête"


def test_external_positions_never_touched(tmp_path):
    g, b, store = mk(tmp_path, 1.1030)
    store.open_trade(ticket=9, symbol="EURUSD", direction="BUY", strategy="externe", timeframe="-", volume=1.0,
                     entry_price=1.1000, requested_price=1.1000, slippage_pips=0, sl_initial=1.0980, tp_initial=0,
                     sl=1.0980, tp=0, open_time=TUE_10, mode="externe", broker="test", source="externe", events=[])
    t = store.trades(status="open")[0]
    g.manage([t], {9: Position(9, "EURUSD", "BUY", 1.0, 1.1000, 1.0980, 0, TUE_10)}, TUE_10)
    assert not b.modified and not b.closed
