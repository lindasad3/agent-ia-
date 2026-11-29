"""Opportunity Hunter : chasse et classement des opportunités sur toutes les paires, stratégies et unités de temps.

Différences avec le moteur « une paire à la fois » (DecisionEngine) :
  1. Toutes les opportunités vivantes (paire x unité de temps x stratégie) sont comparées entre elles.
  2. Chaque opportunité reçoit une espérance de gain NET au prix actuel (en R et en devise du compte) :
       EV_now = EV apprise (stratégie@TF, paire, régime ; nette des coûts typiques, rétrécie vers 0)
                - (coût actuel - coût typique) en R        (spread du moment + commission)
                + ajustement de géométrie si le prix a bougé depuis le signal (cibles fixes)
  3. Le timing d'entrée est évalué : ENTRER, ATTENDRE_REPLI (prix étiré / déjà parti), ATTENDRE_CONFIRMATION
     (bougie M5 contraire), ATTENDRE_SPREAD (spread anormal), IGNORER (trop proche du stop).
  4. Les opportunités en attente restent sous surveillance jusqu'au déclenchement ou à l'expiration.
Le Risk Engine reste indépendant : le Hunter ne fait que proposer, dans l'ordre du meilleur potentiel.
"""
from __future__ import annotations

import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

from ..analysis.features import TF_MINUTES
from ..analysis.orderflow import OrderFlowSnapshot
from ..models import Candidate, Signal
from ..strategies.base import FeatureView, Strategy, ok
from ..symbols import SymbolSpec, get_spec

ENTER, WAIT_PULLBACK, WAIT_CONFIRM, WAIT_SPREAD, SKIP = "ENTRER", "ATTENDRE_REPLI", "ATTENDRE_CONFIRMATION", "ATTENDRE_SPREAD", "IGNORER"
FINAL = ("exécutée", "expirée", "en attente de validation")


@dataclass
class HunterConfig:
    min_ev_r: float = 0.05            # espérance nette minimale (R) pour agir
    min_score: float = 60.0
    shrink_k: float = 20.0            # rétrécissement hiérarchique : 0 -> stratégie@TF -> paire -> paire×régime
    min_trades_cell: int = 30
    conflict_margin_r: float = 0.05   # écart d'EV nécessaire pour trancher deux sens opposés sur une paire
    chase_frac: float = 0.25          # mouvement déjà parcouru vers l'objectif au-delà duquel on attend un repli
    stretch_atr: float = 1.2          # écart à l'EMA20 M5 (en ATR M5) au-delà duquel le prix est « étiré »
    spread_wide_mult: float = 1.6     # spread > 1.6 x typique => attendre
    expiry_bars: dict[str, int] = field(default_factory=lambda: {"M5": 6, "M15": 4, "M30": 3, "H1": 3, "H4": 2})
    max_new_per_round: int = 1
    # Une stratégie n'est tradée sur une unité de temps que si elle y gagne globalement après coûts
    # (toutes paires confondues, sur l'historique d'apprentissage). Constat v6/v7 : en M5/M15 le spread et la
    # commission représentent une part trop grande d'un petit stop ; ces unités restent scannées et tradées
    # dès qu'un apprentissage y mesure un avantage net.
    min_pooled_ev_r: float = 0.0
    use_timing: bool = True           # choisi sur la période d'apprentissage (IS), jamais sur l'OOS
    # Profil « machine à opportunités » : sans exigence d'avantage historique, on trade toute opportunité dont le
    # profil de gain est asymétrique (objectif >= min_payoff_rr fois le risque, ou stop suiveur) — petites pertes,
    # gros gains. Mesuré par scripts/profile_study.py ; réservé au compte démo.
    require_edge: bool = True
    min_payoff_rr: float = 0.0
    max_cost_r: float = 0.0           # > 0 : refuse si spread + commission dépassent cette part du risque (ex. 0,10)
    allowed_tfs: tuple[str, ...] = () # vide = toutes les unités scannées


@dataclass
class Opportunity:
    symbol: str
    tf: str
    strategy: str
    direction: str
    entry_ref: float
    sl: float
    tp: float
    trail: float
    base_score: float
    reasons: list[str]
    regime: str
    bar_time: datetime
    detected_at: datetime
    expires_at: datetime
    analysis: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    # évaluation courante
    p: float = 0.0
    ev_hist: float = 0.0
    n_hist: int = 0
    ev_pool: float = 0.0             # espérance de la stratégie sur cette unité de temps, toutes paires (R, coûts inclus)
    n_pool: int = 0
    cost_r_now: float = 0.0
    cost_r_typ: float = 0.0
    rr_ref: float = 0.0
    rr_now: float = 0.0
    ev_now: float = 0.0
    score: float = 0.0
    price_now: float = 0.0
    expected_gain: float = 0.0       # devise du compte, pour le risque standard du compte
    timing: str = ""
    timing_reason: str = ""
    limit_price: float | None = None
    status: str = "détectée"         # détectée | surveillée | sélectionnée | exécutée | en attente de validation | rejetée | expirée
    status_reason: str = ""
    rank: int = 0
    confluences: list[str] = field(default_factory=list)

    @property
    def key(self) -> tuple:
        return (self.symbol, self.tf, self.strategy, self.direction, pd.Timestamp(self.bar_time).isoformat())

    @property
    def sgn(self) -> int:
        return 1 if self.direction == "BUY" else -1

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("bar_time", "detected_at", "expires_at"):
            d[k] = pd.Timestamp(d[k]).isoformat()
        d.pop("analysis", None)
        return d


def m5_context(F: FeatureView | None) -> dict[str, float] | None:
    """Contexte de timing : dernière bougie M5 clôturée (EMA20, ATR, corps de bougie)."""
    if F is None or F.n == 0:
        return None
    i = F.n - 1
    ctx = {"ema20": float(F["ema20"][i]), "atr": float(F["atr"][i]), "open": float(F["open"][i]),
           "close": float(F["close"][i]), "time": pd.Timestamp(F.index[i])}
    return ctx if ok(ctx["ema20"]) and ok(ctx["atr"]) and ctx["atr"] > 0 else None


def _sum_cells(cells) -> dict:
    out = {"n": 0, "wins": 0, "sum_r": 0.0}
    for c in cells:
        out["n"] += c.get("n", 0)
        out["wins"] += c.get("wins", 0)
        out["sum_r"] += c.get("sum_r", 0.0)
    return out


class OpportunityHunter:
    def __init__(self, strategies: list[Strategy], perf: dict | None, config: HunterConfig | None = None,
                 meta: Any = None, legacy_tf: str = "H1", commission_per_lot: float | None = None):
        self.strategies = strategies
        self.perf = perf or {}
        self.cfg = config or HunterConfig()
        self.meta = meta
        self.legacy_tf = legacy_tf
        self.commission = commission_per_lot

    # ------------------------------------------------------------------ statistiques apprises
    def _stats(self, strategy: str, tf: str) -> dict | None:
        for key in [f"{strategy}@{tf}"] + ([strategy] if tf == self.legacy_tf else []):
            if self.perf.get(key):
                return self.perf[key]
        return None

    def cell(self, strategy: str, tf: str, regime: str, symbol: str) -> dict[str, float]:
        """Cellule la plus précise disposant d'assez de trades (compatibilité / affichage)."""
        s = self._stats(strategy, tf)
        if not s:
            return {"n": 0, "wins": 0, "sum_r": 0.0}
        m = self.cfg.min_trades_cell
        for c in (s.get("by_symbol", {}).get(symbol, {}).get(regime), s.get("by_symbol_all", {}).get(symbol)):
            if c and c.get("n", 0) >= m:
                return c
        return s.get("by_regime", {}).get(regime, {"n": 0, "wins": 0, "sum_r": 0.0})

    def estimate(self, strategy: str, tf: str, regime: str, symbol: str, p0: float) -> tuple[float, float, int, float, int]:
        """Espérance et probabilité par rétrécissement hiérarchique (Bayes empirique) :
        0 -> stratégie@TF (toutes paires) -> paire -> paire × régime.
        Une cellule n'est jamais jugée seule : si la stratégie perd globalement sur cette unité de temps
        (ex. coûts trop lourds en M5), une bonne série locale est ramenée vers ce constat — c'est ce qui
        limite la « malédiction du gagnant » quand on choisit la meilleure parmi des centaines de cellules."""
        s = self._stats(strategy, tf)
        if not s:
            return p0, 0.0, 0, 0.0, 0
        k = self.cfg.shrink_k
        allc = s.get("all") or _sum_cells(s.get("by_regime", {}).values())
        levels = [allc, s.get("by_symbol_all", {}).get(symbol), s.get("by_symbol", {}).get(symbol, {}).get(regime)]
        ev, p, n_used = 0.0, p0, 0
        pool = (allc.get("sum_r", 0.0) / (allc.get("n", 0) + k), int(allc.get("n", 0))) if allc else (0.0, 0)
        for c in levels:
            if not c or not c.get("n"):
                continue
            n = c["n"]
            ev = (c.get("sum_r", 0.0) + k * ev) / (n + k)
            p = (c.get("wins", 0) + k * p) / (n + k)
            n_used = int(n)
        return p, ev, n_used, pool[0], pool[1]

    # ------------------------------------------------------------------ détection
    def detect(self, symbol: str, tf: str, F: FeatureView, i: int, now: datetime,
               precomputed: list[Candidate] | None = None) -> list[Opportunity]:
        regime = str(F["regime"][i])
        bar_time = pd.Timestamp(F.index[i]).to_pydatetime()
        close_time = bar_time + timedelta(minutes=TF_MINUTES[tf])
        expires = close_time + timedelta(minutes=TF_MINUTES[tf] * self.cfg.expiry_bars.get(tf, 3))
        cands = precomputed if precomputed is not None else [c for st in self.strategies if st.enabled
                                                             for c in [st.evaluate(F, i)] if c is not None]
        snap = None
        out = []
        for c in cands:
            if snap is None:
                from .decision import DecisionEngine
                snap = DecisionEngine.snapshot(F, i)
            st = next((s for s in self.strategies if s.name == c.strategy), None)
            fit = 1.0 if (st is None or regime in st.regimes) else 0.85
            out.append(Opportunity(symbol, tf, c.strategy, c.direction, float(c.entry), float(c.sl), float(c.tp),
                                   float(c.trail), c.base_score * fit, list(c.reasons), regime, bar_time, now,
                                   expires, analysis=snap))
        return out

    # ------------------------------------------------------------------ évaluation au prix actuel
    def evaluate(self, o: Opportunity, bid: float, ask: float, spec: SymbolSpec, vpu: float,
                 risk_amount: float | None = None, orderflow: OrderFlowSnapshot | None = None,
                 ctx: dict | None = None, features: dict | None = None) -> Opportunity:
        price = ask if o.sgn > 0 else bid
        spread = ask - bid
        o.price_now = price
        risk_ref = abs(o.entry_ref - o.sl)
        o.rr_ref = abs(o.tp - o.entry_ref) / risk_ref if risk_ref > 0 else 0.0
        p0 = 1.0 / (1.0 + max(o.rr_ref, 0.1))
        o.p, o.ev_hist, o.n_hist, o.ev_pool, o.n_pool = self.estimate(o.strategy, o.tf, o.regime, o.symbol, p0)
        if self.meta is not None and features is not None:
            try:
                cand = Candidate(o.strategy, o.direction, o.entry_ref, o.sl, o.tp, o.base_score)
                pm = float(self.meta.predict_proba_one(cand, o.regime, features))
                o.p = 0.5 * o.p + 0.5 * pm
                o.ev_hist = 0.5 * o.ev_hist + 0.5 * (pm * o.rr_ref - (1 - pm))
            except Exception:  # noqa: BLE001
                pass
        risk_now = (price - o.sl) * o.sgn
        reward_now = (o.tp - price) * o.sgn
        if risk_now <= 0 or reward_now <= 0:
            o.ev_now, o.rr_now, o.timing, o.timing_reason = -9.0, 0.0, SKIP, "prix au-delà du stop ou de l'objectif"
            return o
        o.rr_now = reward_now / risk_now
        comm = self.commission if self.commission is not None else spec.commission_per_lot
        comm_price = comm / vpu if vpu > 0 else 0.0
        typ_spread = spec.typical_spread_pips * spec.pip_size
        o.cost_r_now = (spread + comm_price) / risk_now
        o.cost_r_typ = (typ_spread + comm_price) / risk_now
        ev = o.ev_hist - (o.cost_r_now - o.cost_r_typ)
        if o.trail == 0:  # cibles fixes : le déplacement du prix depuis le signal modifie le R/R réel
            # Référence = exécution typique de l'apprentissage (signal + spread typique à l'achat), pour ne pas
            # compter deux fois le spread (déjà dans le coût).
            ref_fill = o.entry_ref + (typ_spread if o.sgn > 0 else 0.0)
            ref_risk = (ref_fill - o.sl) * o.sgn
            rr_fill = (o.tp - ref_fill) * o.sgn / ref_risk if ref_risk > 0 else o.rr_ref
            cur_fill = price if o.sgn > 0 else price  # ask à l'achat, bid à la vente
            cur_rr = (o.tp - cur_fill) * o.sgn / ((cur_fill - o.sl) * o.sgn)
            spread_shift = (spread - typ_spread) if o.sgn > 0 else 0.0  # déjà compté dans le coût
            adj_rr = (o.tp - (cur_fill - spread_shift)) * o.sgn / ((cur_fill - spread_shift - o.sl) * o.sgn)
            ev += float(np.clip(o.p * (adj_rr - rr_fill), -0.5, 0.3)) if cur_rr > 0 else 0.0
        o.ev_now = ev
        risk_amt = risk_amount or 0.0
        o.expected_gain = round(ev * risk_amt, 2) if risk_amt else 0.0
        score = o.base_score + float(np.clip(ev * 25, -15, 15))
        if orderflow is not None:
            if orderflow.dom_imbalance * o.sgn > 0.2:
                score += 5
            if orderflow.delta * o.sgn > 0:
                score += 5
            elif orderflow.delta * o.sgn < 0:
                score -= 8
            if orderflow.absorption == ("bull" if o.sgn > 0 else "bear"):
                score += 6
        o.score = min(score, 99.0)
        o.timing, o.timing_reason, o.limit_price = self.timing(o, price, spread, spec, ctx)
        if not self.cfg.use_timing and o.timing in (WAIT_PULLBACK, WAIT_CONFIRM):
            o.timing, o.timing_reason, o.limit_price = ENTER, "entrée immédiate (attente non retenue par l'apprentissage)", None
        return o

    def timing(self, o: Opportunity, price: float, spread: float, spec: SymbolSpec,
               ctx: dict | None) -> tuple[str, str, float | None]:
        s = o.sgn
        risk_ref = abs(o.entry_ref - o.sl)
        if risk_ref <= 0 or (price - o.sl) * s <= 0.2 * risk_ref:
            return SKIP, "prix trop proche du stop", None
        typ = spec.typical_spread_pips * spec.pip_size
        if typ > 0 and spread > self.cfg.spread_wide_mult * typ:
            return WAIT_SPREAD, f"spread {spec.pips(spread):.1f} pips anormal (typique {spec.typical_spread_pips})", None
        dist_tp = abs(o.tp - o.entry_ref)
        progress = (price - o.entry_ref) * s / dist_tp if dist_tp > 0 else 0.0
        if o.trail == 0 and progress > self.cfg.chase_frac:
            return WAIT_PULLBACK, f"le prix a déjà parcouru {progress:.0%} vers l'objectif : attente d'un retour vers l'entrée", o.entry_ref
        if ctx is not None:
            stretch = (price - ctx["ema20"]) * s / ctx["atr"]
            if stretch > self.cfg.stretch_atr:
                lim = ctx["ema20"] + s * 0.2 * ctx["atr"]
                floor = o.sl + s * 0.3 * risk_ref
                lim = max(lim, floor) if s > 0 else min(lim, floor)
                if (price - lim) * s > 0:
                    return WAIT_PULLBACK, f"prix étiré ({stretch:.1f} ATR M5 de l'EMA20) : ordre au repli", round(lim, spec.digits)
            body = (ctx["close"] - ctx["open"]) * s
            if body < -0.8 * ctx["atr"]:
                return WAIT_CONFIRM, "dernière bougie M5 fortement contraire : attente d'une bougie de confirmation", None
        return ENTER, "conditions d'entrée réunies", None

    def triggered(self, o: Opportunity, price: float, ctx: dict | None) -> bool:
        """Une opportunité en attente devient exécutable ?"""
        if o.timing == WAIT_PULLBACK and o.limit_price is not None:
            return (price - o.limit_price) * o.sgn <= 0
        if o.timing == WAIT_CONFIRM and ctx is not None:
            return (ctx["close"] - ctx["open"]) * o.sgn > 0 and ctx["time"] > pd.Timestamp(o.detected_at) - pd.Timedelta(minutes=5)
        return o.timing == ENTER

    # ------------------------------------------------------------------ classement global
    def rank(self, opps: list[Opportunity]) -> list[Opportunity]:
        for o in opps:  # chaque tour repart de zéro : un rejet (conflit, risque) peut être levé si le contexte change
            if o.status not in FINAL:
                o.status, o.status_reason = "surveillée", ""
        live = [o for o in opps if o.timing != SKIP and o.status not in FINAL]
        # confluences multi-stratégies / multi-unités de temps sur une même paire et un même sens
        for o in live:
            same = [f"{x.strategy}@{x.tf}" for x in live if x is not o and x.symbol == o.symbol and x.direction == o.direction]
            o.confluences = same
            o.score = min(99.0, o.score + 5 * min(len(set(same)), 3))
        # conflits : sens opposés sur une même paire
        best_by = {}
        for o in live:
            k = (o.symbol, o.direction)
            if k not in best_by or o.ev_now > best_by[k].ev_now:
                best_by[k] = o
        for o in live:
            other = best_by.get((o.symbol, "SELL" if o.direction == "BUY" else "BUY"))
            if other is not None and abs(other.ev_now - best_by[(o.symbol, o.direction)].ev_now) < self.cfg.conflict_margin_r:
                o.status, o.status_reason = "rejetée", f"conflit de sens sur {o.symbol} sans écart d'espérance suffisant"
            elif other is not None and other.ev_now > o.ev_now:
                o.status, o.status_reason = "rejetée", f"opportunité inverse plus forte sur {o.symbol}"
        # les opportunités réellement tradables d'abord, puis par espérance nette au prix actuel
        ranked = sorted(live, key=lambda o: (o.status != "rejetée", self.pool_ok(o), o.ev_now, o.score), reverse=True)
        for o in opps:
            o.rank = 0
            if o.timing == SKIP and o.status not in FINAL:
                o.status_reason = o.timing_reason
        for r, o in enumerate(ranked, 1):
            o.rank = r
        return ranked

    def pool_ok_key(self, strategy: str, tf: str) -> bool:
        """Cette stratégie est-elle autorisée à trader sur cette unité de temps (même règle que pool_ok) ?"""
        s = self._stats(strategy, tf)
        if not s:
            return False
        a = s.get("all") or _sum_cells(s.get("by_regime", {}).values())
        n = int(a.get("n", 0))
        return n >= self.cfg.min_trades_cell and a.get("sum_r", 0.0) / (n + self.cfg.shrink_k) > self.cfg.min_pooled_ev_r

    def tradable(self, tfs: list[str]) -> list[str]:
        return sorted(f"{st.name}@{tf}" for st in self.strategies if st.enabled for tf in tfs if self.pool_ok_key(st.name, tf))

    def pool_ok(self, o: Opportunity) -> bool:
        """La stratégie gagne-t-elle globalement sur cette unité de temps après coûts (toutes paires), avec assez de trades ?"""
        return o.n_pool >= self.cfg.min_trades_cell and o.ev_pool > self.cfg.min_pooled_ev_r

    def eligible(self, o: Opportunity) -> tuple[bool, str]:
        if o.status == "rejetée":
            return False, o.status_reason
        if self.cfg.allowed_tfs and o.tf not in self.cfg.allowed_tfs:
            return False, f"unité {o.tf} non tradée dans ce profil ({'/'.join(self.cfg.allowed_tfs)})"
        if self.cfg.max_cost_r > 0 and o.cost_r_now > self.cfg.max_cost_r:
            return False, f"frais {100 * o.cost_r_now:.0f} % du risque > {100 * self.cfg.max_cost_r:.0f} %"
        if self.cfg.min_payoff_rr > 0 and o.trail <= 0 and o.rr_now < self.cfg.min_payoff_rr:
            return False, f"gain potentiel {o.rr_now:.1f}R < {self.cfg.min_payoff_rr:.1f}R (profil asymétrique exigé)"
        if not self.cfg.require_edge:
            if o.score < self.cfg.min_score:
                return False, f"score {o.score:.0f} < {self.cfg.min_score:.0f}"
            return True, ""
        if o.n_pool == 0:
            return False, f"aucun historique pour {o.strategy} en {o.tf} — surveillée seulement"
        if o.n_pool < self.cfg.min_trades_cell:
            return False, (f"historique insuffisant pour {o.strategy} en {o.tf} ({o.n_pool} trades < {self.cfg.min_trades_cell}) "
                           "— surveillée seulement")
        if not self.pool_ok(o):
            return False, (f"{o.strategy} perd en {o.tf} après coûts sur l'historique ({o.ev_pool:+.2f}R sur {o.n_pool} trades) "
                           "— surveillée seulement")
        if o.ev_now < self.cfg.min_ev_r:
            return False, f"espérance nette {o.ev_now:+.2f}R < {self.cfg.min_ev_r:+.2f}R" + (" (aucun historique)" if o.n_hist == 0 else "")
        if o.score < self.cfg.min_score:
            return False, f"score {o.score:.0f} < {self.cfg.min_score:.0f}"
        return True, ""

    # ------------------------------------------------------------------ conversion en signal
    def to_signal(self, o: Opportunity, n_total: int, n_pairs: int, tfs: list[str], now: datetime,
                  valid_minutes: int = 30) -> Signal:
        dg = get_spec(o.symbol).digits
        txt = (f"Opportunity Hunter : classée n°{o.rank} sur {n_total} opportunité(s) vivante(s) "
               f"({n_pairs} paires × {'/'.join(tfs)} × {len(self.strategies)} stratégies analysées). "
               f"{o.symbol} {o.direction} — {o.strategy} en {o.tf}, régime {o.regime}. " + " ; ".join(o.reasons) +
               f". Espérance nette au prix actuel {o.ev_now:+.2f}R (apprise {o.ev_hist:+.2f}R sur {o.n_hist} trades, "
               f"coût actuel {o.cost_r_now:.2f}R vs typique {o.cost_r_typ:.2f}R), probabilité {o.p:.0%}, "
               f"R/R {o.rr_now:.2f}. Timing : {o.timing_reason}."
               + (f" Confluences : {', '.join(o.confluences)}." if o.confluences else ""))
        return Signal(symbol=o.symbol, timeframe=o.tf, direction=o.direction, strategy=o.strategy,
                      entry=round(o.price_now, dg), sl=round(o.sl, dg), tp=round(o.tp, dg), score=round(o.score, 1),
                      probability=round(o.p, 3), rr=round(o.rr_now, 2), ev_r=round(o.ev_now, 3), regime=o.regime,
                      reasons=o.reasons, explanation=txt, confluences=o.confluences,
                      analysis={**o.analysis, "hunter": {"rank": o.rank, "n_total": n_total, "ev_hist": o.ev_hist,
                                                         "cost_r_now": o.cost_r_now, "timing": o.timing}},
                      created_at=now, valid_minutes=valid_minutes, trail=o.trail)
