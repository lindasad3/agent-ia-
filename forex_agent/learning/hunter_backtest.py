"""Backtest et apprentissage de l'Opportunity Hunter (multi-paires, multi-unités de temps, classement global).

À chaque instant où au moins une bougie se clôture (M5, M15, H1…), toutes les opportunités détectées sur toutes
les paires et unités de temps sont évaluées, classées par espérance nette, puis allouées dans l'ordre par le
Risk Engine (une nouvelle position par tour, une position par paire). Le timing est rejoué sur les bougies M1
réelles : repli (ordre limite touché ou non avant expiration) ou bougie M5 de confirmation.
"""
from __future__ import annotations

import json
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from ..analysis.features import TF_MINUTES, features_from_m1, resample
from ..brain.decision import BrainConfig
from ..brain.hunter import ENTER, SKIP, WAIT_CONFIRM, WAIT_PULLBACK, WAIT_SPREAD, HunterConfig, OpportunityHunter
from ..data.hf_dataset import DEFAULT_PAIRS, load_m1
from ..models import AccountInfo, Candidate, Position, Tick
from ..performance.metrics import compute
from ..risk.engine import RiskConfig, RiskEngine, RiskState
from ..strategies.base import FeatureView
from ..strategies.library import default_strategies
from ..symbols import get_spec, value_per_price_unit
from . import registry
from .backtest import ExecParams, PricePath, RateBook, candidate_stream, evaluate_raw, perf_matrix

ROOT = Path(__file__).resolve().parents[2]


def tf_matrix(raw: pd.DataFrame) -> dict:
    """Matrice apprise par stratégie@unité de temps (ex. « trend_trail@M15 »)."""
    if raw is None or not len(raw):
        return {}
    r = raw.copy()
    r["strategy"] = r["strategy"] + "@" + r["tf"]
    return perf_matrix(r)


def _ctx_at(m5: FeatureView | None, t: pd.Timestamp) -> dict | None:
    """Dernière bougie M5 clôturée à l'instant t (anti-fuite : clôture <= t)."""
    if m5 is None:
        return None
    j = int(m5.index.searchsorted(t - pd.Timedelta(minutes=5), side="right")) - 1
    if j < 0:
        return None
    e, a = float(m5["ema20"][j]), float(m5["atr"][j])
    if not (np.isfinite(e) and np.isfinite(a)) or a <= 0:
        return None
    return {"ema20": e, "atr": a, "open": float(m5["open"][j]), "close": float(m5["close"][j]), "time": m5.index[j]}


def run_hunter_portfolio(feats: dict[tuple[str, str], FeatureView], paths: dict[str, PricePath], hunter: OpportunityHunter,
                         risk: RiskEngine, ex: ExecParams, capital: float = 10_000.0,
                         start_time: pd.Timestamp | None = None, end_time: pd.Timestamp | None = None,
                         ratebook: RateBook | None = None, cands: dict | None = None, use_timing: bool = True,
                         learn: bool = False) -> pd.DataFrame:
    """learn=True : comme en direct, chaque trade clôturé met à jour la confiance de sa stratégie (bandit)."""
    events: dict[pd.Timestamp, list] = {}
    for (sym, tf), F in feats.items():
        cc = cands[(sym, tf)] if cands else candidate_stream(F, hunter.strategies)
        tfm = pd.Timedelta(minutes=TF_MINUTES[tf])
        for i, cl in cc.items():
            t = pd.Timestamp(F.index[i]) + tfm
            if (start_time is not None and t < start_time) or (end_time is not None and t >= end_time):
                continue
            events.setdefault(t, []).append((sym, tf, i, cl))
    equity = capital
    state = RiskState(capital, capital, capital)
    open_tr: list[dict] = []
    closed: list[dict] = []
    cur_day = cur_week = None
    for t in sorted(events):
        for tr in sorted([x for x in open_tr if x["close_time"] <= t], key=lambda x: x["close_time"]):
            equity += tr["pnl"]
            open_tr.remove(tr); closed.append(tr)
            if learn:
                hunter.learner.add(f"{tr['strategy']}@{tr['timeframe']}", tr["pnl_r"], tr["close_time"].to_pydatetime())
            state.peak_equity = max(state.peak_equity, equity)
        if t.date() != cur_day:
            cur_day, state.day_start_equity = t.date(), equity
        if t.isocalendar()[:2] != cur_week:
            cur_week, state.week_start_equity = t.isocalendar()[:2], equity
        rates = ratebook.rates_at(t) if ratebook else {}

        def vfn(sp, px, _r=rates):
            return value_per_price_unit(sp, px, "USD", _r)

        opps, ticks = [], {}
        for sym, tf, i, cl in events[t]:
            path = paths[sym]
            k = path.start_index(t)
            if k >= len(path.t):
                continue
            spec = get_spec(sym)
            spread = spec.typical_spread_pips * spec.pip_size * ex.spread_mult
            bid = path.o[k]
            ticks[sym] = (k, bid, spread)
            for o in hunter.detect(sym, tf, feats[(sym, tf)], i, t.to_pydatetime(), precomputed=cl):
                ctx = _ctx_at(feats.get((sym, "M5")), t) if use_timing else None
                hunter.evaluate(o, bid, bid + spread, spec, vfn(spec, bid), equity * risk.cfg.risk_per_trade_pct / 100,
                                ctx=ctx, now=t.to_pydatetime())
                if not use_timing and o.timing != SKIP:
                    o.timing = ENTER
                opps.append(o)
        ranked = hunter.rank(opps)
        busy = {x["symbol"] for x in open_tr}
        for o in ranked:
            okk, _ = hunter.eligible(o)
            if not okk or o.symbol in busy or o.timing == SKIP:
                continue
            k, bid, spread = ticks[o.symbol]
            path = paths[o.symbol]
            sig = hunter.to_signal(o, len(ranked), 0, [], t.to_pydatetime())
            positions = [Position(0, x["symbol"], x["direction"], x["volume"], x["entry_price"], x["sl"], x["tp"], x["entry_time"])
                         for x in open_tr if x["entry_time"] <= t]
            rd = risk.evaluate(sig, AccountInfo(equity, equity, equity), positions,
                               Tick(o.symbol, bid, bid + spread, t.to_pydatetime()), state, vfn, now=t.to_pydatetime())
            if not rd.approved:
                continue
            # Timing rejoué sur les bougies M1
            start, fill = k, None
            expiry = pd.Timestamp(o.expires_at)
            end_k = min(len(path.t), int(np.searchsorted(path.t, expiry.as_unit("ns").value)))
            if o.timing == WAIT_PULLBACK and o.limit_price is not None:
                seg_l, seg_h = path.l[k:end_k], path.h[k:end_k]
                hit = (seg_l + spread <= o.limit_price) if o.sgn > 0 else (seg_h >= o.limit_price)
                if not hit.any():
                    continue  # le repli n'est pas venu : opportunité expirée, pas de trade
                start, fill = k + int(np.argmax(hit)), o.limit_price
            elif o.timing == WAIT_CONFIRM:
                m5 = feats.get((o.symbol, "M5"))
                if m5 is None:
                    continue
                j0 = int(m5.index.searchsorted(t, side="left"))
                found = None
                for j in range(j0, min(j0 + 12, m5.n)):
                    ct = pd.Timestamp(m5.index[j]) + pd.Timedelta(minutes=5)
                    if ct > expiry:
                        break
                    if (m5["close"][j] - m5["open"][j]) * o.sgn > 0:
                        found = ct
                        break
                if found is None:
                    continue
                start = path.start_index(found)
            elif o.timing == WAIT_SPREAD:
                pass  # spreads constants en backtest : entrée immédiate
            res = path.simulate(start, o.direction, o.sl, o.tp, spread, ex, o.trail, fill=fill)
            if res is None:
                continue
            spec = get_spec(o.symbol)
            vpu = vfn(spec, res["fill"])
            gross = (res["exit"] - res["fill"]) * o.sgn * rd.volume * vpu
            commission = spec.commission_per_lot * rd.volume
            risk_amt = res["risk"] * rd.volume * vpu
            pnl = gross - commission
            open_tr.append({"symbol": o.symbol, "strategy": o.strategy, "timeframe": o.tf, "direction": o.direction,
                            "regime": o.regime, "rank": o.rank, "n_opps": len(ranked), "ev_now": o.ev_now,
                            "timing": o.timing, "entry_time": res["entry_time"], "close_time": res["exit_time"],
                            "entry_price": res["fill"], "exit_price": res["exit"], "sl": o.sl, "tp": o.tp,
                            "volume": rd.volume, "risk_amount": risk_amt, "pnl": pnl,
                            "pnl_r": pnl / risk_amt if risk_amt else 0.0, "close_reason": res["reason"]})
            busy.add(o.symbol)
            if len([x for x in open_tr if x["entry_time"] >= t]) >= hunter.cfg.max_new_per_round:
                break
    closed += sorted(open_tr, key=lambda x: x["close_time"])
    return pd.DataFrame(closed)


def train_hunter(symbols: list[str] | None = None, tfs: tuple[str, ...] = ("M5", "M15", "H1"), capital: float = 10_000.0,
                 oos_frac: float = 0.3, version: str | None = None, log=print, note: str = "", oos_consulted: bool = False) -> dict:
    t0 = time.time()
    symbols = symbols or DEFAULT_PAIRS
    version = version or "v6-hunter"
    out = ROOT / "reports" / "learning" / version
    mdir = ROOT / "models" / version
    out.mkdir(parents=True, exist_ok=True); mdir.mkdir(parents=True, exist_ok=True)
    ex = ExecParams()
    strategies = default_strategies()
    feats, paths, cands, raws, closes = {}, {}, {}, [], {}
    for s in symbols:
        m1 = load_m1(s)
        m1 = m1[m1.index < "2026-03-01"]  # mars -> novembre 2026 reste réservé au jugement final
        paths[s] = PricePath(m1)
        closes[s] = resample(m1, "H1")["close"]
        for tf in tfs:
            F = FeatureView(features_from_m1(m1, tf))
            feats[(s, tf)] = F
            cands[(s, tf)] = candidate_stream(F, strategies, 300)
            r = evaluate_raw(s, F, paths[s], strategies, ex, 300, entry_tf=tf, cands=cands[(s, tf)])
            if len(r):
                r["tf"] = tf
                raws.append(r)
        log(f"  {s} : {', '.join(tfs)} évalués ({time.time() - t0:.0f}s)")
    raw = pd.concat(raws, ignore_index=True)
    start = max(paths[s].t[0] for s in symbols)
    end_common = min(paths[s].t[-1] for s in symbols)
    start, end_common = pd.Timestamp(int(start), unit="ns", tz="UTC") + pd.Timedelta(days=30), pd.Timestamp(int(end_common), unit="ns", tz="UTC")
    cut = start + (end_common - start) * (1 - oos_frac)
    raw_is = raw[(pd.to_datetime(raw["signal_time"]) < cut) & (pd.to_datetime(raw["close_time"]) < cut)]
    matrix_is = tf_matrix(raw_is)
    ratebook = RateBook({k: closes[k] for k in ("USDJPY", "USDCAD", "USDCHF", "EURUSD", "GBPUSD") if k in closes})
    rcfg = RiskConfig()
    # Choix du timing sur la période d'apprentissage uniquement (matrice IS rejouée sur l'IS : biais identique
    # pour les deux variantes) ; l'OOS ne sert qu'à mesurer.
    is_res = {}
    for timing in (True, False):
        h = OpportunityHunter(strategies, matrix_is, HunterConfig(mode="prudent", use_timing=timing))
        tr = run_hunter_portfolio(feats, paths, h, RiskEngine(rcfg), ex, capital, start_time=start + pd.Timedelta(days=60),
                                  end_time=cut, ratebook=ratebook, cands=cands, use_timing=timing)
        is_res[timing] = compute(tr, capital)
        log(f"IS {'avec' if timing else 'sans'} timing : {is_res[timing]['n_trades']} trades, PF {is_res[timing]['profit_factor']}")
    use_timing = (is_res[True]["net_profit"] or 0) >= (is_res[False]["net_profit"] or 0)
    hcfg = HunterConfig(mode="prudent", use_timing=use_timing)
    log(f"Timing retenu (IS) : {'oui' if use_timing else 'non'}")
    results = {}
    for label, timing in (("hunter_timing", True), ("hunter_sans_timing", False)):
        log(f"Hors échantillon : {label}")
        h = OpportunityHunter(strategies, matrix_is, HunterConfig(mode="prudent", use_timing=timing))
        tr = run_hunter_portfolio(feats, paths, h, RiskEngine(rcfg), ex, capital, start_time=cut, ratebook=ratebook,
                                  cands=cands, use_timing=timing)
        results[label] = (tr, compute(tr, capital))
    oos_trades, oos_m = results["hunter_timing" if use_timing else "hunter_sans_timing"]
    log("Walk-forward (12 mois / 3 mois)")
    wf_rows, windows = [], []
    w = start + pd.DateOffset(months=12)
    while w < end_common:
        w_end = w + pd.DateOffset(months=3)
        trn = raw[(pd.to_datetime(raw["signal_time"]) >= w - pd.DateOffset(months=12)) & (pd.to_datetime(raw["signal_time"]) < w)
                  & (pd.to_datetime(raw["close_time"]) < w)]
        h = OpportunityHunter(strategies, tf_matrix(trn), hcfg)
        tt = run_hunter_portfolio(feats, paths, h, RiskEngine(rcfg), ex, capital, start_time=w, end_time=w_end,
                                  ratebook=ratebook, cands=cands, use_timing=use_timing)
        m = compute(tt, capital)
        windows.append({"test_start": f"{w:%Y-%m-%d}", "test_end": f"{w_end:%Y-%m-%d}", "trades": m["n_trades"],
                        "net": m["net_profit"], "profit_factor": m["profit_factor"], "win_rate": m["win_rate"],
                        "max_dd_pct": m["max_drawdown_pct"]})
        if len(tt):
            wf_rows.append(tt)
        w = w_end
    wf_m = compute(pd.concat(wf_rows, ignore_index=True) if wf_rows else pd.DataFrame(), capital)
    matrix_all = tf_matrix(raw)
    (mdir / "strategies.json").write_text(encoding="utf-8", data=json.dumps({s.name: {"params": s.params, "enabled": s.enabled} for s in strategies}, indent=2))
    (mdir / "perf_matrix.json").write_text(encoding="utf-8", data=json.dumps(matrix_all, indent=1))
    (mdir / "hunter_config.json").write_text(encoding="utf-8", data=json.dumps(asdict(hcfg), indent=1))
    conc = {}
    if len(oos_trades):
        oos_trades.to_csv(out / "oos_trades.csv", index=False)
        by = oos_trades.groupby("symbol")["pnl"].sum().sort_values(ascending=False)
        top = str(by.index[0])
        rest = compute(oos_trades[oos_trades["symbol"] != top], capital)
        conc = {"top_symbol": top, "top_net": round(float(by.iloc[0]), 2), "total_net": round(float(by.sum()), 2),
                "sans_top": {k: rest[k] for k in ("n_trades", "net_profit", "profit_factor", "expectancy_r")}}
    raw_summary = raw_is.groupby(["strategy", "tf"])["r"].agg(["size", "mean"]).round(3).reset_index()
    cand = {"version": version, "created_at": datetime.now(timezone.utc).isoformat(), "entry_tf": "H1", "scan_tfs": list(tfs),
            "kind": "hunter", "symbols": symbols, "capital": capital, "is_period": [str(start), str(cut)],
            "oos_period": [str(cut), str(end_common)], "data_end": "2026-02-28T23:59:59+00:00",
            "oos_metrics": {k: v for k, v in oos_m.items() if k != "equity_curve"},
            "oos_equity_curve": oos_m.get("equity_curve", []),
            "oos_sans_timing": {k: v for k, v in results["hunter_sans_timing"][1].items() if k not in ("equity_curve",)},
            "oos_avec_timing": {k: v for k, v in results["hunter_timing"][1].items() if k not in ("equity_curve",)},
            "is_timing_choice": {"avec": {k: is_res[True][k] for k in ("n_trades", "net_profit", "profit_factor")},
                                 "sans": {k: is_res[False][k] for k in ("n_trades", "net_profit", "profit_factor")},
                                 "retenu": "avec" if use_timing else "sans"},
            "tradable_tfs": sorted({k for k, x in matrix_is.items()
                                    if (x.get("all") or {}).get("sum_r", 0) / ((x.get("all") or {}).get("n", 0) + hcfg.shrink_k) > 0.0
                                    and (x.get("all") or {}).get("n", 0) >= hcfg.min_trades_cell}),
            "walkforward": {"windows": windows, "metrics": {k: v for k, v in wf_m.items() if k != "equity_curve"}},
            "raw_by_tf": raw_summary.to_dict("records"), "brain_config": asdict(BrainConfig()), "hunter_config": asdict(hcfg),
            "risk_config": rcfg.to_dict(), "artifacts": str(mdir.relative_to(ROOT)), "meta_model_active": False,
            "duration_s": round(time.time() - t0, 1), "note": note, "oos_consulted": oos_consulted,
            "oos_concentration": conc}
    reg = registry.register(cand)
    (out / "metrics.json").write_text(encoding="utf-8", data=json.dumps(cand, indent=2, default=str, ensure_ascii=False))
    write_report(cand, out / "REPORT.md")
    log(f"Version {version} : {reg['status']} — {'; '.join(reg['gate'])}")
    return cand


def write_report(c: dict, path: Path) -> None:
    def row(m):
        return (f"| {m.get('n_trades')} | {m.get('net_profit')} | {m.get('return_pct')} | {m.get('win_rate')} | "
                f"{m.get('profit_factor')} | {m.get('expectancy_r')} | {m.get('max_drawdown_pct')} |")
    L = [f"# Opportunity Hunter — {c['version']}", "",
         f"Scan {', '.join(c['scan_tfs'])} · {len(c['symbols'])} paires · IS {c['is_period'][0][:10]} → {c['is_period'][1][:10]} · "
         f"OOS {c['oos_period'][0][:10]} → {c['oos_period'][1][:10]}", "",
         f"**Statut : {c['status'].upper()}** — {'; '.join(c['gate'])}", "",
         *([f"> {c['note']}", ""] if c.get("note") else []),
         "| Hors échantillon | Trades | Net | Rendement % | Win rate | PF | Esp. R | DD max % |", "|---|---|---|---|---|---|---|---|",
         "| Hunter avec timing " + row(c.get("oos_avec_timing") or c["oos_metrics"]), "| Hunter sans timing " + row(c["oos_sans_timing"]), "",
         *([f"Timing choisi sur l'IS : **{c['is_timing_choice']['retenu']}** (IS avec : PF {c['is_timing_choice']['avec']['profit_factor']}, "
            f"sans : PF {c['is_timing_choice']['sans']['profit_factor']}). Le statut est jugé sur la variante retenue.", ""]
           if c.get("is_timing_choice") else []),
         *([f"Stratégie@TF autorisées (espérance IS > 0 après coûts, toutes paires) : {', '.join(c['tradable_tfs']) or 'aucune'}", ""]
           if "tradable_tfs" in c else []),
         "## Walk-forward", "", "| Fenêtre | Trades | Net | PF | Win rate | DD % |", "|---|---|---|---|---|---|"]
    L += [f"| {w['test_start']} → {w['test_end']} | {w['trades']} | {w['net']} | {w['profit_factor']} | {w['win_rate']} | {w['max_dd_pct']} |"
          for w in c["walkforward"]["windows"]]
    wm = c["walkforward"]["metrics"]
    cc = c.get("oos_concentration") or {}
    if cc:
        L += ["", "## Robustesse : concentration du résultat OOS", "",
              f"Meilleure paire : **{cc['top_symbol']}** = {cc['top_net']} sur {cc['total_net']} de profit net. "
              f"Sans {cc['top_symbol']} : {cc['sans_top']['n_trades']} trades, net {cc['sans_top']['net_profit']}, "
              f"PF {cc['sans_top']['profit_factor']}, espérance {cc['sans_top']['expectancy_r']} R."]
    L += ["", f"Global walk-forward : {wm.get('n_trades')} trades, net {wm.get('net_profit')}, PF {wm.get('profit_factor')}", "",
          "## Stratégies par unité de temps — période IS uniquement (évaluation isolée, coûts inclus)", "", "| Stratégie | TF | Trades | Esp. R |", "|---|---|---|---|"]
    L += [f"| {r['strategy']} | {r['tf']} | {r['size']} | {r['mean']:+.3f} |" for r in c["raw_by_tf"]]
    by_tf = (c["oos_metrics"].get("by_timeframe") or {})
    if by_tf:
        L += ["", "## OOS par unité de temps (trades réellement choisis par le Hunter)", "", "| TF | Trades | Net | PF |", "|---|---|---|---|"]
        L += [f"| {k} | {v['n']} | {v['net']} | {v['profit_factor']} |" for k, v in by_tf.items()]
    path.write_text("\n".join(L), encoding="utf-8")
