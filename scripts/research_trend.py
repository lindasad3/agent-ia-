"""Recherche tendance H4/D1 sur ~14 ans d'historique MT5 (à lancer sur le VPS), protocole pré-enregistré.

    python scripts/research_trend.py                    # 2011-06 -> 2026-02-28 ; mars-novembre 2026 non utilisé
Si les critères sont atteints : python scripts/forward_test.py --version v9-trend (une seule fois).
Protocole et critères : forex_agent/learning/trend_research.py
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import pandas as pd  # noqa: E402

from forex_agent.learning.trend_research import run_trend  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2011-06-01")
    ap.add_argument("--source", choices=["mt5", "hf"], default="mt5")
    ap.add_argument("--version", default="v9-trend")
    ap.add_argument("--train-years", type=int, default=5, help="(essai sur données courtes uniquement)")
    ap.add_argument("--no-register", action="store_true")
    a = ap.parse_args()
    start = pd.Timestamp(a.start, tz="UTC").to_pydatetime()
    end = datetime(2026, 3, 1, tzinfo=timezone.utc)
    swaps = None
    if a.source == "mt5":
        from forex_agent.config import Settings
        from forex_agent.execution.mt5_broker import MT5Broker
        st = Settings()
        b = MT5Broker(st.mt5_login, st.mt5_password.get_secret_value() if st.mt5_password else None, st.mt5_server,
                      st.mt5_path, symbol_suffix=st.mt5_symbol_suffix, symbol_map=st.mt5_symbol_map,
                      server_utc_offset=st.mt5_server_utc_offset, symbols=st.symbols)
        if not b.connect():
            print("Connexion MT5 impossible :", b.last_error)
            return 1
        symbols = [s for s in st.symbols if s not in b.missing_symbols]
        swaps = {}
        for s in symbols:
            try:
                swaps[s] = b.swap_spec(s)
            except Exception as e:  # noqa: BLE001
                print(f"  {s}: swaps indisponibles ({e})")
        print("Swaps du broker : " + "; ".join(f"{k} long {v.long} / short {v.short} (mode {v.mode})" for k, v in swaps.items()))
        print("Téléchargement de ~14 ans de H1/H4/D1 depuis MT5 (quelques minutes)...")

        def loader(s, tf, a_, b_):
            return b.history_bars(s, tf, a_, b_, chunk_days=365)
    else:
        from forex_agent.analysis.features import resample
        from forex_agent.data.hf_dataset import DEFAULT_PAIRS, load_m1
        symbols = DEFAULT_PAIRS
        cache = {}

        def loader(s, tf, a_, b_):
            m = cache.setdefault(s, load_m1(s))
            return resample(m[(m.index >= pd.Timestamp(a_)) & (m.index < pd.Timestamp(b_))], tf)
    r = run_trend(loader, symbols, start, end, swaps=swaps, version=a.version, register=not a.no_register,
                  train_years=a.train_years)
    m, m0 = r["metrics"] or {}, r["metrics_no_swap"] or {}
    print(f"\n=== Walk-forward ({len(r['windows'])} années, réglage choisi chaque année sur les {a.train_years} précédentes) ===")
    for lab, x in (("sans swaps", m0), ("avec swaps", m)):
        print(f"{lab:>11} : {x.get('n_trades')} trades · rendement {x.get('return_pct')} % · PF {x.get('profit_factor')} · "
              f"esp. {x.get('expectancy_r')} R · DD max {x.get('max_drawdown_pct')} % · années + {x.get('years_positive_share')} · "
              f"PF hors meilleur instrument {x.get('pf_ex_top')}")
    print(f"\n{'✅ CRITÈRES ATTEINTS' if r['passed'] else '❌ CRITÈRES NON ATTEINTS'} — "
          f"sans swaps : {'; '.join(r['why']['sans_swaps'])} | avec swaps : {'; '.join(r['why']['avec_swaps'])}")
    print(f"Version {r['version']} : {r['status']} (réglage {r['final']})")
    print(f"Rapport : {r['report']}\\REPORT.md")
    if r["passed"]:
        print(f"Étape suivante (une seule fois) : .venv\\Scripts\\python.exe scripts\\forward_test.py --version {r['version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
