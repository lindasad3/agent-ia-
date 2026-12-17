"""Connecteur MT5 testé contre un faux module MetaTrader5 (le vrai n'existe que sous Windows)."""
from types import SimpleNamespace as NS

from forex_agent.execution.mt5_broker import MT5Broker
from forex_agent.models import OrderRequest


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_REAL = 0, 2
    TRADE_ACTION_DEAL, TRADE_ACTION_SLTP = 1, 6
    ORDER_TYPE_BUY, ORDER_TYPE_SELL = 0, 1
    POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    ORDER_TIME_GTC = 0
    DEAL_ENTRY_IN, DEAL_ENTRY_OUT = 0, 1
    DEAL_TYPE_BUY = 0
    DEAL_REASON_SL, DEAL_REASON_TP = 4, 5
    TIMEFRAME_H1 = 16385

    def __init__(self, trade_mode=0, retcodes=(10009,), names=None, filling_mode=2, tick_time=1_700_000_000,
                 session_login=123, real_password="x", terminal_connected=True):
        self.session_login = session_login      # compte sur lequel le terminal est déjà connecté (None = aucun)
        self.real_password = real_password
        self.terminal_connected = terminal_connected
        self.login_calls = []
        self.init_calls = []
        self.trade_mode = trade_mode
        self.retcodes = list(retcodes)
        self.positions = {}
        self.sent = []
        self.names = names
        self.filling_mode = filling_mode
        self.tick_time = tick_time

    def initialize(self, **kw):
        self.init_calls.append(kw)
        if "password" in kw and kw["password"] != self.real_password:
            self._err = (-6, "Terminal: Authorization failed")
            return False
        return True

    def login(self, login, password="", server=""):
        self.login_calls.append(login)
        if password != self.real_password:
            self._err = (-6, "Terminal: Authorization failed")
            return False
        self.session_login = login
        return True

    def shutdown(self): pass
    def last_error(self): return getattr(self, "_err", (1, "Success"))

    def account_info(self):
        if self.session_login is None:
            return None
        return NS(trade_mode=self.trade_mode, balance=1000.0, equity=1000.0, margin_free=900.0, currency="USD",
                  leverage=100, login=self.session_login, server="Demo", name="test", trade_allowed=True, trade_expert=True)

    def terminal_info(self): return NS(connected=self.terminal_connected, trade_allowed=True, name="MT5", build=5000, path="C:/MT5")
    def symbols_get(self): return [NS(name=n) for n in (self.names or ["EURUSD", "GBPUSD", "XAUUSD"])]

    def symbol_info(self, s):
        if self.names is not None and s not in self.names:
            return None
        return NS(visible=True, digits=5, point=0.00001, volume_min=0.01, volume_max=50, volume_step=0.01,
                  trade_contract_size=100000, trade_tick_value=1.0, trade_tick_size=0.00001, filling_mode=self.filling_mode)
    def symbol_select(self, s, v): return True
    def symbol_info_tick(self, s): return NS(bid=1.1000, ask=1.1001, time=self.tick_time)

    def order_check(self, r):
        # Simule un broker qui n'accepte que FOK
        if self.filling_mode == 0 and r.get("type_filling") != self.ORDER_FILLING_FOK and "position" not in r:
            return NS(retcode=10030, comment="Unsupported filling mode")
        return NS(retcode=0, comment="")

    def order_send(self, r):
        self.sent.append(r)
        if r["action"] == self.TRADE_ACTION_SLTP:
            p = self.positions[r["position"]]
            p.sl, p.tp = r["sl"], r["tp"]
            return NS(retcode=10009, comment="")
        if "position" in r:
            self.positions.pop(r["position"], None)
            return NS(retcode=10009, deal=9, price=r["price"], volume=r["volume"], comment="")
        code = self.retcodes.pop(0) if self.retcodes else 10009
        if code != 10009:
            return NS(retcode=code, comment="err", order=0, deal=0)
        t = 5000 + len(self.sent)
        self.positions[t] = NS(ticket=t, symbol=r["symbol"], type=r["type"], volume=r["volume"], price_open=r["price"] + 0.00002,
                               sl=r["sl"], tp=r["tp"], time=1_700_000_000, profit=0.0, swap=0.0, comment=r["comment"],
                               magic=r["magic"], price_current=r["price"])
        return NS(retcode=10009, order=t, deal=t + 1, price=r["price"], volume=r["volume"], comment="done")

    def positions_get(self, ticket=None):
        if ticket is not None:
            return [self.positions[ticket]] if ticket in self.positions else []
        return list(self.positions.values())

    def history_deals_get(self, *a, **kw): return []
    def orders_get(self): return []


def broker(symbols=None, offset=None, **kw):
    b = MT5Broker(123, "x", "Demo", mt5_module=FakeMT5(**kw), symbols=symbols, server_utc_offset=offset)
    assert b.connect()
    return b


def req(vol=0.10):
    return OrderRequest("EURUSD", "BUY", vol, 1.0980, 1.1040)


def test_execution_verified_with_slippage():
    b = broker()
    r = b.place_market(req())
    assert r.ok and r.verified and r.ticket in b.mt5.positions
    assert abs(r.slippage_pips - 0.2) < 1e-6  # fill 2 points au-dessus de l'ask
    assert b.mt5.sent[0]["type_filling"] == FakeMT5.ORDER_FILLING_IOC


def test_requote_retried_then_success():
    b = broker(retcodes=(10004, 10009))
    r = b.place_market(req())
    assert r.ok and r.attempts == 2


def test_rejection_not_retried():
    b = broker(retcodes=(10019,))
    r = b.place_market(req())
    assert not r.ok and r.retcode == 10019 and "insuffisants" in r.message


def test_invalid_volume():
    r = broker().place_market(req(vol=0.015))
    assert not r.ok and "Volume invalide" in r.message


def test_live_account_refused():
    b = MT5Broker(1, "x", "Live", mt5_module=FakeMT5(trade_mode=2))
    assert not b.connect() and "RÉEL" in b.last_error


def test_modify_and_close():
    b = broker()
    r = b.place_market(req())
    m = b.modify(r.ticket, 1.1001, None)
    assert m.ok and m.verified and m.sl == 1.1001
    c = b.close(r.ticket)
    assert c.ok and c.verified and r.ticket not in b.mt5.positions


def test_symbol_suffix_and_alias_detection():
    b = broker(symbols=["EURUSD", "XAUUSD", "USDJPY"], names=["EURUSDm", "GBPUSDm", "GOLDm", "EURUSD.pro.long"])
    assert b.symbol_map["EURUSD"] == "EURUSDm" and b.symbol_map["XAUUSD"] == "GOLDm"
    assert b.missing_symbols == ["USDJPY"]
    r = b.place_market(req())
    assert r.ok and b.mt5.sent[-1]["symbol"] == "EURUSDm"
    assert b.positions()[0].symbol == "EURUSD"  # renvoyé sous le nom de l'agent


def test_filling_mode_fallback():
    b = broker(filling_mode=0)  # le symbole n'annonce rien, le broker n'accepte que FOK
    r = b.place_market(req())
    assert r.ok and b.mt5.sent[-1]["type_filling"] == FakeMT5.ORDER_FILLING_FOK


def test_server_offset_configured_and_detected():
    import time as _t
    assert broker(offset=3).server_offset.total_seconds() == 3 * 3600
    fresh = broker(tick_time=int(_t.time()) + 2 * 3600 + 5)
    assert fresh.server_offset.total_seconds() == 2 * 3600 and fresh.offset_source == "détecté"
    stale = broker(tick_time=int(_t.time()) - 40 * 3600 - 1234)  # week-end : dernier tick vendredi
    assert stale.server_offset.total_seconds() == 0 and "non détecté" in stale.offset_source


def test_diagnostics():
    d = broker().diagnostics()
    assert d["account"]["demo"] is True and d["connected"] is True


def test_attaches_to_existing_session_without_reauth():
    """Coupure passagère : le terminal a sa session, l'agent se rattache sans renvoyer le mot de passe."""
    b = MT5Broker(123, "MAUVAIS", "Demo", mt5_module=FakeMT5(session_login=123))
    assert b.connect()
    assert b.mt5.login_calls == [] and all("password" not in k for k in b.mt5.init_calls)
    ok, msg = b.verify_credentials()  # mais l'assistant détecte le mauvais mot de passe
    assert not ok and "setup.py mt5" in msg


def test_logs_in_when_terminal_has_no_session():
    b = MT5Broker(123, "x", "Demo", mt5_module=FakeMT5(session_login=None))
    assert b.connect() and b.mt5.login_calls == [123]


def test_wrong_password_clear_error():
    b = MT5Broker(123, "MAUVAIS", "Demo", mt5_module=FakeMT5(session_login=None))
    assert not b.connect() and "mot de passe ou serveur refusé" in b.last_error


def test_terminal_not_connected_to_server():
    b = MT5Broker(123, "x", "Demo", mt5_module=FakeMT5(terminal_connected=False))
    assert not b.connect() and "pas connecté au serveur" in b.last_error and b.mt5.login_calls == []


def test_nasdaq_found_under_broker_names_and_descriptions():
    b = broker(symbols=["XAUUSD", "NAS100"], names=["EURUSD", "GOLD", "USTEC"])
    b.resolve_symbols(["XAUUSD", "NAS100"])
    assert b.symbol_map["NAS100"] == "USTEC" and b.symbol_map["XAUUSD"] == "GOLD" and not b.missing_symbols
    b2 = broker(symbols=["NAS100"], names=["EURUSD"])
    b2.mt5.symbols_get = lambda: [NS(name="EURUSD", description="Euro vs US Dollar"),
                                  NS(name="#NQ", description="Nasdaq 100 Index CFD")]
    b2.resolve_symbols(["NAS100"])
    assert b2.symbol_map["NAS100"] == "#NQ"
    b3 = broker(symbols=["NAS100"], names=["EURUSD", "GBPUSD"])
    b3.resolve_symbols(["NAS100"])
    assert b3.missing_symbols == ["NAS100"]


def test_index_spec_uses_points_and_no_commission():
    from forex_agent.symbols import get_spec
    n = get_spec("NAS100")
    assert n.asset == "index" and n.pip_size == 1.0 and n.commission_per_lot == 0.0 and n.pips(25.0) == 25.0
    assert get_spec("EURUSD").asset == "fx" and get_spec("XAUUSD").asset == "metal"


def test_symbol_closed_to_trading_is_flagged_or_replaced():
    """MetaQuotes-Demo : NAS100 visible mais « Trade : Disabled » → un autre nom ouvert au trading est préféré,
    sinon l'instrument est signalé comme fermé (lu, jamais tradé)."""
    b = broker(symbols=["NAS100"], names=["EURUSD"])
    b.mt5.symbols_get = lambda: [NS(name="EURUSD", trade_mode=4), NS(name="NAS100", trade_mode=0),
                                 NS(name="USTEC", trade_mode=4)]
    b.resolve_symbols(["NAS100"])
    assert b.symbol_map["NAS100"] == "USTEC" and not b.disabled_symbols
    b2 = broker(symbols=["NAS100"], names=["EURUSD"])
    b2.symbol_map = {"NAS100": "NAS100"}                      # carte écrite autrefois dans .env
    b2.mt5.symbols_get = lambda: [NS(name="EURUSD", trade_mode=4), NS(name="NAS100", trade_mode=0)]
    b2.resolve_symbols(["NAS100", "EURUSD"])
    assert b2.disabled_symbols == ["NAS100"] and not b2.missing_symbols and b2.symbol_map["NAS100"] == "NAS100"


def test_account_of_another_login_is_never_used():
    """Terminal passé sur un autre compte : ses chiffres ne servent jamais aux limites de risque, reconnexion."""
    import pytest
    b = MT5Broker(123, "x", "Demo", mt5_module=FakeMT5(session_login=123))
    assert b.connect() and b.account().login == 123
    b.mt5.session_login = 999
    with pytest.raises(ConnectionError, match="compte 999 au lieu de 123"):
        b.account()
    assert not b.is_connected(), "la boucle se reconnecte au bon compte au cycle suivant"
    assert b.connect() and b.account().login == 123 and b.mt5.login_calls == [123]


# ---------- serveur d'une firme (vu le 16/12) ----------
class SlowCloseMT5(FakeMT5):
    """La position reste visible quelques lectures après une clôture exécutée (serveur plus lent que le démo)."""

    def __init__(self, lag=3, **kw):
        super().__init__(**kw)
        self.lag, self.ghost = lag, {}

    def order_send(self, r):
        if "position" in r and r["action"] != self.TRADE_ACTION_SLTP:
            self.ghost[r["position"]] = [self.positions[r["position"]], self.lag]
        return super().order_send(r)

    def positions_get(self, ticket=None):
        if ticket in self.ghost and self.ghost[ticket][1] > 0:
            self.ghost[ticket][1] -= 1
            return [self.ghost[ticket][0]]
        return super().positions_get(ticket)


def test_close_waits_for_a_slow_server_before_concluding(monkeypatch):
    monkeypatch.setattr("forex_agent.execution.mt5_broker.time.sleep", lambda s: None)
    b = MT5Broker(123, "x", "Demo", mt5_module=SlowCloseMT5(lag=4))
    assert b.connect()
    c = b.close(b.place_market(req()).ticket)
    assert c.ok and c.verified and c.message == "Position clôturée et vérifiée"
    # position toujours là après l'attente : pas de fausse victoire, le gardien réessaiera
    b = MT5Broker(123, "x", "Demo", mt5_module=SlowCloseMT5(lag=1000))
    assert b.connect()
    c = b.close(b.place_market(req()).ticket)
    assert not c.ok and c.retcode == 10009 and c.message == "Clôture partielle"


class GoldMT5(FakeMT5):
    """Or chez un broker dont on lit le spread des bougies M15 (en points de 0,01 $)."""
    TIMEFRAME_M15 = 15

    def __init__(self, spread_points, **kw):
        super().__init__(**kw)
        self.spread_points = spread_points
        self.rate_calls = 0

    def symbol_info(self, s):
        i = super().symbol_info(s)
        if i is not None and s == "XAUUSD":
            i.digits, i.point, i.trade_contract_size = 2, 0.01, 100
        return i

    def copy_rates_from_pos(self, s, tf, start, n):
        import numpy as np
        self.rate_calls += 1
        dt = [("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"),
              ("tick_volume", "i8"), ("spread", "i4"), ("real_volume", "i8")]
        return np.array([(1_700_000_000 + 900 * k, 1.0, 1.0, 1.0, 1.0, 10, self.spread_points, 0) for k in range(n)],
                        dtype=dt)


def test_usual_spread_follows_a_wider_broker_but_never_narrows():
    # firme : or à 0,38 $ d'habitude -> le spread « normal » devient 3,8 pips (au lieu des 2,5 du démo)
    wide = MT5Broker(123, "x", "Demo", mt5_module=GoldMT5(spread_points=38))
    assert wide.connect()
    assert abs(wide.symbol_spec("XAUUSD").typical_spread_pips - 3.8) < 1e-9
    wide.symbol_spec("XAUUSD")
    assert wide.mt5.rate_calls == 1, "mesuré une fois par heure, pas à chaque cycle"
    # broker aussi serré que le démo : rien ne change
    tight = MT5Broker(123, "x", "Demo", mt5_module=GoldMT5(spread_points=12))
    assert tight.connect()
    assert tight.symbol_spec("XAUUSD").typical_spread_pips == 2.5
    # mesure impossible : le spread habituel du code s'applique
    assert broker().symbol_spec("XAUUSD").typical_spread_pips == 2.5


class GoldTicksMT5(GoldMT5):
    """Firme : les bougies gardent le spread le plus bas (0,25 $), les vrais prix montrent 0,40 $ d'écart d'habitude."""
    COPY_TICKS_INFO = 2

    def __init__(self, tick_spread, n_ticks=5000, **kw):
        super().__init__(spread_points=25, **kw)
        self.tick_spread, self.n_ticks = tick_spread, n_ticks

    def copy_ticks_from(self, s, since, count, flags):
        import numpy as np
        dt = [("time", "i8"), ("bid", "f8"), ("ask", "f8"), ("last", "f8"), ("volume", "i8")]
        sp = [self.tick_spread] * (self.n_ticks - 50) + [2.0] * 50          # quelques pics ne déplacent pas la médiane
        return np.array([(1_700_000_000 + k, 2000.0, 2000.0 + x, 0.0, 0) for k, x in enumerate(sp)], dtype=dt)


def test_usual_spread_is_read_on_real_prices_not_on_bar_minimums():
    b = MT5Broker(123, "x", "Demo", mt5_module=GoldTicksMT5(tick_spread=0.40))
    assert b.connect()
    assert abs(b.symbol_spec("XAUUSD").typical_spread_pips - 4.0) < 1e-6, "0,40 $ = 4 pips, pas les 2,5 des bougies"
    assert b.mt5.rate_calls == 0
    # trop peu de prix (marché fermé) : on retombe sur les bougies
    few = MT5Broker(123, "x", "Demo", mt5_module=GoldTicksMT5(tick_spread=0.40, n_ticks=100))
    assert few.connect()
    assert few.symbol_spec("XAUUSD").typical_spread_pips == 2.5
