"""Recherche « tendance H4/D1 » sur l'historique long du broker (MT5) — protocole PRÉ-ENREGISTRÉ.

Le protocole ci-dessous est fixé AVANT toute exécution. Le modifier après avoir lu les résultats reviendrait à
choisir sur l'échantillon de test : interdit (CLAUDE.md).

1. Famille unique : TrendBreakoutN (cassure du canal N barres, filtre de tendance EMA50/EMA200 journalières,
   stop initial et stop suiveur en ATR, objectif lointain à 20 R). Grille de 12 réglages :
   unité de temps {H4, D1} × N {20, 55, 100} × (stop, suiveur) {(2, 3), (3, 4)} ATR.
2. Données : H1 (chemin du prix, SL prioritaire), H4 et D1 du broker, jusqu'au 2026-02-28 inclus.
   Mars -> novembre 2026 n'est pas utilisé ici.
3. Coûts : spread typique + commission 7 $/lot + swaps ACTUELS du broker appliqués à tout l'historique
   (approximation). Les résultats sont publiés avec et sans swaps ; les critères doivent passer dans les deux cas.
4. Sélection : pour chaque année de test, le réglage à la meilleure espérance (swaps inclus, >= 30 trades) sur les
   5 années précédentes uniquement ; si aucun réglage n'est positif, pas de trading cette année-là.
5. Portefeuille : Opportunity Hunter (espérance nette >= 0, stratégie@TF positive, une position par paire, toutes
   les cassures d'un même instant) + Risk Engine : 0,5 % de risque par trade, 6 positions max, 3 % de risque total,
   stops larges autorisés (le volume s'adapte), disjoncteur de drawdown désactivé pour MESURER le drawdown.
   Capital de référence 100 000 (évite les arrondis au lot minimum ; les résultats sont en %).
6. Critères (walk-forward concaténé, avec ET sans swaps) : PF >= 1,1 ; espérance > 0 ; >= 30 trades ;
   DD max <= 15 % ; >= 60 % des années positives ; >= 5 instruments positifs ; PF hors meilleur instrument >= 1,0.
7. Réussite -> version locale « candidate », jugée UNE fois par le test forward (mars -> novembre 2026), puis par
   le compte démo en temps réel. Échec -> version rejetée, aucune retouche sur ces données.
"""
from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from ..analysis.features import HTF_FOR, build_features
from ..brain.hunter import HunterConfig, OpportunityHunter
from ..performance.metrics import compute
from ..risk.engine import RiskConfig, RiskEngine
from ..strategies.base import FeatureView
from ..strategies.library import TrendBreakoutN
from . import registry
from .backtest import ExecParams, PricePath, RateBook, candidate_stream, evaluate_raw
from .hunter_backtest import run_hunter_portfolio, tf_matrix
from .swaps import SwapSpec, swap_r

ROOT = Path(__file__).resolve().parents[2]
HOLDOUT_START = pd.Timestamp("2026-03-01", tz="UTC")
Loader = Callable[[str, str, datetime, datetime], pd.DataFrame]

GRID = [(tf, n, sl, tr) for tf in ("H4", "D1") for n in (20, 55, 100) for sl, tr in ((2.0, 3.0), (3.0, 4.0))]
TRAIN_YEARS = 5
MIN_TRADES = 30
CAPITAL = 100_000.0
EXEC = {"max_hold_min": 60 * 24 * 365, "be_trigger_r": 0.0}  # pas de limite de durée pratique, pas de break-even
RISK_OVERRIDES = {"risk_per_trade_pct": 0.5, "max_open_positions": 6, "max_total_risk_pct": 3.0, "min_rr": 1.5,
                  "max_sl_pips": {"DEFAULT": 2000.0, "XAUUSD": 30000.0, "GBPJPY": 4000.0, "EURJPY": 3000.0,
                                  "USDJPY": 3000.0}}
# protocole : espérance nette >= 0 (équivaut à confiance >= 50 %), sans exploration ni filtre de frais
HUNTER = {"mode": "prudent", "min_confidence": 0.5, "max_cost_r": 0.0, "max_new_per_round": 9, "use_timing": False,
          "expiry_bars": {"H4": 1, "D1": 1}}
CRITERIA = "PF ≥ 1,1 ; espérance > 0 ; ≥ 30 trades ; DD ≤ 15 % ; ≥ 60 % des années positives ; ≥ 5 instruments positifs ; PF hors meilleur instrument ≥ 1,0"


def cfg_id(c: tuple) -> str:
    tf, n, sl, tr = c
    return f"{tf}-N{n}-SL{sl:g}-TR{tr:g}"


def strategy_for(c: tuple) -> TrendBreakoutN:
    tf, n, sl, tr = c
    st = TrendBreakoutN()
    st.params = {**st.params, "n": float(n), "sl_atr": sl, "trail_atr": tr}
    st.enabled = True
    return st


def _stats(r: pd.Series) -> dict:
    if not len(r):
        return {"n": 0, "exp_r": None, "pf": None}
    gl = -r[r <= 0].sum()
    return {"n": int(len(r)), "exp_r": round(float(r.mean()), 4), "pf": round(float(r[r > 0].sum() / gl), 3) if gl > 0 else None}


def with_swaps(df: pd.DataFrame, swaps: dict[str, SwapSpec] | None, r_col: str, risk_col: str | None = None,
               entry_col: str = "entry_time", exit_col: str = "close_time", px_col: str = "fill",
               riskpx_col: str = "risk") -> np.ndarray:
    """Swap de chaque trade en R (0 sans données de swap)."""
    out = np.zeros(len(df))
    if not swaps or not len(df):
        return out
    for sym, idx in df.groupby("symbol").indices.items():
        g = df.iloc[idx]
        out[idx] = swap_r(swaps.get(sym), g["direction"], g[entry_col], g[exit_col], g[px_col], g[riskpx_col])
    return out


def criteria(trades: pd.DataFrame, pnl_col: str) -> tuple[bool, list[str], dict]:
    t = trades.copy()
    t["pnl"] = t[pnl_col]
    t["pnl_r"] = t["pnl"] / t["risk_amount"].where(t["risk_amount"] > 0, np.nan)
    m = compute(t, CAPITAL)
    ok, why = True, []
    if (m["n_trades"] or 0) < MIN_TRADES:
        ok = False; why.append(f"moins de {MIN_TRADES} trades ({m['n_trades']})")
    if (m.get("expectancy_r") or -1) <= 0:
        ok = False; why.append(f"espérance non positive ({m.get('expectancy_r')})")
    if (m.get("profit_factor") or 0) < 1.1:
        ok = False; why.append(f"PF < 1,1 ({m.get('profit_factor')})")
    if (m.get("max_drawdown_pct") or 0) > 15:
        ok = False; why.append(f"drawdown > 15 % ({m.get('max_drawdown_pct')})")
    yrs = t.groupby(pd.to_datetime(t["close_time"]).dt.year)["pnl"].sum() if len(t) else pd.Series(dtype=float)
    share = float((yrs > 0).mean()) if len(yrs) else 0.0
    if share < 0.6:
        ok = False; why.append(f"années positives {share:.0%} < 60 %")
    by = t.groupby("symbol")["pnl"].sum() if len(t) else pd.Series(dtype=float)
    if (by > 0).sum() < 5:
        ok = False; why.append(f"{int((by > 0).sum())} instrument(s) positif(s) < 5")
    pf_ex = None
    if len(by):
        rest = t[t["symbol"] != by.idxmax()]["pnl"]
        gl = -rest[rest <= 0].sum()
        pf_ex = round(float(rest[rest > 0].sum() / gl), 3) if gl > 0 else None
        if pf_ex is not None and pf_ex < 1.0:
            ok = False; why.append(f"PF hors {by.idxmax()} < 1,0 ({pf_ex})")
    extra = {"years": {int(k): round(float(v), 2) for k, v in yrs.items()}, "years_positive_share": round(share, 3),
             "by_symbol": {k: round(float(v), 2) for k, v in by.items()}, "pf_ex_top": pf_ex}
    return ok, why or ["tous les critères satisfaits"], {**{k: v for k, v in m.items() if k != "equity_curve"}, **extra}


def select(raws: dict[str, pd.DataFrame], lo: pd.Timestamp, hi: pd.Timestamp) -> tuple[str | None, dict]:
    """Meilleur réglage (espérance avec swaps, >= 30 trades, > 0) sur les trades ouverts ET clos dans [lo, hi)."""
    table = {}
    for cid, raw in raws.items():
        tr = raw[(raw["signal_time"] >= lo) & (raw["signal_time"] < hi) & (raw["close_time"] < hi)]
        table[cid] = _stats(tr["r_swap"])
    ok = {k: v for k, v in table.items() if v["n"] >= MIN_TRADES and (v["exp_r"] or 0) > 0}
    best = max(ok, key=lambda k: ok[k]["exp_r"]) if ok else None
    return best, table


def run_trend(loader: Loader, symbols: list[str], start: datetime, end: datetime | None = None,
              swaps: dict[str, SwapSpec] | None = None, version: str = "v9-trend", register: bool = True,
              train_years: int = TRAIN_YEARS, log: Callable[[str], None] = print) -> dict:
    end = min(pd.Timestamp(end) if end is not None else HOLDOUT_START, HOLDOUT_START)
    ex = ExecParams(**EXEC)
    data, closes, spans = {}, {}, {}
    for s in symbols:
        try:
            h1 = loader(s, "H1", start, end.to_pydatetime())
            frames = {tf: loader(s, tf, start, end.to_pydatetime()) for tf in ("H4", "D1")}
        except Exception as e:  # noqa: BLE001
            log(f"  {s}: EXCLU — {e}")
            continue
        h1 = h1[h1.index < end]
        frames = {k: v[v.index < end] for k, v in frames.items()}
        if len(frames["D1"]) < 600:
            log(f"  {s}: EXCLU — historique trop court ({len(frames['D1'])} bougies D1)")
            continue
        feats = {tf: FeatureView(build_features(frames[tf], [(h, frames[h]) for h in HTF_FOR[tf]], tf)) for tf in ("H4", "D1")}
        data[s] = (feats, PricePath(h1))
        closes[s] = h1["close"]
        spans[s] = [str(h1.index[0]), str(h1.index[-1])]
        log(f"  {s}: H1 {len(h1):,} · H4 {len(frames['H4']):,} · D1 {len(frames['D1']):,} bougies "
            f"({h1.index[0]:%Y-%m-%d} → {h1.index[-1]:%Y-%m-%d})")
    if len(data) < 5:
        raise RuntimeError(f"Trop peu d'instruments exploitables ({len(data)})")
    ratebook = RateBook({k: closes[k] for k in ("USDJPY", "USDCAD", "USDCHF", "EURUSD", "GBPUSD") if k in closes})

    log(f"Évaluation des {len(GRID)} réglages sur tout l'historique (coûts et swaps inclus)...")
    raws, cands = {}, {}
    for c in GRID:
        cid, st, tf = cfg_id(c), strategy_for(c), c[0]
        parts = []
        for s, (feats, path) in data.items():
            cc = candidate_stream(feats[tf], [st], 250)
            cands[(cid, s)] = cc
            r = evaluate_raw(s, feats[tf], path, [st], ex, 250, entry_tf=tf, cands=cc)
            if len(r):
                parts.append(r)
        raw = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        if len(raw):
            raw["tf"] = tf
            raw["signal_time"] = pd.to_datetime(raw["signal_time"], utc=True)
            raw["close_time"] = pd.to_datetime(raw["close_time"], utc=True)
            raw["swap_r"] = with_swaps(raw, swaps, "r")
            raw["r_swap"] = raw["r"] + raw["swap_r"]
        raws[cid] = raw
    grid_rows = []
    for c in GRID:
        cid, raw = cfg_id(c), raws[cfg_id(c)]
        a, b = _stats(raw["r"]) if len(raw) else _stats(pd.Series(dtype=float)), _stats(raw["r_swap"]) if len(raw) else _stats(pd.Series(dtype=float))
        yrs = raw.groupby(raw["signal_time"].dt.year)["r_swap"].mean() if len(raw) else pd.Series(dtype=float)
        sy = raw.groupby("symbol")["r_swap"].mean() if len(raw) else pd.Series(dtype=float)
        grid_rows.append({"config": cid, "trades": a["n"], "exp_r": a["exp_r"], "pf": a["pf"], "exp_r_swap": b["exp_r"],
                          "pf_swap": b["pf"], "years_pos": f"{int((yrs > 0).sum())}/{len(yrs)}",
                          "symbols_pos": f"{int((sy > 0).sum())}/{len(sy)}"})
        log(f"  {cid:<20} {a['n']:>5} trades · esp. {a['exp_r']} R (swaps : {b['exp_r']} R) · PF {b['pf']} · "
            f"années + {grid_rows[-1]['years_pos']} · instruments + {grid_rows[-1]['symbols_pos']}")

    # ---------------- walk-forward avec sélection du réglage sur le passé uniquement
    first_trade = min(r["signal_time"].min() for r in raws.values() if len(r))
    w = pd.Timestamp(year=(first_trade + pd.DateOffset(years=train_years)).year + 1, month=1, day=1, tz="UTC")
    rcfg = RiskConfig(**{**RiskConfig().to_dict(), **RISK_OVERRIDES, "max_drawdown_pct": 100.0})
    windows, parts = [], []
    log(f"Walk-forward : sélection sur {train_years} ans, test par année civile...")
    while w < end:
        w_end = min(w + pd.DateOffset(years=1), end)
        best, _ = select(raws, w - pd.DateOffset(years=train_years), w)
        row = {"test": f"{w:%Y-%m-%d} → {w_end:%Y-%m-%d}", "config": best or "aucun (pas de trading)"}
        if best:
            c = next(x for x in GRID if cfg_id(x) == best)
            tf = c[0]
            train = raws[best][(raws[best]["signal_time"] >= w - pd.DateOffset(years=train_years))
                               & (raws[best]["signal_time"] < w) & (raws[best]["close_time"] < w)].copy()
            train["r"] = train["r_swap"]
            hunter = OpportunityHunter([strategy_for(c)], tf_matrix(train), HunterConfig(**HUNTER), legacy_tf=tf)
            tt = run_hunter_portfolio({(s, tf): data[s][0][tf] for s in data}, {s: data[s][1] for s in data}, hunter,
                                      RiskEngine(rcfg), ex, CAPITAL, start_time=w, end_time=w_end, ratebook=ratebook,
                                      cands={(s, tf): cands[(best, s)] for s in data}, use_timing=False)
            if len(tt):
                tt["config"] = best
                tt["risk_px"] = (tt["entry_price"] - tt["sl"]).abs()
                tt["swap_r"] = with_swaps(tt, swaps, "pnl_r", px_col="entry_price", riskpx_col="risk_px")
                tt["pnl_swap"] = tt["pnl"] + tt["swap_r"] * tt["risk_amount"]
                parts.append(tt)
            row.update({"trades": len(tt), "net": round(float(tt["pnl"].sum()), 2) if len(tt) else 0.0,
                        "net_swap": round(float(tt["pnl_swap"].sum()), 2) if len(tt) else 0.0})
        else:
            row.update({"trades": 0, "net": 0.0, "net_swap": 0.0})
        windows.append(row)
        log(f"  {row['test']} : {row['config']} · {row['trades']} trades · net {row['net']} (swaps : {row['net_swap']})")
        w = w_end
    wf = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(
        columns=["symbol", "pnl", "pnl_swap", "risk_amount", "close_time", "direction"])
    ok_a, why_a, m_a = criteria(wf, "pnl") if len(wf) else (False, ["aucun trade"], {})
    ok_b, why_b, m_b = criteria(wf, "pnl_swap") if len(wf) else (False, ["aucun trade"], {})
    passed = ok_a and ok_b

    # ---------------- version : réglage choisi sur les 5 dernières années (même règle que le walk-forward)
    final, final_table = select(raws, end - pd.DateOffset(years=train_years), end)
    out = ROOT / "reports" / "research_trend" / f"{version}_{datetime.now(timezone.utc):%Y%m%d-%H%M}"
    out.mkdir(parents=True, exist_ok=True)
    if len(wf):
        wf.to_csv(out / "walkforward_trades.csv", index=False)
    pd.DataFrame(grid_rows).to_csv(out / "grid.csv", index=False)
    cand = None
    if final:
        c = next(x for x in GRID if cfg_id(x) == final)
        tf = c[0]
        tr = raws[final][raws[final]["signal_time"] >= end - pd.DateOffset(years=train_years)].copy()
        tr["r"] = tr["r_swap"]
        mdir = ROOT / "models" / version
        mdir.mkdir(parents=True, exist_ok=True)
        st = strategy_for(c)
        (mdir / "strategies.json").write_text(encoding="utf-8", data=json.dumps({st.name: {"params": st.params, "enabled": True}}, indent=2))
        (mdir / "perf_matrix.json").write_text(encoding="utf-8", data=json.dumps(tf_matrix(tr), indent=1))
        hc = asdict(HunterConfig(**HUNTER))
        (mdir / "hunter_config.json").write_text(encoding="utf-8", data=json.dumps(hc, indent=1))
        status = "candidate" if passed else "rejected"
        gate = ([f"walk-forward {windows[0]['test'][:4]}-{windows[-1]['test'][-10:-6]} : critères pré-enregistrés atteints "
                 "(avec et sans swaps)", "activation : test forward (mars → novembre 2026) puis compte démo"]
                if passed else [f"walk-forward : {'; '.join(why_b if not ok_b else why_a)}"])
        cand = {"version": version, "created_at": datetime.now(timezone.utc).isoformat(), "kind": "hunter",
                "family": "trend", "entry_tf": tf, "scan_tfs": [tf], "symbols": list(data), "capital": CAPITAL,
                "config": final, "data_spans": spans, "data_end": str(end - pd.Timedelta(seconds=1)),
                "status": status, "gate": gate, "oos_metrics": m_b, "oos_sans_swaps": m_a,
                "walkforward": {"windows": windows}, "grid": grid_rows, "final_selection": final_table,
                "hunter_config": hc, "exec_params": EXEC, "risk_overrides": RISK_OVERRIDES,
                "risk_config": {**RiskConfig().to_dict(), **RISK_OVERRIDES},
                "swaps": {k: v.to_dict() for k, v in (swaps or {}).items()},
                "artifacts": str(mdir.relative_to(ROOT)), "meta_model_active": False,
                "note": "Recherche tendance H4/D1, protocole pré-enregistré (forex_agent/learning/trend_research.py)."}
        if register:
            registry.add_local_version(cand)
    lines = [f"# Recherche tendance H4/D1 — {version}", "",
             f"Protocole pré-enregistré : `forex_agent/learning/trend_research.py` · données jusqu'au {end - pd.Timedelta(seconds=1):%Y-%m-%d} · "
             f"{len(data)} instruments · capital de référence {CAPITAL:,.0f}, risque {RISK_OVERRIDES['risk_per_trade_pct']} % par trade", "",
             f"**Verdict : {'CRITÈRES ATTEINTS → version candidate (test forward requis)' if passed else 'CRITÈRES NON ATTEINTS → rejetée'}**", "",
             f"Critères : {CRITERIA}", "",
             "| Walk-forward | Trades | Rendement % | PF | Esp. R | DD max % | Années + | Instruments + | PF hors meilleur |",
             "|---|---|---|---|---|---|---|---|---|"]
    for lab, m in (("sans swaps", m_a), ("avec swaps actuels", m_b)):
        if m:
            lines.append(f"| {lab} | {m.get('n_trades')} | {m.get('return_pct')} | {m.get('profit_factor')} | {m.get('expectancy_r')} | "
                         f"{m.get('max_drawdown_pct')} | {m.get('years_positive_share')} | "
                         f"{sum(1 for v in (m.get('by_symbol') or {}).values() if v > 0)}/{len(m.get('by_symbol') or {})} | {m.get('pf_ex_top')} |")
    lines += ["", f"Raisons : sans swaps — {'; '.join(why_a)} · avec swaps — {'; '.join(why_b)}", "",
              "## Fenêtres (réglage choisi sur les 5 années précédentes)", "", "| Test | Réglage | Trades | Net | Net avec swaps |", "|---|---|---|---|---|"]
    lines += [f"| {x['test']} | {x['config']} | {x['trades']} | {x['net']} | {x['net_swap']} |" for x in windows]
    lines += ["", "## Les 12 réglages sur tout l'historique (chaque signal isolément, en R)", "",
              "| Réglage | Trades | Esp. R | PF | Esp. R avec swaps | PF avec swaps | Années + | Instruments + |", "|---|---|---|---|---|---|---|---|"]
    lines += [f"| {g['config']} | {g['trades']} | {g['exp_r']} | {g['pf']} | {g['exp_r_swap']} | {g['pf_swap']} | {g['years_pos']} | {g['symbols_pos']} |"
              for g in grid_rows]
    if m_b and m_b.get("by_symbol"):
        lines += ["", "## Par instrument (walk-forward, avec swaps)", "", "| Instrument | Net |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in sorted(m_b["by_symbol"].items(), key=lambda kv: -kv[1])]
        lines += ["", "## Par année (walk-forward, avec swaps)", "", "| Année | Net |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in m_b["years"].items()]
    if swaps:
        lines += ["", "Swaps du broker utilisés (valeurs actuelles) : " + "; ".join(
            f"{k} mode {v.mode} long {v.long} short {v.short}" for k, v in swaps.items())]
    lines += ["", f"Version finale : réglage **{final or 'aucun'}** choisi sur les 5 dernières années."]
    (out / "REPORT.md").write_text("\n".join(lines), encoding="utf-8")
    return {"passed": passed, "why": {"sans_swaps": why_a, "avec_swaps": why_b}, "metrics": m_b, "metrics_no_swap": m_a,
            "windows": windows, "grid": grid_rows, "final": final, "version": cand["version"] if cand else None,
            "status": cand["status"] if cand else "aucune version", "report": str(out.relative_to(ROOT))}
