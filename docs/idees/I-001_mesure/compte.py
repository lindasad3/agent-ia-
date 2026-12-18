"""Simulation « compte » : règles d'organisation du robot (1 position par instrument, 10 positions au plus, 5 par famille,
4 paris au plus sur une même devise dans le même sens, plus d'entrée dès que la journée réalisée atteint +3 R ou -2 R).
Chaque trade risque 1 R. Frais compris. 2010-06 -> 2026-11."""
import glob, sys
import pandas as pd, numpy as np
pd.set_option("display.width", 250); pd.set_option("display.max_rows", 300); pd.set_option("display.max_columns", 40)
OUT = sys.argv[1]
h = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(OUT + "/h2_*.parquet"))])
m = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(OUT + "/m_*.parquet"))])
m["d_base"] = m["dur_h"]; h["d_base"] = h["dur_h"]
m["hm"] = pd.to_datetime(m.t, utc=True).dt.hour * 60 + pd.to_datetime(m.t, utc=True).dt.minute
m = m[(m.hm >= 420) & (m.hm <= 1230)]
d = pd.concat([h, m], ignore_index=True)
d["t"] = pd.to_datetime(d.t, utc=True)
d = d[d.cost <= 0.10].sort_values("t", kind="stable").reset_index(drop=True)
d["metal"] = d.sym.str.startswith("X")

def bets(sym, sgn):
    if sym.startswith("X"):
        return [("USD", -sgn)]
    return [(sym[:3], sgn), (sym[3:], -sgn)]

def sim(x, exit_of):
    x = x.copy()
    res_col = np.select([x.fam == f for f in exit_of], [x[exit_of[f]] for f in exit_of]) - x.cost.to_numpy()
    dur_col = np.select([x.fam == f for f in exit_of], [x["d_" + exit_of[f]] for f in exit_of])
    T, SY, SG, FA = x.t.dt.tz_localize(None).to_numpy().astype("datetime64[s]"), x.sym.to_numpy(), x.sgn.to_numpy(), x.fam.to_numpy()
    TFA = x.tf.to_numpy()
    open_, taken, day, day_r = {}, [], None, 0.0
    closed_today = []
    for i in range(len(x)):
        t = T[i]
        # clôtures arrivées
        for s in [s for s, p in open_.items() if p[0] <= t]:
            p = open_.pop(s)
            closed_today.append((p[0], p[1]))
        dday = t.astype("datetime64[D]")
        day_r = sum(r for (te, r) in closed_today if te.astype("datetime64[D]") == dday)
        closed_today = [c for c in closed_today if c[0].astype("datetime64[D]") == dday]
        if day_r >= 3.0 or day_r <= -2.0:
            continue
        s = SY[i]
        if s in open_ or len(open_) >= 10:
            continue
        if sum(1 for p in open_.values() if p[2] == FA[i]) >= 5:
            continue
        cnt = {}
        for p in open_.values():
            for b in p[3]:
                cnt[b] = cnt.get(b, 0) + 1
        mine = bets(s, int(SG[i]))
        if any(cnt.get(b, 0) >= 4 for b in mine):
            continue
        te = t + np.timedelta64(int(dur_col[i] * 3600), "s")
        open_[s] = (te, float(res_col[i]), FA[i], mine)
        taken.append((t, te, s, FA[i], TFA[i], float(res_col[i])))
    return pd.DataFrame(taken, columns=["t", "te", "sym", "fam", "tf", "r"])

def report(name, tr):
    tr = tr.sort_values("te")
    tr["y"] = pd.to_datetime(tr.te).dt.year
    cum = tr.r.cumsum().to_numpy()
    dd = float((np.maximum.accumulate(np.maximum(cum, 0)) - cum).max()) if len(cum) else 0
    by = tr.groupby("y").r.sum()
    mo = tr.groupby(pd.to_datetime(tr.te).dt.to_period("M")).r.sum()
    rec = tr[pd.to_datetime(tr.te) >= pd.Timestamp("2023-03-01")]
    yrs = 16.5
    print(f"{name:<46} {len(tr)/yrs:6.0f}/an  moy {tr.r.mean():+.3f}  total {tr.r.sum():+7.0f} R  {tr.r.sum()/yrs:+6.1f} R/an  "
          f"années + {int((by > 0).sum())}/{len(by)}  pire année {by.min():+5.0f}  creux max {dd:4.0f} R  mois + {100*(mo>0).mean():3.0f} %  "
          f"| 2023-03+ : {rec.r.sum()/3.75:+6.1f} R/an")
    return by

BASE = {"petit": "base", "moyen": "base", "grand": "base"}
al = (d.tf != "H1") | (d.fam != "grand") | (d.htf1_trend == d.sgn)
CFG = [
    ("A  robot actuel (tout)", d, BASE),
    ("B  tout, sans petits gains", d[d.tf != "M15"], BASE),
    ("C  métaux seulement (toutes familles)", d[d.metal], BASE),
    ("D  métaux H1+H4, sans petits gains", d[d.metal & (d.tf != "M15")], BASE),
    ("D2 = D + H4 aligné exigé sur gros H1", d[d.metal & (d.tf != "M15") & al], BASE),
    ("E  métaux H4 seulement", d[d.metal & (d.tf == "H4")], BASE),
    ("F  or H4 seulement", d[(d.sym == "XAUUSD") & (d.tf == "H4")], BASE),
    ("F2 or H1+H4 (aligné)", d[(d.sym == "XAUUSD") & (d.tf != "M15") & al], BASE),
    ("G  D2 + gros gains jusqu'à 6 R (stop à l'entrée dès +0,5 R)", d[d.metal & (d.tf != "M15") & al], {"petit": "base", "moyen": "base", "grand": "be_tp6"}),
    ("G2 D2 + gros gains au stop suiveur seul", d[d.metal & (d.tf != "M15") & al], {"petit": "base", "moyen": "base", "grand": "trail"}),
    ("G3 E  + gros gains au stop suiveur seul", d[d.metal & (d.tf == "H4")], {"petit": "base", "moyen": "base", "grand": "trail"}),
    ("H  devises seulement H1+H4", d[~d.metal & (d.tf != "M15")], BASE),
    ("I  devises seulement petits gains", d[~d.metal & (d.tf == "M15")], BASE),
]
tabs = {}
for name, x, ex in CFG:
    tr = sim(x, ex)
    tr.to_parquet(f"{OUT}/pf_{name.split()[0]}.parquet")
    tabs[name.split()[0]] = report(name, tr)
print("\n== total R par année")
print(pd.DataFrame(tabs).round(0).fillna(0).astype(int).to_string())
