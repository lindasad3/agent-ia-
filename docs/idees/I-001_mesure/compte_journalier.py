import glob, sys
import pandas as pd, numpy as np
sys.argv = [sys.argv[0], sys.argv[1]]
src = open(__file__.replace("compte_journalier.py", "compte.py"), encoding="utf-8").read().split("BASE = {")[0]
exec(src)                                    # charge d (H1/H4/M15), sim, report
dd = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(OUT + "/d1_*.parquet"))])
dd["d_base"] = dd["dur_h"]; dd["t"] = pd.to_datetime(dd.t, utc=True); dd["metal"] = True
dd = dd[dd.cost <= 0.10]
allm = pd.concat([d[d.metal & (d.tf == "H4")], dd], ignore_index=True).sort_values("t", kind="stable").reset_index(drop=True)
B = {"petit": "base", "moyen": "base", "grand": "base"}
tabs = {}
for name, x, ex in [
    ("J  métaux journalier seul (sortie actuelle 3 R)", dd, B),
    ("J2 métaux journalier, objectif 6 R", dd, {"petit": "base", "moyen": "base", "grand": "be_tp6"}),
    ("J3 métaux journalier, stop suiveur seul", dd, {"petit": "base", "moyen": "base", "grand": "trail"}),
    ("J4 or journalier seul (3 R)", dd[dd.sym == "XAUUSD"], B),
    ("K  métaux H4 + journalier (1 position/instrument)", allm, B),
    ("K2 idem, gros gains objectif 6 R", allm, {"petit": "base", "moyen": "base", "grand": "be_tp6"}),
    ("K3 idem, gros gains stop suiveur seul", allm, {"petit": "base", "moyen": "base", "grand": "trail"}),
]:
    tr = sim(x.sort_values("t", kind="stable").reset_index(drop=True), ex)
    tr.to_parquet(f"{OUT}/pf_{name.split()[0]}.parquet")
    tabs[name.split()[0]] = report(name, tr)
print(pd.DataFrame(tabs).round(0).fillna(0).astype(int).to_string())
for k in ("J", "K"):
    tr = pd.read_parquet(f"{OUT}/pf_{k}.parquet")
    print(k, "durée moyenne (jours) :", round(((tr.te - tr.t).dt.total_seconds() / 86400).mean(), 1),
          " gagnants % :", round(100 * (tr.r > 0.1).mean()), " par instrument/tf :", tr.groupby(["sym", "tf"]).r.agg(["count", "mean", "sum"]).round(2).to_dict("index"))
