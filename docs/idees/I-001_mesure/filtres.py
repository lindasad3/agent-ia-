"""Filtres simples, fixés avant de regarder : gardé seulement si la moyenne monte dans LES DEUX périodes (A 2010-18, B 2019-26)."""
import glob, sys
import pandas as pd, numpy as np
pd.set_option("display.width", 250); pd.set_option("display.max_rows", 300); pd.set_option("display.max_columns", 40)
d = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(sys.argv[1] + "/h_*.parquet"))])
d["t"] = pd.to_datetime(d["t"], utc=True); d["y"] = d.t.dt.year
d = d[d.cost <= 0.10].copy()
d["net"] = d.base - d.cost
d["grp"] = np.where(d.sym.str.startswith("X"), d.sym, "devises")
d["per"] = np.where(d.y <= 2018, "A", "B")
d["h"] = d.t.dt.hour
F = {
    "tout": lambda x: x.net == x.net,
    "achat seulement": lambda x: x.sgn > 0,
    "vente seulement": lambda x: x.sgn < 0,
    "contexte intermédiaire aligné": lambda x: x.htf1_trend == x.sgn,
    "contexte interm. NON aligné": lambda x: x.htf1_trend != x.sgn,
    "ADX >= 25": lambda x: x.adx >= 25,
    "ADX < 25": lambda x: x.adx < 25,
    "volatilité haute (ATR > médiane)": lambda x: x.atr_rel > 1.0,
    "volatilité basse": lambda x: x.atr_rel <= 1.0,
    "heures Londres+NY (7-20 UTC)": lambda x: (x.h >= 7) & (x.h <= 20),
    "nuit/Asie": lambda x: (x.h < 7) | (x.h > 20),
    "RSI pas extrême (30-70)": lambda x: (x.rsi >= 30) & (x.rsi <= 70),
    "stop serré (frais <= 3 %)": lambda x: x.cost <= 0.03,
}
for (g, tf, fam), x in d[d.fam == "grand"].groupby(["grp", "tf", "fam"]):
    rows = []
    for name, f in F.items():
        s = x[f(x)]
        a, b = s[s.per == "A"].net, s[s.per == "B"].net
        rows.append((name, len(a), round(a.mean(), 3) if len(a) else np.nan, len(b), round(b.mean(), 3) if len(b) else np.nan))
    print(f"\n--- {g} {tf} {fam}")
    print(pd.DataFrame(rows, columns=["filtre", "nA", "moyA", "nB", "moyB"]).to_string(index=False))
