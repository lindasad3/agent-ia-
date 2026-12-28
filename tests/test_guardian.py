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


# ---------- panier protégé (choix de l'utilisateur le 10/12) ----------
def _basket_positions(gains, first=1):
    return {k: Position(k, "EURUSD", "BUY", 0.2, 1.1000, 1.0980, 1.1040, TUE_10, profit=g, price_current=1.1002)
            for k, g in enumerate(gains, first)}


def _basket(tmp_path):
    g, b, store = mk(tmp_path, 1.1002)
    events = []
    g.event = lambda cat, msg, level="info", data=None, notify=False: events.append((msg, notify))
    for k in range(1, 5):
        trade(store, ticket=k)                     # risque 40 chacune : 1 R du panier = 40
    return g, b, store, events, sorted(store.trades(status="open"), key=lambda t: t["ticket"])


def test_basket_protected_then_closed_when_half_of_best_gain_is_given_back(tmp_path):
    """4 positions en gain ensemble (le cas du 10/12 : or, argent, GBPUSD, AUDUSD vendus contre le dollar) :
    l'agent garde au moins la moitié du meilleur gain total du panier, sans couper les gros gains avant."""
    g, b, store, events, trades = _basket(tmp_path)
    g.manage(trades[:3], _basket_positions([20, 20, 20]), TUE_10)
    assert not g.basket, "3 positions seulement : rien"
    g.manage(trades, _basket_positions([30, 30, 30, -1]), TUE_10)
    assert not g.basket, "une position en perte : rien"
    g.manage(trades, _basket_positions([5, 5, 5, 5]), TUE_10)
    assert not g.basket, "gain total < 1 R : rien (pas de fermeture à 15 $)"
    g.manage(trades, _basket_positions([15, 15, 15, 15]), TUE_10)
    assert g.basket["peak"] == 60 and not b.closed
    assert any("Panier protégé" in m and n for m, n in events)
    g.manage(trades, _basket_positions([25, 25, 25, 25]), TUE_10)
    g.manage(trades, _basket_positions([15, 15, 15, 15]), TUE_10)
    assert g.basket["peak"] == 100 and not b.closed, "60 > la moitié de 100 : elles continuent"
    g2 = Guardian(b, store, NoNews(), GuardianConfig())
    assert g2.basket["peak"] == 100, "le panier survit à un redémarrage"
    g.manage(trades, _basket_positions([12, 12, 12, 12]), TUE_10)
    assert sorted(b.closed) == [1, 2, 3, 4] and not g.basket
    assert sum(1 for m, n in events if "Panier fermé" in m and n) == 1
    assert not any(n for m, n in events if "clôturé à" in m), "un seul message pour le panier, pas un par position"


def test_basket_counts_a_member_closed_on_its_own(tmp_path):
    g, b, store, events, trades = _basket(tmp_path)
    g.manage(trades, _basket_positions([15, 15, 15, 15]), TUE_10)          # armé, meilleur total 60
    g.manage(trades[:3], _basket_positions([3, 3, 3]), TUE_10)
    assert not b.closed, "la position 4 a fermé mais son résultat n'est pas encore enregistré : on attend"
    store.update_trade(4, status="closed", pnl=40.0, close_time=TUE_10)
    g.manage(trades[:3], _basket_positions([3, 3, 3]), TUE_10)
    assert not b.closed and g.basket["peak"] == 60, "40 gagnés + 9 = 49 > 30 : on continue"
    g.manage(trades[:3], _basket_positions([-4, -4, -4]), TUE_10)
    assert sorted(b.closed) == [1, 2, 3], "40 - 12 = 28 <= 30 : le reste du panier est fermé"


# ---- /securise (choix de l'utilisateur le 28/12) : « on sécurise dès que c'est en positif, même 2 $ ; si ça monte tant
# mieux, si ça redescend on a sécurisé les 1 ou 2 $ » ; puis I-009 remise : sortie d'un trade resté dans le rouge
def test_secure_moves_the_stop_above_entry_at_the_first_small_gain(tmp_path):
    g, b, store = mk(tmp_path, 1.1003)   # +0,15 R seulement (stop initial 20 pips, spread 0,8 pip)
    sent = []
    g.event = lambda cat, msg, level="info", data=None, notify=False: sent.append((msg, notify))
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    assert not b.modified, "sans /securise : rien avant +0,5 R (version du 18/12)"
    g.secure = True
    g.manage([t], pos(t), TUE_10)
    # commission 7 $/lot x 0,2 lot = 1,40 $ sur 40 $ risqués = 0,035 R, + 0,01 R -> 0,045 R = 0,9 pip -> 1.10009
    assert b.modified and b.modified[-1][1] == pytest.approx(1.10009, abs=1e-5), "stop au zéro, frais payés"
    assert any(n and m.startswith("🔒") and "ne peut plus perdre" in m for m, n in sent)


def test_secure_waits_until_the_stop_can_sit_two_spreads_below_the_price(tmp_path):
    g, b, store = mk(tmp_path, 1.1002)   # +0,10 R : un stop à +0,045 R serait collé au prix (< 2 spreads)
    g.secure = True
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    assert not b.modified


def test_secure_retries_a_refused_stop_once_the_price_has_moved(tmp_path):
    g, b, store = mk(tmp_path, 1.1003)
    g.secure = True
    answers = [OrderResult(False, message="Invalid stops"), OrderResult(True, True, 1, sl=1.10009)]
    calls = []
    b.modify = lambda ticket, sl, tp: (calls.append(sl), answers.pop(0))[1]
    t = trade(store)
    g.manage([t], pos(t), TUE_10)
    g.manage([t], pos(t), TUE_10)
    assert len(calls) == 1, "même prix : pas de nouvel essai à chaque cycle"
    b.price = 1.1005
    g.manage([t], pos(t), TUE_10)
    assert len(calls) == 2 and calls[-1] == pytest.approx(1.10009, abs=1e-5)


def test_secure_closes_a_trade_still_in_the_red_after_four_bars(tmp_path):
    from datetime import timedelta
    g, b, store = mk(tmp_path, 1.0995)   # -0,25 R
    g.secure = True
    t = trade(store)
    g.manage([t], pos(t), TUE_10 + timedelta(hours=3))
    assert not b.closed, "3 bougies H1 : on laisse encore sa chance"
    g.manage([t], pos(t), TUE_10 + timedelta(hours=4))
    assert b.closed == [1], "toujours dans le rouge après 4 bougies : la plus petite perte possible"


def test_secure_checks_the_red_only_once(tmp_path):
    from datetime import timedelta
    g, b, store = mk(tmp_path, 1.1001)   # légèrement positif à la 4e bougie
    g.secure = True
    t = trade(store)
    g.manage([t], pos(t), TUE_10 + timedelta(hours=4))
    b.price = 1.0995
    g.manage([t], pos(t), TUE_10 + timedelta(hours=5))
    assert not b.closed, "positif au moment du contrôle : le trade garde son stop"


def test_red_rule_off_without_secure(tmp_path):
    from datetime import timedelta
    g, b, store = mk(tmp_path, 1.0995)
    t = trade(store)
    g.manage([t], pos(t), TUE_10 + timedelta(hours=6))
    assert not b.closed, "/securise off : version du 18/12"
