"""Recherche sur historique long (MT5 : ~14 ans de H1) — robustesse par année/paire + walk-forward de l'agent.

* Données : H1/H4/D1 du broker jusqu'au 2026-02-28 inclus ; la période mars -> novembre 2026 reste intacte
  pour le jugement final (forward test).
* Chemin du prix rejoué sur les bougies H1 (SL prioritaire si SL et TP dans la même bougie : prudent).
* Walk-forward : la matrice stratégie x paire x régime est apprise sur les 3 années précédentes uniquement,
  puis l'agent complet (cerveau + Risk Engine + coûts) est testé sur l'année suivante ; on glisse d'un an.
* Produit la version « v5-long » (matrice apprise sur tout l'historique) ; activation uniquement par forward test.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import pandas as pd

from ..analysis.features import HTF_FOR, build_features
from ..brain.decision import BrainConfig, DecisionEngine
from ..performance.metrics import compute
from ..risk.engine import RiskConfig, RiskEngine
from ..strategies.base import FeatureView
from ..strategies.library import default_strategies
from . import registry
from .backtest import ExecParams, PricePath, RateBook, candidate_stream, evaluate_raw, perf_matrix, run_portfolio

ROOT = Path(__file__).resolve().parents[2]
HOLDOUT_START = pd.Timestamp("2026-03-01", tz="UTC")  # jamais utilisé ici : réservé au forward test
Loader = Callable[[str, str, datetime, datetime], pd.DataFrame]


def robustness(raw: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for st, g in raw.groupby("strategy"):
        yr = g.groupby(pd.to_datetime(g["signal_time"]).dt.year)["r"].mean()
        sy = g.groupby("symbol")["r"].mean()
        gl = -g.r[g.r <= 0].sum()
        rows.append({"strategy": st, "n": len(g), "exp_r": round(g.r.mean(), 3),
                     "pf": round(g.r[g.r > 0].sum() / gl, 2) if gl > 0 else None,
                     "years_pos": f"{(yr > 0).sum()}/{len(yr)}", "symbols_pos": f"{(sy > 0).sum()}/{len(sy)}",
                     "robust": bool(len(g) >= 200 and g.r.mean() > 0 and (yr > 0).mean() >= 0.6 and (sy > 0).sum() >= 5)})
    return pd.DataFrame(rows).sort_values("exp_r", ascending=False)


def run_long(loader: Loader, symbols: list[str], start: datetime, end: datetime, entry_tf: str = "H1",
             train_years: int = 3, test_years: int = 1, capital: float = 10_000.0, version: str = "v5-long",
             log: Callable[[str], None] = print) -> dict:
    end = min(pd.Timestamp(end), HOLDOUT_START)
    data, closes, spans = {}, {}, {}
    for s in symbols:
        try:
            entry = loader(s, entry_tf, start, end.to_pydatetime())
            htfs = [(tf, loader(s, tf, start, end.to_pydatetime())) for tf in HTF_FOR[entry_tf]]
        except Exception as e:  # noqa: BLE001
            log(f"  {s}: EXCLU — {e}")
            continue
        entry = entry[entry.index < end]
        if len(entry) < 5000:
            log(f"  {s}: EXCLU — historique trop court ({len(entry)} bougies {entry_tf})")
            continue
        spans[s] = [str(entry.index[0]), str(entry.index[-1])]
        log(f"  {s}: {len(entry):,} bougies {entry_tf} ({entry.index[0]:%Y-%m-%d} → {entry.index[-1]:%Y-%m-%d})")
        data[s] = (FeatureView(build_features(entry, htfs, entry_tf)), PricePath(entry))
        closes[s] = entry["close"]
    if not data:
        raise RuntimeError("Aucune donnée exploitable")
    ex = ExecParams()
    strategies = default_strategies()
    log("Évaluation de toutes les stratégies sur l'historique long...")
    cands = {s: candidate_stream(F, strategies) for s, (F, _) in data.items()}
    raw = pd.concat([evaluate_raw(s, F, P, strategies, ex, entry_tf=entry_tf, cands=cands[s])
                     for s, (F, P) in data.items()], ignore_index=True)
    rob = robustness(raw)
    ratebook = RateBook({k: closes[k] for k in ("USDJPY", "USDCAD", "USDCHF", "EURUSD", "GBPUSD") if k in closes})
    brain_cfg, risk_cfg = BrainConfig(), RiskConfig()

    log(f"Walk-forward de l'agent complet (apprentissage {train_years} ans / test {test_years} an)...")
    first = max(pd.Timestamp(v[0]) for v in spans.values())
    w = (first + pd.DateOffset(years=train_years)).normalize()
    windows, parts = [], []
    while w < end:
        w_end = min(w + pd.DateOffset(years=test_years), end)
        train = raw[(pd.to_datetime(raw["signal_time"]) >= w - pd.DateOffset(years=train_years))
                    & (pd.to_datetime(raw["signal_time"]) < w) & (pd.to_datetime(raw["close_time"]) < w)]
        eng = DecisionEngine(strategies, perf_matrix(train), None, brain_cfg)
        tt = run_portfolio(data, eng, RiskEngine(risk_cfg), ex, capital, start_time=w, end_time=w_end,
                           ratebook=ratebook, entry_tf=entry_tf, cands_cache=cands)
        m = compute(tt, capital)
        windows.append({"test": f"{w:%Y-%m-%d} → {w_end:%Y-%m-%d}", "trades": m["n_trades"], "net": m["net_profit"],
                        "return_pct": m.get("return_pct"), "pf": m["profit_factor"], "win_rate": m["win_rate"],
                        "max_dd_pct": m["max_drawdown_pct"]})
        log(f"  {windows[-1]['test']} : {m['n_trades']} trades, {m.get('return_pct')} %, PF {m['profit_factor']}")
        if len(tt):
            parts.append(tt)
        w = w_end
    wf = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
    wfm = compute(wf, capital)
    passed, reasons = registry.gate({"oos_metrics": wfm}, None)

    # Version candidate apprise sur tout l'historique (activation uniquement par forward test)
    mdir = ROOT / "models" / version
    mdir.mkdir(parents=True, exist_ok=True)
    (mdir / "strategies.json").write_text(encoding="utf-8", data=json.dumps({s.name: {"params": s.params, "enabled": s.enabled} for s in strategies}, indent=2))
    (mdir / "perf_matrix.json").write_text(encoding="utf-8", data=json.dumps(perf_matrix(raw), indent=1))
    out = ROOT / "reports" / "research_long" / f"{version}_{datetime.now(timezone.utc):%Y%m%d-%H%M}"
    out.mkdir(parents=True, exist_ok=True)
    raw.drop(columns=["bar"]).to_csv(out / "raw_trades.csv.gz", index=False)
    if len(wf):
        wf.to_csv(out / "walkforward_trades.csv", index=False)
    cand = {"version": version, "created_at": datetime.now(timezone.utc).isoformat(), "entry_tf": entry_tf,
            "symbols": list(data), "capital": capital, "data_spans": spans, "data_end": str(end - pd.Timedelta(seconds=1)),
            "status": "rejected", "gate": [f"walk-forward long : {'; '.join(reasons)}", "activation : forward test requis"],
            "oos_metrics": {k: v for k, v in wfm.items() if k != "equity_curve"}, "oos_equity_curve": wfm.get("equity_curve", []),
            "walkforward": {"windows": windows, "metrics": {k: v for k, v in wfm.items() if k != "equity_curve"}},
            "robustness": rob.to_dict("records"), "brain_config": asdict(brain_cfg), "risk_config": risk_cfg.to_dict(),
            "artifacts": str(mdir.relative_to(ROOT)), "meta_model_active": False,
            "note": "Historique long MT5 ; chemin du prix en H1 ; période mars-novembre 2026 non utilisée."}
    registry.add_local_version(cand)
    lines = [f"# Recherche historique long — {version}", "",
             f"Walk-forward global : {wfm['n_trades']} trades, net {wfm['net_profit']}, PF {wfm['profit_factor']}, "
             f"win rate {wfm['win_rate']}, DD max {wfm['max_drawdown_pct']} % → {'critères OK' if passed else 'critères NON atteints'}",
             "", "| Fenêtre de test | Trades | Rendement % | PF | Win rate | DD max % |", "|---|---|---|---|---|---|"]
    lines += [f"| {x['test']} | {x['trades']} | {x['return_pct']} | {x['pf']} | {x['win_rate']} | {x['max_dd_pct']} |" for x in windows]
    lines += ["", "## Robustesse des stratégies (≥200 trades, espérance>0, ≥60 % des années, ≥5 paires)", "",
              "```", rob.to_string(index=False), "```"]
    (out / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    return {"windows": windows, "metrics": wfm, "passed_wf": passed, "reasons": reasons, "robustness": rob,
            "report": str(out.relative_to(ROOT)), "version": version}
