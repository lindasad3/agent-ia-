"""Cerveau « présent » : familles, fenêtres de session, filtres du présent, règles d'organisation."""
from datetime import datetime, timedelta, timezone

from forex_agent.analysis.macro import MacroView
from forex_agent.brain.present import (FAMILIES, Opportunity, PresentBrain, PresentConfig, family_of, in_rollover,
                                       in_window)
from forex_agent.models import Candidate, Position
from forex_agent.symbols import get_spec

TUE_10 = datetime(2025, 3, 4, 10, 0, tzinfo=timezone.utc)   # mardi 10h UTC (Londres)
TUE_15 = datetime(2025, 3, 4, 15, 0, tzinfo=timezone.utc)   # ouverture US
TUE_18 = datetime(2025, 3, 4, 18, 0, tzinfo=timezone.utc)
TUE_2230 = datetime(2025, 3, 4, 22, 30, tzinfo=timezone.utc)


def brain(**kw):
    return PresentBrain([], PresentConfig(**kw))


def opp(symbol="EURUSD", direction="BUY", entry=1.1000, sl=1.0980, tp=1.1040, family="moyen", now=TUE_10, **kw):
    return Opportunity(symbol, kw.get("tf", "H1"), kw.get("strategy", "momentum"), direction, entry, sl, tp,
                       kw.get("score", 70.0), ["test"], "TREND_UP", family, kw.get("trail", 0.0),
                       now, now, now + timedelta(hours=2))


def ev(b, o, bid, ask, risk_amount=50.0, macro=None, now=TUE_10, symbol=None):
    spec = get_spec(symbol or o.symbol)
    vpu = 100_000.0 if spec.asset == "fx" else 100.0
    b.evaluate(o, bid, ask, spec, vpu, risk_amount, macro or MacroView(), now)
    return o


def test_families_and_tp_caps():
    assert family_of("session_breakout", "M15", 0) == "petit"
    assert family_of("trend_trail", "H1", 0.003) == "grand"
    assert family_of("trend_breakout", "H4", 0) == "grand"
    assert family_of("momentum", "M15", 0) == "petit"
    assert family_of("momentum", "H1", 0) == "moyen"
    assert family_of("trend_pullback", "H4", 0) == "moyen"
    # l'objectif suit la famille : jamais plus loin que 1 R / 2 R / 3 R
    c = Candidate("momentum", "BUY", 1.1000, 1.0980, 1.1200, 70)  # la stratégie propose 10 R
    assert PresentBrain._family_tp(c, "petit") == 1.1020
    assert PresentBrain._family_tp(c, "moyen") == 1.1040
    assert PresentBrain._family_tp(c, "grand") == 1.1060


def test_windows_and_rollover():
    assert in_window("XAUUSD", TUE_10) and in_window("XAUUSD", TUE_15)
    assert not in_window("XAUUSD", TUE_18)
    assert in_window("NAS100", TUE_15) and not in_window("NAS100", TUE_10)
    assert in_window("XAGUSD", TUE_10) and not in_window("XAGUSD", TUE_18), "l'argent vit aux heures de l'or"
    assert in_window("QQQM", TUE_15) and not in_window("QQQM", TUE_10) and not in_window("QQQM", TUE_18)
    assert in_window("EURUSD", TUE_10) and not in_window("EURUSD", TUE_18), "devises : Londres + New York"
    assert in_rollover(TUE_2230) and not in_rollover(TUE_10)


class _Bars:
    """Bougies minimales pour detect() : une bougie clôturée, ATR 1."""
    def __init__(self, t):
        self.index = [t]
        self.n = 1
        self._d = {"close": [100.0], "atr": [1.0], "regime": ["TREND_UP"]}

    def __contains__(self, k):
        return k in self._d

    def __getitem__(self, k):
        return self._d[k]


class _Fixed:
    def __init__(self, name, trail=0.0):
        self.name, self.trail, self.enabled = name, trail, True

    def evaluate(self, F, i):
        return Candidate(self.name, "BUY", 100.0, 99.0, 103.0, 75, ["test"], trail=self.trail)


def test_qqqm_only_small_intraday_trades():
    """QQQM (ETF NASDAQ-100, fermé la nuit) : seulement des petits gains M15 dans la fenêtre de l'ouverture US."""
    b = PresentBrain([_Fixed("momentum"), _Fixed("session_breakout"), _Fixed("trend_trail", 3.0)], PresentConfig())
    got = b.detect("QQQM", "M15", _Bars(TUE_15), 0, TUE_15)
    assert got and all(o.family == "petit" for o in got)
    assert not b.detect("QQQM", "H1", _Bars(TUE_15), 0, TUE_15), "pas de moyen/gros gain : jamais gardé la nuit"
    assert not b.detect("QQQM", "H4", _Bars(TUE_15), 0, TUE_15)
    assert not b.detect("QQQM", "M15", _Bars(TUE_18), 0, TUE_18), "hors de la fenêtre US"
    assert {o.family for o in b.detect("XAGUSD", "H4", _Bars(TUE_10), 0, TUE_10)} >= {"grand"}


def test_nasdaq_and_qqqm_never_together():
    b = brain()
    nas = [Position(1, "NAS100", "BUY", 0.1, 21000, 20950, 21100, TUE_15)]
    ok, why = b.eligible(opp(symbol="QQQM", entry=250.0, sl=249.0, tp=251.0, family="petit", now=TUE_15), nas, {})
    assert not ok and "jamais deux" in why, "QQQM et NAS100 : le même marché"
    qqqm = [Position(2, "QQQM", "SELL", 10, 250.0, 251.0, 249.0, TUE_15)]
    ok, why = b.eligible(opp(symbol="NAS100", entry=21000, sl=20950, tp=21100, now=TUE_15), qqqm, {})
    assert not ok and "jamais deux" in why


def test_present_filters():
    b = brain()
    # prix déjà parti vers l'objectif -> trop tard
    o = ev(b, opp(), 1.1005, 1.10058)
    assert o.status == "écartée" and "trop tard" in o.status_reason
    # prix parti vers le stop -> signal qui échoue
    o = ev(b, opp(), 1.0988, 1.09888)
    assert o.status == "écartée" and "stop" in o.status_reason
    # spread anormalement large -> on attend (non définitif)
    o = ev(b, opp(), 1.1000, 1.1003)
    assert o.status == "bloquée" and "spread" in o.status_reason.lower()
    # frais trop lourds pour un stop minuscule -> écartée
    o = ev(b, opp(sl=1.0995), 1.1000, 1.10008)
    assert o.status == "écartée" and "frais" in o.status_reason
    # heure de rollover -> aucune entrée
    o = ev(b, opp(now=TUE_2230), 1.1000, 1.10008, now=TUE_2230)
    assert o.status == "bloquée" and "rollover" in o.status_reason
    # cas sain -> prête
    o = ev(b, opp(), 1.1000, 1.10008)
    assert o.status == "prête" and o.cost_r <= 0.10


def test_small_family_window_and_macro_veto():
    b = brain()
    # petit gain hors fenêtre -> écarté
    o = opp(symbol="XAUUSD", family="petit", entry=2900.0, sl=2894.0, tp=2906.0, now=TUE_18)
    ev(b, o, 2900.0, 2900.3, now=TUE_18)
    assert o.status == "écartée" and "fenêtre" in o.status_reason
    # petit gain à contre-courant du fondamental (dollar très fort -> or acheté) -> écarté
    o = opp(symbol="XAUUSD", family="petit", entry=2900.0, sl=2894.0, tp=2906.0)
    ev(b, o, 2900.0, 2900.3, macro=MacroView(usd=1.5, risk=0.0))
    assert o.status == "écartée" and "contre-courant" in o.status_reason
    # aligné -> prêt
    o = opp(symbol="XAUUSD", family="petit", entry=2900.0, sl=2894.0, tp=2906.0)
    ev(b, o, 2900.0, 2900.3, macro=MacroView(usd=-1.0))
    assert o.status == "prête" and o.tilt > 0


def test_one_per_instrument_and_currency_stacking():
    b = brain()
    now = TUE_10
    pos = [Position(1, "EURUSD", "BUY", 0.2, 1.10, 1.098, 1.104, now),
           Position(2, "XAUUSD", "BUY", 0.05, 2900, 2890, 2920, now)]
    ok, why = b.eligible(opp(symbol="EURUSD"), pos, {})
    assert not ok and "jamais deux" in why
    # EURUSD BUY et XAUUSD BUY parient déjà 2 fois contre le dollar : un 3e pari anti-dollar est refusé
    ok, why = b.eligible(opp(symbol="USDCHF", direction="SELL", entry=0.88, sl=0.882, tp=0.876), pos, {})
    assert not ok and "USD" in why
    # le même instrument dans l'autre sens du dollar passe
    ok, _ = b.eligible(opp(symbol="USDCHF", direction="BUY", entry=0.88, sl=0.878, tp=0.884), pos, {})
    assert ok


def test_family_quotas_and_ranking():
    b = brain(priority_symbols=("XAUUSD", "NAS100"))
    ok, why = b.eligible(opp(), [], {"moyen": FAMILIES["moyen"]["quota"]})
    assert not ok and "quota" in why
    a = opp(symbol="EURUSD", score=90)
    g = opp(symbol="XAUUSD", score=60, entry=2900.0, sl=2894.0, tp=2906.0)
    for o in (a, g):
        o.status = "prête"
    ranked = b.rank([a, g])
    assert ranked[0].symbol == "EURUSD", "tous les instruments ont la même importance : la meilleure idée passe devant"


def test_signal_size_follows_family_and_discipline():
    b = brain()
    o = opp(family="petit")
    o.cost_r, o.tilt = 0.05, 0.0
    sig = b.to_signal(o, 1.0, MacroView(), TUE_10)
    assert sig.risk_scale == FAMILIES["petit"]["risk_frac"]
    sig = b.to_signal(o, 0.5, MacroView(), TUE_10)   # discipline : taille réduite après une perte
    assert sig.risk_scale == 0.3
    sig = b.to_signal(o, 0.01, MacroView(), TUE_10)  # jamais sous le plancher
    assert sig.risk_scale == 0.15
    assert (sig.analysis or {}).get("family") == "petit"


def test_env_symbol_list_follows_exactly_the_agent_instruments():
    """Un ancien FXA_SYMBOLS ne réduit ni n'élargit la liste : les 11 instruments de l'agent sont toujours suivis,
    un instrument hors liste (GBPJPY) est ignoré."""
    from forex_agent.config import INSTRUMENTS, Settings
    from forex_agent.main import effective_symbols
    old = ["EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY", "GBPJPY", "XAUUSD", "NAS100"]
    st = Settings(_env_file=None, symbols=old, priority_symbols=["XAUUSD", "NAS100"])
    kept, ignored = effective_symbols(st)
    assert kept == ["XAUUSD", "NAS100", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD", "USDCHF", "EURJPY",
                    "XAGUSD", "QQQM"]
    assert set(kept) == set(INSTRUMENTS) and len(kept) == 11
    assert ignored == ["GBPJPY"]
    five = ["XAUUSD", "NAS100", "EURUSD", "EURJPY", "USDCHF"]   # .env de la version à 5 instruments
    kept, ignored = effective_symbols(Settings(_env_file=None, symbols=five, priority_symbols=["XAUUSD", "NAS100"]))
    assert set(kept) == set(INSTRUMENTS) and not ignored, "tous les instruments sont suivis, même avec un ancien .env"


def test_gold_waits_only_for_a_real_spread_spike_at_a_wider_broker():
    """Firme (16/12) : or à 0,35-0,45 $ d'habitude. Avec le spread habituel du broker (3,8 pips), un spread normal
    passe ; un vrai pic attend toujours."""
    from dataclasses import replace
    b = brain()
    o = opp(symbol="XAUUSD", entry=3630.0, sl=3597.0, tp=3729.0, family="grand", tf="H1", strategy="trend_trail",
            now=TUE_15)
    spec = replace(get_spec("XAUUSD"), typical_spread_pips=3.8)
    b.evaluate(o, 3630.0, 3630.45, spec, 100.0, 75.0, MacroView(), TUE_15)
    assert o.status == "prête", o.status_reason
    o = opp(symbol="XAUUSD", entry=3630.0, sl=3597.0, tp=3729.0, family="grand", tf="H1", strategy="trend_trail",
            now=TUE_15)
    b.evaluate(o, 3630.0, 3630.70, spec, 100.0, 75.0, MacroView(), TUE_15)
    assert o.status == "bloquée" and "spread" in o.status_reason
    # avec le spread du démo (2,5 pips), le même spread normal bloquait l'or
    o = opp(symbol="XAUUSD", entry=3630.0, sl=3597.0, tp=3729.0, family="grand", tf="H1", strategy="trend_trail",
            now=TUE_15)
    b.evaluate(o, 3630.0, 3630.45, get_spec("XAUUSD"), 100.0, 75.0, MacroView(), TUE_15)
    assert o.status == "bloquée"
