"""Autopsie des trades réels de l'agent : où et pourquoi il a perdu, et qu'aurait donné l'inverse.

    .venv\\Scripts\\python scripts\\post_mortem.py              # depuis le début
    .venv\\Scripts\\python scripts\\post_mortem.py --days 3

Lit les trades enregistrés (source « agent ») ; si MT5 est accessible, rejoue chaque trade et son inverse
(même entrée, sens opposé, stop et objectif en miroir, même stop suiveur) sur les bougies M1 réelles.
Rapport aussi écrit dans reports/post_mortem_<date>.txt. N'affiche aucun secret.
"""
import argparse
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import pandas as pd  # noqa: E402

from forex_agent.config import Settings  # noqa: E402
from forex_agent.storage.db import Store  # noqa: E402

OUT: list[str] = []


def p(s: str = "") -> None:
    print(s, flush=True)
    OUT.append(s)


def summary(df: pd.DataFrame) -> str:
    if not len(df):
        return "aucun trade"
    r = df["pnl_r"].fillna(0)
    w, l_ = df[df["pnl"] > 0], df[df["pnl"] <= 0]
    gl = -l_["pnl"].sum()
    pf = f"{w['pnl'].sum() / gl:.2f}" if gl > 0 else "-"
    return (f"{len(df):>3} trades · net {df['pnl'].sum():+8.2f} · gagnants {100 * len(w) / len(df):3.0f} % · "
            f"{r.mean():+.2f} R/trade · PF {pf}")


def table(df: pd.DataFrame, by, title: str, top: int = 12) -> None:
    p(f"\n— {title}")
    g = df.groupby(by)
    rows = sorted(((k, grp) for k, grp in g), key=lambda kv: kv[1]["pnl"].sum())
    for k, grp in rows[:top]:
        p(f"   {str(k):<28} {summary(grp)}")


def session(h: int) -> str:
    return ("21-01h nuit/rollover" if h >= 21 or h < 1 else "01-07h Asie" if h < 7 else "07-12h Londres"
            if h < 12 else "12-16h Londres+NY" if h < 16 else "16-21h New York")


def replay(trades: pd.DataFrame, st: Settings) -> pd.DataFrame | None:
    """Rejoue chaque trade et son inverse sur les M1 du broker (mêmes règles de sortie qu'en direct)."""
    try:
        from forex_agent.execution.mt5_broker import MT5Broker
        from forex_agent.learning.backtest import FALLBACK_RATES, ExecParams, PricePath
        from forex_agent.symbols import get_spec, value_per_price_unit
        b = MT5Broker(st.mt5_login, st.mt5_password.get_secret_value() if st.mt5_password else None, st.mt5_server,
                      st.mt5_path, symbol_suffix=st.mt5_symbol_suffix, symbol_map=st.mt5_symbol_map,
                      server_utc_offset=st.mt5_server_utc_offset, symbols=sorted(set(trades["symbol"])))
        if not b.connect():
            p(f"(rejeu impossible : MT5 non connecté — {b.last_error})")
            return None
    except Exception as e:  # noqa: BLE001
        p(f"(rejeu impossible : {e})")
        return None
    ex, rows, now = ExecParams(), [], datetime.now(timezone.utc)
    for sym, grp in trades.groupby("symbol"):
        start = pd.to_datetime(grp["open_time"], utc=True).min() - timedelta(minutes=5)
        try:
            m1 = b.history_bars(sym, "M1", start.to_pydatetime(), now, chunk_days=10)
        except Exception as e:  # noqa: BLE001
            p(f"   {sym} : historique M1 indisponible ({e})")
            continue
        path, spec = PricePath(m1), get_spec(sym)
        spread = spec.typical_spread_pips * spec.pip_size
        for _, t in grp.iterrows():
            e, sl0, tp0 = float(t["entry_price"]), float(t["sl_initial"] or 0), float(t["tp_initial"] or 0)
            if not sl0 or not tp0:
                continue
            k = path.start_index(pd.Timestamp(t["open_time"]))
            trail = float(t.get("trail") or 0)
            out = {}
            for kind, d, sl, tp in (("rejoué", t["direction"], sl0, tp0),
                                    ("inverse", "SELL" if t["direction"] == "BUY" else "BUY", 2 * e - sl0, 2 * e - tp0)):
                res = path.simulate(k, d, sl, tp, spread, ex, trail)
                if res is None:
                    break
                vpu = value_per_price_unit(spec, res["fill"], "USD", {**FALLBACK_RATES, spec.name: res["fill"]})
                out[kind] = res["r"] - spec.commission_per_lot / (res["risk"] * vpu)
            if len(out) == 2:
                rows.append({"ticket": t["ticket"], "symbol": sym, "arm": t["arm"], "réel": t["pnl_r"], **out})
    return pd.DataFrame(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=3650)
    ap.add_argument("--no-replay", action="store_true")
    a = ap.parse_args()
    st = Settings()
    store = Store(st.db_url)
    since = datetime.now(timezone.utc) - timedelta(days=a.days)
    tr = pd.DataFrame([t for t in store.trades(limit=5000, source="agent") if t.get("open_time")])
    p(f"=== Autopsie des trades de l'agent — {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC ===")
    if not len(tr):
        p("Aucun trade de l'agent enregistré.")
        return 0
    tr["open_time"] = pd.to_datetime(tr["open_time"], utc=True)
    tr = tr[tr["open_time"] >= since]
    closed = tr[(tr["status"] == "closed") & tr["pnl"].notna()].copy()
    opened = tr[tr["status"] == "open"]
    mc = closed["market_conditions"].map(lambda m: (m or {}).get("hunter") or {} if isinstance(m, dict) else {})
    closed["decision"] = mc.map(lambda h: h.get("decision") or "?")
    closed["confidence"] = mc.map(lambda h: h.get("confidence"))
    closed["cost_r"] = mc.map(lambda h: h.get("cost_r_now"))
    closed["arm"] = closed["strategy"] + "@" + closed["timeframe"].astype(str)
    closed["hour"] = closed["open_time"].dt.hour
    closed["session"] = closed["hour"].map(session)
    closed["dur_h"] = (pd.to_datetime(closed["close_time"], utc=True) - closed["open_time"]).dt.total_seconds() / 3600
    p(f"Période : {tr['open_time'].min():%d/%m %H:%M} → maintenant · {len(closed)} trades clôturés, {len(opened)} ouverts")
    p(f"\nBILAN : {summary(closed)}")
    if len(closed):
        p(f"   frais : commissions {closed['commission'].fillna(0).sum():+.2f} · swaps {closed['swap'].fillna(0).sum():+.2f}"
          f" · coût moyen à l'entrée {closed['cost_r'].dropna().mean() if closed['cost_r'].notna().any() else float('nan'):.0%} du risque")
        table(closed, "timeframe", "Par unité de temps")
        table(closed, "symbol", "Par instrument")
        table(closed, "arm", "Par stratégie@unité de temps (les plus perdantes d'abord)")
        table(closed, "decision", "Par décision du cerveau (exploiter = confiance ≥ 50 %, tester = exploration)")
        table(closed, "session", "Par moment d'ouverture (UTC)")
        table(closed, "close_reason", "Par motif de sortie")
        big = closed[closed["pnl_r"] < -1.2]
        p(f"\n— Pertes plus grandes que le risque prévu (< −1,2 R) : {len(big)}")
        for _, t in big.sort_values("pnl_r").head(8).iterrows():
            p(f"   #{t['ticket']} {t['symbol']} {t['direction']} {t['arm']} : {t['pnl_r']:+.2f} R ({t['pnl']:+.2f}), "
              f"lot {t['volume']}, risque prévu {t['risk_pct'] or 0:.2f} %")
        over = closed[closed["risk_pct"].fillna(0) > 0.6]
        p(f"— Trades risquant plus de 0,6 % du capital : {len(over)}")
        opp = 0
        for sym, g in tr.groupby("symbol"):
            g = g.sort_values("open_time")
            rows = list(g.itertuples())
            for i, x in enumerate(rows):
                xe = pd.Timestamp(x.close_time) if x.close_time else pd.Timestamp.now(tz="UTC")
                opp += sum(1 for y in rows[i + 1:] if y.direction != x.direction and pd.Timestamp(y.open_time) < xe)
        p(f"— Positions de sens opposé ouvertes en même temps sur un même instrument : {opp}")
        p(f"— Durée médiane : gagnants {closed[closed['pnl'] > 0]['dur_h'].median():.1f} h · "
          f"perdants {closed[closed['pnl'] <= 0]['dur_h'].median():.1f} h")
        worst = closed.groupby("arm")["pnl"].sum().sort_values().head(3)
        p("\nLEÇONS (chiffrées) :")
        tot_loss = -closed.loc[closed["pnl"] < 0, "pnl"].sum()
        for tf, g in closed.groupby("timeframe"):
            if g["pnl"].sum() < 0:
                p(f"   • {tf} : {g['pnl'].sum():+.2f} sur {len(g)} trades ({100 * -g['pnl'].sum() / tot_loss if tot_loss else 0:.0f} % des pertes)")
        for arm, v in worst.items():
            p(f"   • stratégie la plus coûteuse : {arm} ({v:+.2f})")
        dec = closed.groupby("decision")["pnl"].sum()
        if "tester" in dec:
            p(f"   • trades de test (exploration) : {dec['tester']:+.2f} · exploitation : {dec.get('exploiter', 0):+.2f}")
    if len(closed) and not a.no_replay:
        p("\n— Et si on avait fait l'inverse ? (rejeu sur les M1 du broker, frais inclus)")
        rp = replay(closed, st)
        if rp is not None and len(rp):
            p(f"   {len(rp)} trades rejoués : réel {rp['réel'].sum():+.1f} R · rejoué {rp['rejoué'].sum():+.1f} R · "
              f"INVERSE {rp['inverse'].sum():+.1f} R")
            for arm, g in sorted(rp.groupby("arm"), key=lambda kv: kv[1]["inverse"].sum() - kv[1]["rejoué"].sum(), reverse=True)[:8]:
                p(f"   {arm:<26} {len(g):>3} trades · normal {g['rejoué'].sum():+6.1f} R · inverse {g['inverse'].sum():+6.1f} R")
            better = rp["inverse"].sum() > rp["rejoué"].sum()
            p("   → l'inverse aurait fait mieux sur ces trades" if better else "   → l'inverse n'aurait pas fait mieux")
            p("   (peu de trades = beaucoup de hasard : une conclusion demande plusieurs dizaines de trades par stratégie)")
    out = ROOT / "reports" / f"post_mortem_{datetime.now(timezone.utc):%Y%m%d-%H%M}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(OUT), encoding="utf-8")
    print(f"\nRapport enregistré : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
