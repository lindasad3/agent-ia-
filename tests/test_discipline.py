"""Discipline : l'agent apprend de son dernier trade (pause, taille réduite, stratégie stoppée, journée protégée)."""
from datetime import datetime, timedelta, timezone

from forex_agent.brain.discipline import Discipline

NOW = datetime(2025, 3, 4, 14, 0, tzinfo=timezone.utc)


def t(symbol="EURUSD", pnl=-20.0, minutes_ago=10, strategy="momentum", close_reason="sl", closed_by=None):
    return {"symbol": symbol, "strategy": strategy, "pnl": pnl,
            "close_time": (NOW - timedelta(minutes=minutes_ago)).isoformat(),
            "close_reason": close_reason, "analysis": {"closed_by": closed_by} if closed_by else {}}


def test_loss_pauses_then_smaller_size():
    d = Discipline()
    d.rebuild([t(pnl=-20, minutes_ago=10)], 0.0, NOW)
    ok, why = d.check("EURUSD", "momentum", NOW)
    assert not ok and "perdant" in why
    mult, note = d.size_mult("EURUSD")
    assert mult == 0.5 and "réduite" in note
    # 1 h plus tard : la pause est finie mais la taille reste réduite jusqu'à un gain
    later = NOW + timedelta(hours=1)
    d.rebuild([t(pnl=-20, minutes_ago=10)], 0.0, later)
    assert d.check("EURUSD", "momentum", later)[0]
    assert d.size_mult("EURUSD")[0] == 0.5
    # après un gain : tout redevient normal
    d.rebuild([t(pnl=-20, minutes_ago=120), t(pnl=+30, minutes_ago=5)], 0.0, NOW)
    assert d.check("EURUSD", "momentum", NOW)[0] and d.size_mult("EURUSD")[0] == 1.0


def test_strategy_stopped_after_two_losses_same_day():
    d = Discipline()
    d.rebuild([t(pnl=-20, minutes_ago=300), t(symbol="XAUUSD", pnl=-15, minutes_ago=60)], 0.0, NOW)
    ok, why = d.check("NAS100", "momentum", NOW)
    assert not ok and "stoppée" in why, "2 pertes de la même stratégie aujourd'hui : stop jusqu'à demain"
    assert d.check("NAS100", "trend_pullback", NOW)[0], "les autres stratégies continuent"


def test_manual_close_respected_two_hours():
    d = Discipline()
    d.rebuild([t(pnl=+5, minutes_ago=30, close_reason="client")], 0.0, NOW)
    ok, why = d.check("EURUSD", "momentum", NOW)
    assert not ok and "à la main" in why
    # une clôture du gardien n'est PAS une clôture manuelle
    d.rebuild([t(pnl=+5, minutes_ago=30, close_reason="client", closed_by="gardien")], 0.0, NOW)
    assert d.check("EURUSD", "momentum", NOW)[0]


def test_user_closes_do_not_stop_the_strategy():
    """Choix de l'utilisateur (17/12) : un /stop qui ferme des positions en perte ne compte pas comme des pertes de la
    recette (sinon elle est arrêtée pour la journée) ; la pause de 2 h sur l'instrument reste."""
    d = Discipline()
    mine = [t(symbol=s, pnl=-20, minutes_ago=60, close_reason="client") for s in ("GBPUSD", "USDJPY", "USDCAD")]
    d.rebuild(mine, 0.0, NOW)
    assert d.check("EURUSD", "momentum", NOW)[0], "la recette continue ailleurs"
    ok, why = d.check("GBPUSD", "momentum", NOW)
    assert not ok and "à la main" in why, "l'instrument fermé à la main reste en pause 2 h"
    # les pertes de la recette (stop touché, clôture du gardien) comptent toujours, sans être remises à zéro
    d.rebuild([t(pnl=-20, minutes_ago=300), *mine, t(symbol="XAUUSD", pnl=-15, minutes_ago=30, close_reason="client",
                                                       closed_by="gardien")], 0.0, NOW)
    assert not d.check("EURUSD", "momentum", NOW)[0]


def test_day_guard_reduces_size_both_ways():
    d = Discipline()
    d.rebuild([], 2.0, NOW)
    assert d.day_mult == 0.5 and "protéger" in d.day_note
    d.rebuild([], -2.0, NOW)
    assert d.day_mult == 0.5
    d.rebuild([], 0.5, NOW)
    assert d.day_mult == 1.0
