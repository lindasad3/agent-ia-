"""Étude « machine à opportunités » : fréquence des ordres contre rentabilité, profil par profil (walk-forward).

    .venv/bin/python scripts/profile_study.py            # données M1 locales 2023 -> 2025, 9 instruments

Chaque fenêtre de test de 3 mois utilise uniquement les statistiques apprises sur les 12 mois précédents.
Durée de détention comme en direct (pas de fermeture forcée à 48 h), coûts inclus (spread + 7 $/lot), Risk Engine
avec limites jour/semaine actives et disjoncteur de drawdown désactivé pour MESURER le drawdown.
Ces données ont déjà servi aux versions précédentes : résultats indicatifs, le compte démo reste le vrai juge.
"""
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from forex_agent.analysis.features import features_from_m1, resample  # noqa: E402
from forex_agent.brain.hunter import HunterConfig, OpportunityHunter  # noqa: E402
from forex_agent.data.hf_dataset import DEFAULT_PAIRS, load_m1  # noqa: E402
from forex_agent.learning.backtest import ExecParams, PricePath, RateBook, candidate_stream, evaluate_raw  # noqa: E402
from forex_agent.learning.hunter_backtest import run_hunter_portfolio, tf_matrix  # noqa: E402
from forex_agent.performance.metrics import compute  # noqa: E402
from forex_agent.risk.engine import RiskConfig, RiskEngine  # noqa: E402
from forex_agent.strategies.base import FeatureView  # noqa: E402
from forex_agent.strategies.library import default_strategies  # noqa: E402

AGGR_RISK = {"risk_per_trade_pct": 0.5, "max_open_positions": 6, "max_total_risk_pct": 3.0, "min_score": 0.0}
PROFILES = {
    "actuel": ({"min_ev_r": 0.05, "min_score": 60.0, "max_new_per_round": 1, "use_timing": False}, {}),
    "opportunités (avantage ≥ 0)": ({"min_ev_r": 0.0, "min_score": 0.0, "max_new_per_round": 3, "use_timing": False}, AGGR_RISK),
    "ancienne machine (gain ≥ 2R, sans filtre de frais)": ({"require_edge": False, "min_payoff_rr": 2.0, "min_score": 0.0,
                                                         "max_new_per_round": 3, "use_timing": False}, AGGR_RISK),
    "tout prendre": ({"require_edge": False, "min_payoff_rr": 0.0, "min_score": 0.0, "max_new_per_round": 5,
                      "use_timing": False}, AGGR_RISK),
    "actif (frais ≤ 5 % du risque)": ({"require_edge": False, "min_score": 0.0, "max_new_per_round": 3,
                                       "use_timing": False, "max_cost_r": 0.05}, AGGR_RISK),
    "machine (frais ≤ 10 % du risque)": ({"require_edge": False, "min_score": 0.0, "max_new_per_round": 3,
                                          "use_timing": False, "max_cost_r": 0.10}, AGGR_RISK),
    "H1 toutes stratégies": ({"require_edge": False, "min_score": 0.0, "max_new_per_round": 3, "use_timing": False,
                              "allowed_tfs": ("H1",)}, AGGR_RISK),
    "H1 + M15, frais ≤ 10 %": ({"require_edge": False, "min_score": 0.0, "max_new_per_round": 3, "use_timing": False,
                                "allowed_tfs": ("H1", "M15"), "max_cost_r": 0.10}, AGGR_RISK),
}
ONLY = [a for a in sys.argv[1:] if not a.startswith("-")]
TFS = ("M5", "M15", "H1")
CAPITAL = 10_000.0
EX = ExecParams(max_hold_min=60 * 24 * 30)  # comme en direct : le stop suiveur gère la sortie (plafond 30 jours)


def stats(tr: pd.DataFrame, days: int) -> dict:
    m = compute(tr, CAPITAL)
    if not len(tr):
        return {"trades": 0}
    r = tr["pnl_r"]
    # journée de marché : l'ouverture du dimanche soir (21 h ou 22 h UTC) appartient au lundi, un samedi au vendredi
    d = pd.to_datetime(tr["entry_time"]).dt.normalize()
    wd = d.dt.weekday
    d = d + pd.to_timedelta((wd == 6).astype(int), unit="D") - pd.to_timedelta((wd == 5).astype(int), unit="D")
    per_day = tr.groupby(d.dt.date).size()
    w, l_ = r[r > 0], r[r <= 0]
    return {"trades": int(len(tr)), "par_jour": round(len(tr) / days, 2), "jours_avec_ordre_pct": round(100 * len(per_day) / days, 1),
            "max_par_jour": int(per_day.max()), "win_rate_pct": round(100 * len(w) / len(r), 1),
            "gain_moyen_R": round(float(w.mean()), 2) if len(w) else None, "perte_moyenne_R": round(float(l_.mean()), 2) if len(l_) else None,
            "plus_gros_gain_R": round(float(r.max()), 1), "pf": m["profit_factor"], "esperance_R": m["expectancy_r"],
            "net_pct": round(100 * float(tr["pnl"].sum()) / CAPITAL, 1), "dd_max_pct": m["max_drawdown_pct"],
            "par_tf": {k: {"n": v["n"], "pf": v["profit_factor"]} for k, v in (m.get("by_timeframe") or {}).items()}}


def main() -> int:
    t0 = time.time()
    strategies = default_strategies()
    feats, paths, cands, raws, closes = {}, {}, {}, [], {}
    for s in DEFAULT_PAIRS:
        m1 = load_m1(s)
        m1 = m1[m1.index < "2026-03-01"]
        paths[s] = PricePath(m1)
        closes[s] = resample(m1, "H1")["close"]
        for tf in TFS:
            F = FeatureView(features_from_m1(m1, tf))
            feats[(s, tf)] = F
            cands[(s, tf)] = candidate_stream(F, strategies, 300)
            r = evaluate_raw(s, F, paths[s], strategies, EX, 300, entry_tf=tf, cands=cands[(s, tf)])
            if len(r):
                r["tf"] = tf
                raws.append(r)
        print(f"  {s} prêt ({time.time() - t0:.0f}s)", flush=True)
    raw = pd.concat(raws, ignore_index=True)
    raw["signal_time"] = pd.to_datetime(raw["signal_time"], utc=True)
    raw["close_time"] = pd.to_datetime(raw["close_time"], utc=True)
    start = pd.Timestamp(int(max(paths[s].t[0] for s in paths)), unit="ns", tz="UTC") + pd.Timedelta(days=30)
    end = pd.Timestamp(int(min(paths[s].t[-1] for s in paths)), unit="ns", tz="UTC")
    ratebook = RateBook({k: closes[k] for k in ("USDJPY", "USDCAD", "USDCHF", "EURUSD", "GBPUSD") if k in closes})
    windows = []
    w = start + pd.DateOffset(months=12)
    while w < end:
        windows.append((w, min(w + pd.DateOffset(months=3), end)))
        w = windows[-1][1]
    days = int(np.busday_count(windows[0][0].date(), windows[-1][1].date()))
    print(f"Walk-forward : {len(windows)} fenêtres, {windows[0][0]:%Y-%m-%d} → {windows[-1][1]:%Y-%m-%d} ({days} jours ouvrés)")
    out = {}
    for name, (hc, rc) in PROFILES.items():
        if ONLY and not any(o in name for o in ONLY):
            continue
        parts = []
        for a, b in windows:
            trn = raw[(raw["signal_time"] >= a - pd.DateOffset(months=12)) & (raw["signal_time"] < a) & (raw["close_time"] < a)]
            h = OpportunityHunter(strategies, tf_matrix(trn), HunterConfig(**hc))
            risk = RiskEngine(RiskConfig(**{**RiskConfig().to_dict(), **rc, "max_drawdown_pct": 100.0}))
            tt = run_hunter_portfolio(feats, paths, h, risk, EX, CAPITAL, start_time=a, end_time=b, ratebook=ratebook,
                                      cands=cands, use_timing=hc.get("use_timing", True))
            if len(tt):
                parts.append(tt)
        tr = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
        out[name] = stats(tr, days)
        x = out[name]
        print(f"\n{name}\n  {x.get('trades')} trades · {x.get('par_jour')} par jour · ordres {x.get('jours_avec_ordre_pct')} % des jours "
              f"(max {x.get('max_par_jour')}/jour)\n  gagnants {x.get('win_rate_pct')} % · gain moyen {x.get('gain_moyen_R')} R · "
              f"perte moyenne {x.get('perte_moyenne_R')} R · plus gros gain {x.get('plus_gros_gain_R')} R\n"
              f"  PF {x.get('pf')} · espérance {x.get('esperance_R')} R · résultat {x.get('net_pct')} % · DD max {x.get('dd_max_pct')} %"
              f"\n  par unité de temps : {x.get('par_tf')}", flush=True)
    d = ROOT / "reports" / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    if ONLY and (d / "profiles.json").exists():  # étude partielle : complète les profils déjà mesurés
        prev = json.loads((d / "profiles.json").read_text(encoding="utf-8")).get("profiles", {})
        out = {**prev, **out}
    (d / "profiles.json").write_text(json.dumps({"windows": [[str(a), str(b)] for a, b in windows], "days": days,
                                                 "profiles": out}, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    L = ["# Machine à opportunités : fréquence contre rentabilité", "",
         f"Walk-forward {windows[0][0]:%Y-%m-%d} → {windows[-1][1]:%Y-%m-%d} ({days} jours ouvrés), 9 instruments, M5/M15/H1, "
         "statistiques apprises sur les 12 mois précédant chaque fenêtre, coûts inclus, détention comme en direct.", "",
         "| Profil | Trades/jour | Jours avec ordre | Gagnants | Gain moyen | Perte moyenne | PF | Résultat | DD max |",
         "|---|---|---|---|---|---|---|---|---|"]
    for k, x in out.items():
        L.append(f"| {k} | {x.get('par_jour')} | {x.get('jours_avec_ordre_pct')} % | {x.get('win_rate_pct')} % | {x.get('gain_moyen_R')} R | "
                 f"{x.get('perte_moyenne_R')} R | {x.get('pf')} | {x.get('net_pct')} % | {x.get('dd_max_pct')} % |")
    (d / "REPORT.md").write_text("\n".join(L), encoding="utf-8")
    print(f"\nRapport : reports/profiles/REPORT.md ({time.time() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
