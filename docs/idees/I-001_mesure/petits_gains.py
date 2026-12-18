import glob, sys
import pandas as pd, numpy as np
pd.set_option("display.width", 250); pd.set_option("display.max_rows", 300); pd.set_option("display.max_columns", 40)
d = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(sys.argv[1] + "/m_*.parquet"))])
d["t"] = pd.to_datetime(d["t"], utc=True); d["y"] = d.t.dt.year
d["hm"] = d.t.dt.hour * 60 + d.t.dt.minute
print("idées M15 brutes :", len(d), " dont frais > 10 % du risque :", round(100 * (d.cost > 0.10).mean(), 1), "%")
d = d[(d.cost <= 0.10) & (d.hm >= 420) & (d.hm <= 1230)].copy()      # fenêtre actuelle 07:00-20:30 UTC
d["grp"] = np.where(d.sym.str.startswith("X"), d.sym, "devises")
d["per"] = np.where(d.y <= 2018, "A 2010-18", "B 2019-26")
EX = ["base", "raw", "tp1", "tp1.5", "tp2", "tp3", "be_tp2", "be_tp3", "trail1", "trail2"]
for e in EX:
    d[e] = d[e] - d.cost
print("\n== petits gains (M15), 07:00-20:30 UTC, moyenne R par sortie, périodes A / B")
print(d.groupby(["grp", "strat", "per"])[EX].mean().round(3).assign(n=d.groupby(["grp", "strat", "per"]).size()))
print("\n== par année (moyenne R, sortie actuelle)")
print(d.pivot_table(index="y", columns="grp", values="base", aggfunc=["mean", "sum"]).round(2))
print("\n== par heure UTC (sortie actuelle), A / B")
d["h"] = d.t.dt.hour
print(d.pivot_table(index="h", columns=["grp", "per"], values="base", aggfunc="mean").round(3))
print(d.pivot_table(index="h", columns=["grp", "per"], values="base", aggfunc="count"))
print("\n== par sens")
print(d.pivot_table(index=["grp", "sgn"], columns="per", values="base", aggfunc="mean").round(3))
print("\n== brut (avant frais) : moyenne de base+cost")
print((d.base + d.cost).groupby([d.grp, d.per]).mean().round(3), d.cost.groupby(d.grp).mean().round(3))
