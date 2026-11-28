"""Apprentissage de l'Opportunity Hunter : 9 paires x M5/M15/H1, classement global + timing, IS/OOS + walk-forward."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

from forex_agent.learning.hunter_backtest import train_hunter  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--symbols", nargs="*", default=None)
    ap.add_argument("--tfs", nargs="*", default=["M5", "M15", "H1"])
    ap.add_argument("--version", default="v7-hunter")
    ap.add_argument("--note", default="")
    ap.add_argument("--oos-consulted", action="store_true",
                    help="la période OOS a influencé la conception : la version reste candidate jusqu'au forward test")
    a = ap.parse_args()
    c = train_hunter(a.symbols, tuple(a.tfs), version=a.version, log=lambda m: print(m, flush=True), note=a.note, oos_consulted=a.oos_consulted)
    m, m2, w = c["oos_metrics"], c["oos_sans_timing"], c["walkforward"]["metrics"]
    print(f"OOS avec timing : {m['n_trades']} trades, {m.get('return_pct')} %, PF {m['profit_factor']}, DD {m['max_drawdown_pct']} %")
    print(f"OOS sans timing : {m2['n_trades']} trades, {m2.get('return_pct')} %, PF {m2['profit_factor']}")
    print(f"Walk-forward : {w['n_trades']} trades, net {w['net_profit']}, PF {w['profit_factor']} -> statut {c['status']}")
