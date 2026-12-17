"""Gardien v2 : le SL et le TP suivent ce que fait le marché (bougies clôturées), pas seulement le gain."""
from datetime import datetime, timedelta, timezone

import pandas as pd
import pytest

from forex_agent.analysis.macro import MacroView
from forex_agent.brain.guardian import Guardian
from forex_agent.brain.market_read import read_market
from forex_agent.models import OrderResult, Position, Tick
from forex_agent.storage.db import Store
from forex_agent.symbols import get_spec

START = datetime(2025, 3, 4, 0, 0, tzinfo=timezone.utc)   # mardi
M15 = timedelta(minutes=15)
OPEN = START + 44 * M15 + timedelta(minutes=5)            # entrée pendant la bougie n° 44 (11h05)

BASE = (1.0995, 1.0999, 1.0993, 1.0997)                   # marché tranquille autour de 1.0997
PRE = [BASE] * 40 + [(1.0996, 1.0998, 1.0991, 1.0996)] + [BASE] * 3   # dernier creux confirmé : 1.0991
ENTRY = [(1.0997, 1.1001, 1.0995, 1.1000)]
UP = [(1.1000, 1.1004, 1.0999, 1.1003), (1.1003, 1.1007, 1.1002, 1.1006), (1.1006, 1.1009, 1.1005, 1.1008)]


def frame(rows, start=START, minutes=15):
    idx = pd.date_range(start, periods=len(rows), freq=f"{minutes}min", tz="UTC")
    return pd.DataFrame(rows, columns=["open", "high", "low", "close"], index=idx).assign(volume=100.0)


def after(rows):
    """Heure juste après la clôture de la dernière bougie."""
    return START + len(rows) * M15 + timedelta(minutes=1)


class Broker:
    def __init__(self, price, frames=None, spread=0.00008):
        self.price, self.frames, self.spread = price, frames or {}, spread
        self.modified: list[tuple] = []
        self.closed: list[int] = []

    def tick(self, symbol):
        return Tick(symbol, self.price, self.price + self.spread, START)

    def symbol_spec(self, symbol):
        return get_spec(symbol)

    def bars(self, symbol, tf, n):
        if tf not in self.frames:
            raise ConnectionError("pas de bougies")
        return self.frames[tf].tail(n)

    def modify(self, ticket, sl, tp):
        self.modified.append((ticket, sl, tp))
        return OrderResult(True, True, ticket, sl=sl or 0.0, tp=tp or 0.0)

    def close(self, ticket, volume=None):
        self.closed.append(ticket)
        return OrderResult(True, True, ticket)


class NoNews:
    def block_reason(self, symbol, now=None):
        return None


def setup(tmp_path, price, rows=None, h1=None, direction="BUY", entry=1.1000, sl=1.0980, tp=1.1040,
          family="moyen", open_time=OPEN):
    frames = {}
    if rows is not None:
        frames["M15"] = frame(rows)
    if h1 is not None:
        frames["H1"] = h1
    b = Broker(price, frames)
    store = Store(f"sqlite:///{tmp_path}/g.db")
    events: list[tuple[str, bool]] = []
    g = Guardian(b, store, NoNews(), event=lambda cat, msg, level="info", data=None, notify=False:
                 events.append((msg, notify)))
    store.open_trade(ticket=1, symbol="EURUSD", direction=direction, strategy="momentum", timeframe="H1",
                     volume=0.2, entry_price=entry, requested_price=entry, slippage_pips=0, sl_initial=sl,
                     tp_initial=tp, sl=sl, tp=tp, open_time=open_time, risk_amount=40.0, mode="auto",
                     broker="test", analysis={"family": family}, trail=0.0, events=[])
    return g, b, store, events


def run(g, store, b, now, sl=None, tp=None, **kw):
    t = store.trades(status="open")[0]
    p = Position(1, "EURUSD", t["direction"], 0.2, t["entry_price"], sl if sl is not None else t["sl"],
                 tp if tp is not None else t["tp"], OPEN)
    g.manage([t], {1: p}, now, **kw)


# ---------- le scénario de l'utilisateur ----------
def test_red_candle_breaks_last_low_exits_before_the_stop(tmp_path):
    """+0,4 R, puis une grosse bougie rouge casse le dernier creux : un trader sort, le gardien aussi."""
    rows = PRE + ENTRY + UP
    g, b, store, events = setup(tmp_path, 1.1008, rows)
    run(g, store, b, after(rows))
    assert not b.modified and not b.closed, "à +0,4 R sans signal du marché, rien à faire"
    rows = rows + [(1.1008, 1.1009, 1.0988, 1.0989)]       # grosse bougie rouge, clôture sous le creux 1.0991
    b.frames["M15"] = frame(rows)
    b.price = 1.0989
    run(g, store, b, after(rows))
    assert b.closed == [1], "le dernier creux est cassé : sortie à -0,55 R au lieu d'attendre le stop à -1 R"
    an = store.trade_by_ticket(1)["analysis"]
    assert an["closed_by"] == "gardien" and "cassé" in an["close_note"]


def test_big_red_candle_without_break_tightens_stop(tmp_path):
    rows = PRE + ENTRY + UP + [(1.1008, 1.1009, 1.0997, 1.0998)]   # grosse bougie rouge, creux intact
    g, b, store, events = setup(tmp_path, 1.0998, rows)
    run(g, store, b, after(rows))
    assert not b.closed
    new_sl = b.modified[-1][1]
    assert 1.0990 < new_sl < 1.0997, "stop resserré juste sous la bougie (au lieu de 1.0980)"
    assert any("Grosse bougie contraire" in m and loud for m, loud in events), "prévenu sur Telegram"


def test_sell_mirror_green_candle_breaks_last_high(tmp_path):
    base = (1.1005, 1.1007, 1.1001, 1.1003)
    rows = ([base] * 40 + [(1.1004, 1.1009, 1.1002, 1.1004)] + [base] * 3 + [(1.1003, 1.1005, 1.0999, 1.1000)]
            + [(1.1000, 1.1001, 1.0996, 1.0997), (1.0997, 1.0998, 1.0993, 1.0994), (1.0994, 1.0995, 1.0991, 1.0992)]
            + [(1.0992, 1.1012, 1.0991, 1.1011)])          # grosse bougie verte au-dessus du sommet 1.1009
    g, b, store, _ = setup(tmp_path, 1.1011, rows, direction="SELL", sl=1.1020, tp=1.0960)
    run(g, store, b, after(rows))
    assert b.closed == [1]


# ---------- l'escalier ----------
def test_staircase_stop_follows_new_higher_low(tmp_path):
    rows = (PRE + ENTRY + UP + [(1.1006, 1.1007, 1.0997, 1.1002)]                       # repli : creux à 1.0997
            + [(1.1002, 1.1005, 1.1000, 1.1004), (1.1004, 1.1008, 1.1003, 1.1007), (1.1007, 1.1010, 1.1006, 1.1009)])
    g, b, store, events = setup(tmp_path, 1.1009, rows)                                  # +0,45 R
    run(g, store, b, after(rows))
    new_sl = b.modified[-1][1]
    assert 1.0990 < new_sl < 1.0997, "stop remonté sous le nouveau creux, avant même +0,5 R"
    assert any("Escalier" in m for m, _ in events)
    # le stop ne redescend jamais : un stop déjà plus haut reste en place
    b.modified.clear()
    run(g, store, b, after(rows), sl=1.1003)
    assert not b.modified


# ---------- volatilité ----------
def test_nervous_market_lets_the_trade_breathe(tmp_path):
    wide = [(c - 0.0001, c + 0.0010, c - 0.0008, c) for c in [1.1002 + 0.0001 * k for k in range(10)]]
    rows = PRE + ENTRY + wide                                                             # termine à +0,55 R
    g, b, store, _ = setup(tmp_path, 1.1011, rows)
    run(g, store, b, after(rows))
    assert g.reads[1].vol == "nerveux"
    assert not b.modified, "marché nerveux : pas de stop à l'entrée dès +0,5 R, on laisse respirer"


def test_calm_market_protects_earlier(tmp_path):
    calm = [(c - 0.0001, c + 0.0001, c - 0.0001, c) for c in [1.1001 + 0.0001 * k for k in range(9)]]
    rows = PRE + ENTRY + calm                                                             # termine à +0,45 R
    g, b, store, _ = setup(tmp_path, 1.1009, rows)
    run(g, store, b, after(rows))
    assert g.reads[1].vol == "calme"
    assert b.modified and b.modified[-1][1] == pytest.approx(1.1001, abs=1e-5), "calme : protégé dès +0,4 R"


# ---------- objectif ----------
def test_fading_move_pulls_target_closer(tmp_path):
    climb = [(c - 0.0002, c + 0.0001, c - 0.0003, c) for c in [1.1002 + 0.0002 * k for k in range(15)]]
    rows = PRE + ENTRY + climb                                                            # sommet 1.1030 (+1,5 R)
    g, b, store, events = setup(tmp_path, 1.1030, rows)
    run(g, store, b, after(rows))
    fall = [(1.1030, 1.1031, 1.1026, 1.1027), (1.1027, 1.1028, 1.1023, 1.1024), (1.1024, 1.1025, 1.1020, 1.1021)]
    rows = rows + fall
    b.frames["M15"] = frame(rows)
    b.price = 1.1021                                                                      # +1,05 R, ça faiblit
    b.modified.clear()
    run(g, store, b, after(rows))
    assert not b.closed
    tps = [m[2] for m in b.modified if m[2]]
    assert tps and tps[-1] == pytest.approx(1.1031, abs=2e-5), "objectif rapproché de 2 R à ~1,55 R"
    assert any("faiblit" in m for m, _ in events)


def test_obstacle_before_target(tmp_path):
    flat = (1.0995, 1.1005, 1.0990, 1.1000)
    h1_rows = [flat] * 60
    h1_rows[20] = (1.1000, 1.1030, 1.0995, 1.1000)
    h1_rows[40] = (1.1000, 1.1031, 1.0995, 1.1000)                                        # résistance touchée 2 fois
    h1 = frame(h1_rows, start=START - timedelta(hours=60), minutes=60)
    rows = PRE + ENTRY + UP[:2]
    g, b, store, events = setup(tmp_path, 1.1005, rows, h1=h1)
    run(g, store, b, after(rows))
    tps = [m[2] for m in b.modified if m[2]]
    assert tps and 1.1025 < tps[-1] < 1.10305, "objectif placé juste devant la résistance 1.1030 (au lieu de 1.1040)"
    assert any("Obstacle" in m for m, _ in events)


# ---------- temps, fondamental, signal inverse (sans bougies : le gardien fonctionne quand même) ----------
def test_stalling_trade_tightened_then_closed(tmp_path):
    g, b, store, _ = setup(tmp_path, 1.1002)
    run(g, store, b, OPEN + timedelta(hours=13))           # 13 bougies H1 sans avancer
    assert b.modified[-1][1] == pytest.approx(1.0990, abs=1e-5), "risque réduit de moitié"
    run(g, store, b, OPEN + timedelta(hours=25), sl=1.0990)
    assert b.closed == [1], "toujours rien après 24 bougies : capital libéré"


def test_macro_turning_against_protects_early(tmp_path):
    g, b, store, events = setup(tmp_path, 1.1007)          # +0,35 R
    run(g, store, b, OPEN + timedelta(minutes=30), macro=MacroView(usd=1.5, risk=0.0))
    assert b.modified and b.modified[-1][1] == pytest.approx(1.1001, abs=1e-5)
    assert any("fondamental" in m and loud for m, loud in events)


def test_opposite_signal_takes_profit_or_halves_risk(tmp_path):
    opp = {"EURUSD": [{"id": "x1", "direction": "SELL", "tf": "H1", "strategy": "momentum", "score": 72}]}
    g, b, store, _ = setup(tmp_path, 1.1006)               # +0,3 R
    run(g, store, b, OPEN + timedelta(minutes=30), opposite=opp)
    assert b.closed == [1], "signal inverse avec un gain : encaissé"


def test_opposite_signal_in_loss_halves_risk_once(tmp_path):
    opp = {"EURUSD": [{"id": "x2", "direction": "SELL", "tf": "H4", "strategy": "trend_pullback", "score": 70}]}
    g, b, store, _ = setup(tmp_path, 1.0996)               # -0,2 R
    run(g, store, b, OPEN + timedelta(minutes=30), opposite=opp)
    assert b.modified[-1][1] == pytest.approx(1.0988, abs=1e-5), "risque restant divisé par deux (-1 R -> -0,6 R)"
    b.modified.clear()
    run(g, store, b, OPEN + timedelta(minutes=50), sl=1.0988, opposite=opp)
    assert not b.modified, "le même signal n'est compté qu'une fois"


def test_weak_signals_ignored(tmp_path):
    """Une idée inverse sur une unité plus petite, ou trop faible, ne déclenche rien."""
    opp = {"EURUSD": [{"id": "a", "direction": "SELL", "tf": "M15", "strategy": "momentum", "score": 90},
                      {"id": "b", "direction": "SELL", "tf": "H1", "strategy": "momentum", "score": 40}]}
    g, b, store, _ = setup(tmp_path, 1.1006)
    run(g, store, b, OPEN + timedelta(minutes=30), opposite=opp)
    assert not b.closed and not b.modified


# ---------- anti-fuite ----------
def test_market_read_uses_only_closed_bars():
    rows = PRE + ENTRY + UP
    full = frame(rows)
    r1 = read_market(full, "BUY", OPEN, "M15")
    # ajouter une bougie FUTURE ne change pas la lecture faite sur les bougies passées
    r2 = read_market(frame(rows + [(1.1008, 1.1009, 1.0980, 1.0981)]).iloc[:-1], "BUY", OPEN, "M15")
    assert (r1.last_pivot, r1.broke, r1.momentum) == (r2.last_pivot, r2.broke, r2.momentum)
    assert r1.last_pivot == pytest.approx(1.0991)


# ---------- sécurité ----------
def test_market_read_error_never_disables_protection(tmp_path, monkeypatch):
    """Une erreur dans la lecture du marché ne coupe pas la gestion : les protections par le gain restent actives."""
    import forex_agent.brain.guardian as guardian_mod

    def boom(*a, **k):
        raise ValueError("bougies corrompues")

    monkeypatch.setattr(guardian_mod, "read_market", boom)
    monkeypatch.setattr(guardian_mod, "obstacles", boom)
    rows = PRE + ENTRY + UP + [(1.1008, 1.1013, 1.1007, 1.1012)]                        # +0,6 R
    g, b, store, events = setup(tmp_path, 1.1012, rows)
    run(g, store, b, after(rows))
    run(g, store, b, after(rows) + timedelta(seconds=20))
    assert b.modified and b.modified[-1][1] == pytest.approx(1.1001, abs=1e-5), "stop à l'entrée malgré l'erreur"
    warnings = [m for m, _ in events if "lecture du marché impossible" in m]
    assert len(warnings) == 1, "l'erreur est signalée une seule fois"
    assert not [m for m, _ in events if "gardien en erreur" in m]


def test_close_executed_but_still_visible_is_still_the_guardians(tmp_path):
    """Serveur d'une firme (16/12) : clôture exécutée (10009) mais position encore affichée -> c'est quand même le
    gardien qui ferme, jamais une « clôture manuelle » (qui mettait l'instrument en pause 2 h)."""
    from forex_agent.brain.discipline import Discipline
    g, b, store, _ = setup(tmp_path, 1.1002)
    b.close = lambda ticket, volume=None: OrderResult(False, False, ticket, retcode=10009, message="Clôture partielle")
    run(g, store, b, OPEN + timedelta(hours=13))
    run(g, store, b, OPEN + timedelta(hours=25), sl=1.0990)
    an = store.trades(status="open")[0]["analysis"]
    assert an["closed_by"] == "gardien" and "avance pas" in an["close_note"]
    assert not Discipline._closed_manually({"close_reason": "Clôture", "analysis": an})
    # un vrai refus du courtier (marché fermé...) ne marque rien : le gardien réessaiera
    (tmp_path / "b").mkdir()
    g, b, store, _ = setup(tmp_path / "b", 1.1002)
    b.close = lambda ticket, volume=None: OrderResult(False, False, ticket, retcode=10018, message="Marché fermé")
    run(g, store, b, OPEN + timedelta(hours=13))
    run(g, store, b, OPEN + timedelta(hours=25), sl=1.0990)
    assert "closed_by" not in store.trades(status="open")[0]["analysis"]


# ---------- gain devenu instable : le stop passe en positif avant le rouge (choix de l'utilisateur, 17/12) ----------
def test_unstable_gain_moves_stop_into_profit(tmp_path):
    """+0,4 R, puis une bougie clôture contre le trade (0,25 R) : le stop monte au-dessus de l'entrée."""
    rows = PRE + ENTRY + UP
    g, b, store, events = setup(tmp_path, 1.1008, rows)
    run(g, store, b, after(rows))
    rows = rows + [(1.1009, 1.1010, 1.1002, 1.1003)]       # bougie contraire de 6 pips (0,3 R), encore +0,15 R
    b.frames["M15"] = frame(rows)
    b.price = 1.1003
    run(g, store, b, after(rows))
    assert not b.closed
    assert b.modified and b.modified[-1][1] == pytest.approx(1.1001, abs=1e-5), "stop au prix d'entrée + 0,05 R"
    assert any("instable" in m and loud for m, loud in events), "prévenu sur Telegram"


def test_unstable_gain_already_fallen_back_exits_before_red(tmp_path):
    rows = PRE + ENTRY + UP
    g, b, store, _ = setup(tmp_path, 1.1008, rows)
    run(g, store, b, after(rows))
    rows = rows + [(1.1008, 1.1009, 1.1000, 1.1001)]       # bougie contraire de 7 pips : retombé à +0,05 R
    b.frames["M15"] = frame(rows)
    b.price = 1.1001
    run(g, store, b, after(rows))
    assert b.closed == [1], "sortie à l'équilibre plutôt que d'attendre le stop à -1 R"
    an = store.trade_by_ticket(1)["analysis"]
    assert an["closed_by"] == "gardien" and "instable" in an["close_note"]


def test_small_pullback_or_never_in_profit_is_not_unstable(tmp_path):
    rows = PRE + ENTRY + UP
    g, b, store, _ = setup(tmp_path, 1.1008, rows)
    run(g, store, b, after(rows))
    rows = rows + [(1.1008, 1.1009, 1.1005, 1.1006)]       # petit recul de 2 pips (0,1 R) : normal
    b.frames["M15"] = frame(rows)
    b.price = 1.1006
    run(g, store, b, after(rows))
    assert not b.closed and not b.modified
    # un trade qui n'a jamais gagné 0,2 R garde son stop d'origine malgré une bougie contraire moyenne
    rows2 = PRE + ENTRY + [(1.1000, 1.1003, 1.0999, 1.1002), (1.1002, 1.1003, 1.0996, 1.0997)]
    (tmp_path / "b").mkdir()
    g2, b2, store2, _ = setup(tmp_path / "b", 1.1002, rows2[:-1])
    run(g2, store2, b2, after(rows2[:-1]))
    b2.frames["M15"], b2.price = frame(rows2), 1.0997
    run(g2, store2, b2, after(rows2))
    assert not b2.closed and not b2.modified
