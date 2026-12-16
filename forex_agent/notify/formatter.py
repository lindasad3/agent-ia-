"""Messages Telegram (HTML) : signaux, exécutions, suivi, alertes.

Les distances sont affichées comme dans MT5 : en dollars pour l'or et les indices, en pips pour les devises.
"""
from __future__ import annotations

from html import escape
from typing import Any

from ..analysis.regime import REGIME_LABELS
from ..symbols import get_spec

FAMILY_LABELS = {"petit": "Petit gain", "moyen": "Gain moyen", "grand": "Gros gain"}


def _p(symbol: str, x: float | None) -> str:
    if x is None:
        return "-"
    return f"{x:.{get_spec(symbol).digits}f}"


def dist(symbol: str, price_distance: float) -> str:
    """Distance lisible : « 6.50 $ » pour l'or, « 85 points » pour un indice, « 18.5 pips » pour une devise."""
    spec = get_spec(symbol)
    if spec.asset in ("metal", "stock"):
        return f"{price_distance:.2f} $"
    if spec.asset == "index":
        return f"{price_distance:.0f} points"
    return f"{spec.pips(price_distance):.1f} pips"


def tag(simulation: bool) -> str:
    return "🧪 <b>SIMULATION</b> · " if simulation else ""


def signal_msg(sig: Any, currency: str, mode: str, simulation: bool = False) -> str:
    fam = FAMILY_LABELS.get((getattr(sig, "analysis", None) or {}).get("family", ""), "")
    arrow = "🟢 BUY" if sig.direction == "BUY" else "🔴 SELL"
    lines = [
        f"{tag(simulation)}📡 <b>Ordre {escape(sig.symbol)} — {arrow}</b>" + (f" · {fam}" if fam else ""),
        f"Stratégie : <b>{escape(sig.strategy)}</b> · {sig.timeframe} · {REGIME_LABELS.get(sig.regime, sig.regime)}",
        f"Entrée : <code>{_p(sig.symbol, sig.entry)}</code>",
        f"Stop Loss : <code>{_p(sig.symbol, sig.sl)}</code> ({dist(sig.symbol, abs(sig.entry - sig.sl))})",
        f"Objectif : <code>{_p(sig.symbol, sig.tp)}</code> ({dist(sig.symbol, abs(sig.tp - sig.entry))})"
        + (" · stop suiveur actif" if getattr(sig, "trail", 0) else ""),
        f"Volume : <b>{sig.volume:.2f} lot</b> · Risque : <b>{sig.risk_pct:.2f} %</b> ({sig.risk_amount:.2f} {currency})",
        f"Risk/Reward : <b>1:{sig.rr:.2f}</b> · Score : <b>{sig.score:.0f}/100</b>",
        "",
        f"🧠 <i>{escape(sig.explanation[:900])}</i>",
    ]
    return "\n".join(lines)


def execution_msg(sym: str, direction: str, res: Any, simulation: bool = False) -> str:
    return "\n".join([
        f"{tag(simulation)}✅ <b>Ordre exécuté — {escape(sym)} {direction}</b>",
        f"Ticket MT5 : <code>{res.ticket}</code>",
        f"Prix réel : <code>{_p(sym, res.price)}</code> (demandé {_p(sym, res.requested_price)})",
        f"Volume exécuté : {res.volume:.2f} lot",
        f"SL confirmé : <code>{_p(sym, res.sl)}</code> · TP confirmé : <code>{_p(sym, res.tp)}</code>",
        f"Vérifié dans le terminal : {'oui' if res.verified else 'NON'}",
    ])


def rejected_msg(sym: str, direction: str, reasons: list[str], simulation: bool = False) -> str:
    return f"{tag(simulation)}⛔ <b>Ordre refusé par le Risk Engine — {escape(sym)} {direction}</b>\n" + \
        "\n".join(f"• {escape(r)}" for r in reasons[:8])


def error_msg(sym: str, text: str) -> str:
    return f"❌ <b>Erreur d'exécution — {escape(sym)}</b>\n{escape(text)}"


def modify_msg(sym: str, ticket: int, what: str, sl: float, tp: float, simulation: bool = False) -> str:
    return (f"{tag(simulation)}🔧 <b>{escape(what)} — {escape(sym)}</b> (ticket {ticket})\n"
            f"SL : <code>{_p(sym, sl)}</code> · TP : <code>{_p(sym, tp)}</code>")


def close_msg(t: dict, currency: str, simulation: bool = False) -> str:
    pnl = t.get("pnl") or 0.0
    icon = "💰" if pnl > 0 else "🔻"
    return "\n".join([
        f"{tag(simulation)}{icon} <b>Position clôturée — {escape(t['symbol'])} {t['direction']}</b> (ticket {t['ticket']})",
        f"Entrée {_p(t['symbol'], t.get('entry_price'))} → Sortie {_p(t['symbol'], t.get('exit_price'))}",
        f"Motif : {escape(str(t.get('close_reason')))} · Durée : {t.get('duration', '-')}",
        f"Résultat net : <b>{pnl:+.2f} {currency}</b> ({(t.get('pnl_r') or 0):+.2f} R)",
    ])


def alert_msg(title: str, text: str) -> str:
    return f"🚨 <b>{escape(title)}</b>\n{escape(text)}"


def status_msg(s: dict) -> str:
    a = s.get("account") or {}
    macro = (s.get("macro") or {}).get("text", "")
    return "\n".join([
        f"{tag(s.get('simulation', False))}🤖 <b>État de l'agent</b>",
        f"Fonctionnement : {'🟢 actif' if s['running'] else '🔴 arrêté'} · Entrées : {'⏸ en pause' if s['paused'] else '▶️ actives'}"
        + (f" · ⛔ {s['halt_reason']}" if s.get("halted") else "")
        + (" · ⏳ compte pas encore ouvert au trading par le broker" if s.get("account_trading_off") else ""),
        f"Exécution auto : <b>{'ON' if s['auto_trading'] else 'OFF'}</b> · Broker : {s['broker']['name']} "
        f"{'🟢' if s['broker']['connected'] else '🔴'} · Quantower : {'🟢' if s['quantower']['connected'] else '⚪'}",
        f"Solde : {a.get('balance', 0):,.2f} · Equity : {a.get('equity', 0):,.2f} {a.get('currency', '')}",
        f"Résultat du jour : {s.get('pnl_today', 0):+.2f} · de la semaine : {s.get('pnl_week', 0):+.2f} "
        f"· Positions : {s.get('open_positions', 0)}",
        f"Fondamental : {macro}" if macro else "",
        active_line(s.get("active_mode") or {}),
        firm_line(s.get("firm"), a),
        f"Dernier cycle : {s.get('last_cycle') or '-'} · Version : {s.get('version') or '-'}",
    ])


def firm_line(f: dict | None, a: dict) -> str:
    """Compte d'une société de financement : marge restante avant chaque ligne du coupe-circuit."""
    if not f or not a:
        return ""
    low = min(a.get("balance") or 0, a.get("equity") or 0)
    names = {"day": "du jour", "total": "totale"}
    parts = [f"marge {names[k]} {low - v:,.0f} (ligne {v:,.0f})" for k, v in (f.get("lines") or {}).items() if k in names]
    return "🏦 Coupe-circuit de la firme : " + " · ".join(parts) if parts else ""


def active_line(m: dict) -> str:
    """Où en est l'essai du mode actif (trades, moyenne, jours) et la journée en R."""
    if not m.get("enabled"):
        return ""
    st, pr, day, ru = m.get("status"), m.get("progress") or {}, m.get("day") or {}, m.get("rules") or {}
    if st == "arrêté":
        return f"Mode actif : arrêté ({m.get('verdict', '')})"
    mean = pr.get("mean_r")
    count = f"{pr.get('n', 0)}/{ru['trial_trades']}" if ru.get("trial_trades") else f"{pr.get('n', 0)}"
    head = ("Mode actif (essai) : " + f"{count} trades · jour "
            f"{pr.get('days', 0):.0f}/{ru.get('trial_days', 7):.0f}" if st == "essai" else "Mode actif (gardé)")
    return (head + (f" · moyenne {mean:+.2f} R" if mean is not None else "")
            + (f" · aujourd'hui {day.get('r', 0):+.1f} R (arrêt à +{ru.get('day_win_r', 3):g} / "
               f"-{ru.get('day_loss_r', 2):g} R)" if day else ""))


def positions_msg(pos: list, currency: str) -> str:
    if not pos:
        return "Aucune position ouverte."
    lines = ["📊 <b>Positions ouvertes</b>"]
    for p in pos:
        lines.append(f"• {p.symbol} {p.direction} {p.volume:.2f} @ {_p(p.symbol, p.entry_price)} · SL {_p(p.symbol, p.sl)} "
                     f"· TP {_p(p.symbol, p.tp)} · {p.profit:+.2f} {currency} (#{p.ticket})")
    return "\n".join(lines)


def performance_msg(m: dict, currency: str) -> str:
    if not m.get("n_trades"):
        return "Aucune transaction clôturée enregistrée."
    pf = m.get("profit_factor")
    lines = [
        "📈 <b>Performances (trades enregistrés)</b>",
        f"Transactions : {m['n_trades']} · Win rate : {(m.get('win_rate') or 0):.0%}",
        f"Profit net : {m['net_profit']:+.2f} {currency} · Profit factor : {pf if pf is not None else '-'}",
        f"Expectancy : {(m.get('expectancy') or 0):+.2f} · Drawdown max : {m.get('max_drawdown', 0):.2f}",
    ]
    fams = m.get("by_family") or {}
    if fams:
        lines.append("Par famille :")
        for k, v in fams.items():
            lines.append(f"• {FAMILY_LABELS.get(k, k)} : {v.get('n_trades', 0)} trades, net {(v.get('net_profit') or 0):+.2f}")
    return "\n".join(lines)


def external_msg(p, simulation: bool = False) -> str:
    from ..agent.runtime import origin_of
    return "\n".join([
        f"{tag(simulation)}👤 <b>Ordre externe détecté — {escape(p.symbol)} {p.direction}</b> (ticket {p.ticket})",
        f"Volume {p.volume:.2f} lot @ <code>{_p(p.symbol, p.entry_price)}</code> · SL <code>{_p(p.symbol, p.sl) if p.sl else '-'}</code>"
        f" · TP <code>{_p(p.symbol, p.tp) if p.tp else '-'}</code>",
        f"Origine : {escape(origin_of(getattr(p, 'comment', ''), getattr(p, 'magic', 0)))}",
        "Passé hors agent : suivi et pris en compte dans le risque, jamais modifié par l'agent.",
    ])
