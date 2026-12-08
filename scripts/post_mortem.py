"""Autopsie des trades réels de l'agent : où et pourquoi il a perdu, et qu'aurait donné l'inverse.

    .venv\\Scripts\\python scripts\\post_mortem.py              # depuis le début
    .venv\\Scripts\\python scripts\\post_mortem.py --days 3
    .venv\\Scripts\\python scripts\\post_mortem.py --all     # détail aussi pour l'ancienne version

Les trades de l'agent épuré (ceux qui portent une famille : petit / moyen / grand) sont séparés de ceux de
l'ancienne version : on ne juge pas le nouvel agent sur les pertes de l'ancien.

Lit les trades enregistrés (source « agent ») et chiffre où et pourquoi l'agent a perdu.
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=3650)
    ap.add_argument("--all", action="store_true", help="détailler aussi les trades de l'ancienne version")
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
    tr["family"] = tr["analysis"].map(lambda x: x.get("family") if isinstance(x, dict) else None)
    tr["version"] = tr["family"].map(lambda f: "agent épuré" if isinstance(f, str) and f else "ancienne version")
    tr["mode"] = tr["analysis"].map(lambda x: (x.get("mode") or "normal") if isinstance(x, dict) else "normal")
    closed_all = tr[(tr["status"] == "closed") & tr["pnl"].notna()].copy()
    opened = tr[tr["status"] == "open"]
    p(f"Période : {tr['open_time'].min():%d/%m %H:%M} → maintenant · {len(closed_all)} trades clôturés, {len(opened)} ouverts")
    p("\nBILAN PAR VERSION :")
    for v, g in closed_all.groupby("version"):
        p(f"   {v:<17} {summary(g)}   (du {g['open_time'].min():%d/%m} au {g['open_time'].max():%d/%m})")
    closed = closed_all if a.all else closed_all[closed_all["version"] == "agent épuré"].copy()
    if not a.all:
        tr = tr[tr["version"] == "agent épuré"]
        p("\nDÉTAIL : agent épuré uniquement (--all pour inclure l'ancienne version)")
    mc = closed["market_conditions"].map(lambda m: m if isinstance(m, dict) else {})
    closed["cost_r"] = mc.map(lambda m: (m.get("hunter") or {}).get("cost_r_now") if isinstance(m.get("hunter"), dict)
                              else m.get("cost_r"))
    closed["arm"] = closed["strategy"] + "@" + closed["timeframe"].astype(str)
    closed["hour"] = closed["open_time"].dt.hour
    closed["session"] = closed["hour"].map(session)
    closed["dur_h"] = (pd.to_datetime(closed["close_time"], utc=True) - closed["open_time"]).dt.total_seconds() / 3600
    closed["sortie"] = [("gardien : " + str(an.get("close_note") or "")[:40]) if isinstance(an, dict)
                        and an.get("closed_by") == "gardien" else str(r or "?")
                        for an, r in zip(closed["analysis"], closed["close_reason"])]
    p(f"\nBILAN : {summary(closed)}")
    if len(closed):
        cost = closed["cost_r"].dropna()
        p(f"   frais : commissions {closed['commission'].fillna(0).sum():+.2f} · swaps {closed['swap'].fillna(0).sum():+.2f}"
          + (f" · coût moyen à l'entrée {cost.mean():.0%} du risque" if len(cost) else ""))
        if not a.all:
            table(closed, "mode", "Par mode (actif : 3 positions par instrument, 0,3 % · normal : 1 par instrument)")
            table(closed, "family", "Par famille (petit 1 R · moyen 2 R · grand 3 R + suiveur)")
        table(closed, "timeframe", "Par unité de temps")
        table(closed, "symbol", "Par instrument")
        table(closed, "arm", "Par stratégie@unité de temps (les plus perdantes d'abord)")
        table(closed, "session", "Par moment d'ouverture (UTC)")
        table(closed, "sortie", "Par motif de sortie")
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
    out = ROOT / "reports" / f"post_mortem_{datetime.now(timezone.utc):%Y%m%d-%H%M}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(OUT), encoding="utf-8")
    print(f"\nRapport enregistré : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
