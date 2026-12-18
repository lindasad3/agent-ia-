"""Challenge du robot : chaque idée du cerveau actuel (mode actif, note minimale 0, fenêtre ignorée) avec son sens,
son contexte (bougies clôturées) et son résultat sous plusieurs sorties. Frais compris. Rien n'est modifié dans le robot.
usage : gen.py SRC OUT SYM START TFS   (TFS = M15,H1,H4)"""
import glob, sys
import numpy as np, pandas as pd
sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[3]))
import forex_agent.brain.present as present
from forex_agent.analysis.features import features_from_m1
from forex_agent.brain.active import ActiveConfig
from forex_agent.brain.present import PresentBrain, PresentConfig, TF_MINUTES
from forex_agent.strategies.base import FeatureView
from forex_agent.strategies.library import default_strategies
from forex_agent.symbols import get_spec

SRC, OUT, SYM, START, TFS = sys.argv[1], sys.argv[2], sys.argv[3], pd.Timestamp(sys.argv[4], tz="UTC"), sys.argv[5].split(",")
END = pd.Timestamp("2026-11-28", tz="UTC")
present.in_window = lambda s, n, e=False: True
PIPV = {"EURUSD": 10.0, "USDCHF": 11.0, "EURJPY": 6.7, "GBPUSD": 10.0, "AUDUSD": 10.0, "USDCAD": 7.3, "USDJPY": 6.7}
TPS = (1.0, 1.5, 2.0, 3.0, 4.0, 6.0)

parts = [pd.read_parquet(f) for f in sorted(glob.glob(f"{SRC}/{SYM}/*.parquet"))]
d = pd.concat(parts)
d.index = pd.to_datetime(d["time"], unit="s", utc=True).rename("timestamp")
d = d[~d.index.duplicated()].sort_index()[["open", "high", "low", "close", "volume"]].astype(float)
d = d[(d[["open", "high", "low", "close"]] > 0).all(axis=1)]
d = d[(d.index >= START - pd.Timedelta(days=500)) & (d.index <= END)]
sp = get_spec(SYM)
cp = (sp.typical_spread_pips * sp.pip_size + sp.commission_per_lot / sp.contract_size) if SYM.startswith("X") else \
    (sp.typical_spread_pips + sp.commission_per_lot / PIPV.get(SYM, 10.0)) * sp.pip_size
brain = PresentBrain(default_strategies(), PresentConfig(priority_symbols=("XAUUSD",), trade_tfs=("M15", "H1", "H4", "D1")))
brain.active = ActiveConfig(min_score=0.0)
f15 = features_from_m1(d, "M15")
idx15 = f15.index.tz_convert("UTC").tz_localize(None).to_numpy()
H15, L15, C15 = f15["high"].to_numpy(), f15["low"].to_numpy(), f15["close"].to_numpy()
STEP = np.timedelta64(15, "m")

def first(mask):
    k = int(np.argmax(mask)) if mask.size else 0
    return k if mask.size and mask[k] else -1

def outcomes(t, e, R, sgn, tp_r, trail_r, fam):
    """Résultats en R (avant frais). Dans une même bougie, le stop passe avant l'objectif (prudent)."""
    j0 = int(np.searchsorted(idx15, t.tz_localize(None).to_datetime64()))
    lim = {"petit": 1, "moyen": 5, "grand": int(sys.argv[6]) if len(sys.argv) > 6 else 10}[fam]
    if fam == "petit":
        end = (t.normalize() + pd.Timedelta(hours=20, minutes=30)).tz_localize(None).to_datetime64()
        if t.tz_localize(None).to_datetime64() >= end:
            end = (t + pd.Timedelta(hours=4)).tz_localize(None).to_datetime64()
    else:
        end = (t + pd.Timedelta(days=lim)).tz_localize(None).to_datetime64()
    end_long = (t + pd.Timedelta(days=max(30, lim if fam == "grand" else 30))).tz_localize(None).to_datetime64()
    j1 = int(np.searchsorted(idx15, end - STEP, side="right"))
    j2 = int(np.searchsorted(idx15, end_long - STEP, side="right"))
    res = {}
    if j1 <= j0:
        return None
    def seg(a, b):
        h, l, c = H15[a:b], L15[a:b], C15[a:b]
        fav = ((h - e) if sgn > 0 else (e - l)) / R
        adv = ((l - e) if sgn > 0 else (e - h)) / R       # négatif = contre nous
        cl = (c - e) * sgn / R
        return fav, adv, cl
    fav, adv, cl = seg(j0, j1)
    n = len(fav)
    isl = first(adv <= -1.0)
    stop_at = isl if isl >= 0 else n
    res["mfe"] = float(fav[:stop_at].max()) if stop_at > 0 else 0.0
    res["mae"] = float(adv[:stop_at + 1].min()) if n else 0.0
    def fixed(k, be):
        itp = first(fav >= k)
        if be is None:
            if isl >= 0 and (itp < 0 or isl <= itp):
                return -1.0, isl
            if itp >= 0:
                return k, itp
            return float(cl[-1]), n - 1
        ib = first(fav >= be)
        if isl >= 0 and (ib < 0 or isl <= ib):
            return -1.0, isl
        if ib < 0:
            return float(cl[-1]), n - 1
        # après la bougie ib : stop à +0,05 R
        f2, a2 = fav[ib + 1:], adv[ib + 1:]
        if k <= be:
            return k, ib
        ibe, itp2 = first(a2 <= 0.05), first(f2 >= k)
        if ibe >= 0 and (itp2 < 0 or ibe <= itp2):
            return 0.05, ib + 1 + ibe
        if itp2 >= 0:
            return k, ib + 1 + itp2
        return float(cl[-1]), n - 1
    r, ix = fixed(tp_r, 0.5)
    res["base"], res["dur_h"] = r, (ix + 1) * 0.25
    res["raw"] = fixed(tp_r, None)[0]
    for k in TPS:
        for nm, be in ((f"tp{k:g}", None), (f"be_tp{k:g}", 0.5), (f"be1_tp{k:g}", 1.0)):
            r_, ix_ = fixed(k, be)
            res[nm], res["d_" + nm] = r_, (ix_ + 1) * 0.25
    # stop suiveur (chandelier) sans objectif, 30 jours au plus : le stop suit le plus haut des clôtures précédentes
    favL, advL, clL = seg(j0, j2)
    for name, tr in (("trail", trail_r if trail_r > 0 else 1.5), ("trail1", 1.0), ("trail2", 2.0)):
        best = np.maximum.accumulate(np.maximum(clL, 0.0))
        stop = np.concatenate(([-1.0], np.maximum(-1.0, best[:-1] - tr)))
        k = first(advL <= stop)
        res[name] = float(stop[k]) if k >= 0 else float(clL[-1])
        res["d_" + name] = ((k if k >= 0 else len(clL) - 1) + 1) * 0.25
    return res

rows = []
for tf in TFS:
    f = f15 if tf == "M15" else features_from_m1(d, tf)
    F = FeatureView(f)
    cols = {c: f[c].to_numpy() for c in ("adx", "rsi", "atr", "htf1_trend", "htf2_trend", "liquidity") if c in f.columns}
    atr_med = f["atr"].rolling(500, min_periods=100).median().to_numpy()
    for i in range(300, F.n - 1):
        now = (f.index[i] + pd.Timedelta(minutes=TF_MINUTES[tf])).to_pydatetime()
        t = pd.Timestamp(now)
        if t < START or present.in_rollover(now):
            continue
        for o in brain.detect(SYM, tf, F, i, now):
            R = o.risk_dist
            if R <= 0:
                continue
            c_r = cp / R
            sgn = 1 if o.direction == "BUY" else -1
            tp_r = abs(o.tp - o.entry) / R
            r = outcomes(t, o.entry, R, sgn, tp_r, (o.trail or 0.0) / R, o.family)
            if r is None:
                continue
            row = dict(t=t, sym=SYM, tf=tf, fam=o.family, strat=o.strategy, score=o.score, sgn=sgn, entry=o.entry, R=R,
                       tp_r=tp_r, trail_r=(o.trail or 0.0) / R, cost=c_r, regime=o.regime,
                       atr_rel=float(cols["atr"][i] / atr_med[i]) if atr_med[i] and atr_med[i] > 0 else np.nan)
            for c in ("adx", "rsi", "htf1_trend", "htf2_trend", "liquidity"):
                row[c] = float(cols[c][i]) if c in cols else np.nan
            row.update(r)
            rows.append(row)
    print(SYM, tf, len(rows), flush=True)
pd.DataFrame(rows).to_parquet(OUT)
print("fini", SYM, len(rows))
