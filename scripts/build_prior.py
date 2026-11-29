"""Socle historique (« prior ») du cerveau adaptatif : statistiques de chaque stratégie par unité de temps, paire
et régime, sur les données M1 locales (antérieures au 2026-03-01), coûts inclus, sorties identiques au direct.

    .venv/bin/python scripts/build_prior.py        # -> models/prior/perf_matrix.json (+ meta.json)

Ce n'est PAS un juge : le cerveau adaptatif plafonne son poids à l'équivalent de 30 trades et le met à jour avec
chaque trade réel clôturé (forex_agent/brain/bandit.py).
"""
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import pandas as pd  # noqa: E402

from forex_agent.analysis.features import features_from_m1  # noqa: E402
from forex_agent.data.hf_dataset import DEFAULT_PAIRS, load_m1  # noqa: E402
from forex_agent.learning.backtest import ExecParams, PricePath, candidate_stream, evaluate_raw  # noqa: E402
from forex_agent.learning.hunter_backtest import tf_matrix  # noqa: E402
from forex_agent.strategies.base import FeatureView  # noqa: E402
from forex_agent.strategies.library import adaptive_strategies  # noqa: E402

TFS = ("M5", "M15", "H1", "H4")


def main() -> int:
    t0 = time.time()
    strategies = adaptive_strategies()
    ex = ExecParams()
    raws, spans = [], {}
    for s in DEFAULT_PAIRS:
        m1 = load_m1(s)
        m1 = m1[m1.index < "2026-03-01"]
        path = PricePath(m1)
        spans[s] = [str(m1.index[0]), str(m1.index[-1])]
        for tf in TFS:
            F = FeatureView(features_from_m1(m1, tf))
            r = evaluate_raw(s, F, path, strategies, ex, 300, entry_tf=tf, cands=candidate_stream(F, strategies, 300))
            if len(r):
                r["tf"] = tf
                raws.append(r)
        print(f"  {s} ({time.time() - t0:.0f}s)", flush=True)
    raw = pd.concat(raws, ignore_index=True)
    out = ROOT / "models" / "prior"
    out.mkdir(parents=True, exist_ok=True)
    (out / "perf_matrix.json").write_text(json.dumps(tf_matrix(raw), indent=1), encoding="utf-8")
    summary = raw.groupby(["strategy", "tf"])["r"].agg(["size", "mean"]).round(3).reset_index()
    (out / "meta.json").write_text(json.dumps({
        "created_at": datetime.now(timezone.utc).isoformat(), "timeframes": list(TFS), "symbols": list(spans),
        "data_spans": spans, "exec": {"max_hold_min": ex.max_hold_min, "be_trigger_r": ex.be_trigger_r},
        "strategies": [st.name for st in strategies], "trades": int(len(raw)),
        "by_strategy_tf": summary.to_dict("records")}, indent=1, ensure_ascii=False), encoding="utf-8")
    print(summary.to_string(index=False))
    print(f"Socle écrit : models/prior/perf_matrix.json ({len(raw)} trades, {time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
