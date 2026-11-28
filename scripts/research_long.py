"""Recherche sur ~14 ans d'historique MT5 (à lancer sur le VPS) : robustesse + walk-forward + version v5-long.

    python scripts/research_long.py                 # 2012 -> 2026-02-28 (mars-novembre 2026 réservé au forward test)
Puis : python scripts/forward_test.py --version v5-long
"""
import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Console / journaux Windows : forcer l'UTF-8 (émojis, accents) même si la sortie est redirigée
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import pandas as pd  # noqa: E402

from forex_agent.learning.long_research import run_long  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default="2011-06-01")
    ap.add_argument("--source", choices=["mt5", "hf"], default="mt5")
    ap.add_argument("--train-years", type=int, default=3)
    ap.add_argument("--test-years", type=int, default=1)
    ap.add_argument("--version", default="v5-long")
    a = ap.parse_args()
    start = pd.Timestamp(a.start, tz="UTC").to_pydatetime()
    end = datetime(2026, 3, 1, tzinfo=timezone.utc)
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
    r = run_long(loader, symbols, start, end, train_years=a.train_years, test_years=a.test_years, version=a.version)
    m = r["metrics"]
    print("\n=== Robustesse des stratégies ===")
    print(r["robustness"].to_string(index=False))
    print(f"\n=== Walk-forward de l'agent ({len(r['windows'])} fenêtres) ===")
    print(f"{m['n_trades']} trades · net {m['net_profit']} · PF {m['profit_factor']} · win rate {m['win_rate']} · "
          f"DD max {m['max_drawdown_pct']} % → {'critères atteints' if r['passed_wf'] else 'critères NON atteints : ' + '; '.join(r['reasons'])}")
    print(f"Rapport : {r['report']}\\REPORT.md")
    print(f"Étape suivante (juge final, mars → novembre 2026) : .venv\\Scripts\\python.exe scripts\\forward_test.py --version {r['version']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
