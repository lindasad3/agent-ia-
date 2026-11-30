"""Opportunity Hunter : chasse, évaluation et décision sur toutes les paires, stratégies et unités de temps.

1. Détection : à chaque clôture de bougie (M5/M15/H1/H4), toutes les stratégies sont évaluées sur toutes les paires.
2. Évaluation au prix actuel : espérance du bras stratégie@unité de temps = historique (point de départ plafonné)
   + résultats réels récents (apprentissage en ligne, brain/bandit.py), corrigée du coût du moment
   (spread + commission en R) et du chemin déjà parcouru par le prix.
3. Décision :
   * adaptatif : tirage de Thompson — exploite ce qui marche, teste ce qui est incertain, délaisse ce qui perd ;
   * prudent : n'exploite que les bras dont la confiance P(espérance > 0) dépasse un seuil.
   Taille demandée proportionnelle à la confiance ; le Risk Engine, indépendant, plafonne et peut tout refuser.
4. Garde-fous du présent : frais trop lourds par rapport au stop, spread anormal, prix trop proche du stop,
   sens opposés sur une même paire.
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
from .bandit import LiveLearner, draw_z, p_positive, posterior

ENTER, WAIT_PULLBACK, WAIT_CONFIRM, WAIT_SPREAD, SKIP = "ENTRER", "ATTENDRE_REPLI", "ATTENDRE_CONFIRMATION", "ATTENDRE_SPREAD", "IGNORER"
FINAL = ("exécutée", "expirée", "en attente de validation")


@dataclass
class HunterConfig:
    mode: str = "adaptive"            # adaptive : exploite + teste (Thompson) · prudent : exploite seulement
    # point de départ historique (prior) et apprentissage en direct
    shrink_k: float = 20.0            # rétrécissement de la stratégie@TF (toutes paires) vers 0
    shrink_k_local: float = 100.0     # une paire / un régime ne s'écarte de la moyenne de la stratégie que sur preuve forte
    prior_cap_n: float = 50.0         # poids maximal de l'historique, en équivalent-trades réels
    unknown_prior_mu: float = -0.05   # bras sans historique : légèrement négatif (les frais existent)
    unknown_prior_n: float = 5.0
    sigma_r: float = 1.2              # dispersion d'un trade, en R
    half_life_days: float = 60.0      # les résultats réels récents comptent plus
    min_confidence: float = 0.6       # mode prudent : P(espérance > 0) minimale
    risk_floor: float = 0.15          # taille minimale (fraction du risque max par trade) d'un test
    # garde-fous du présent
    max_cost_r: float = 0.10          # spread + commission au plus 10 % du risque du trade
    spread_wide_mult: float = 1.6     # spread > 1,6 x typique : attendre
    conflict_margin_r: float = 0.05   # écart d'espérance pour trancher deux sens opposés sur une paire
    max_new_per_round: int = 3
    # instruments prioritaires (ex. or, NASDAQ) : classés en premier, exploités et testés ; les autres (devises)
    # ne sont joués que sur opportunité claire (confiance >= secondary_min_confidence), sans test
    priority_symbols: tuple[str, ...] = ()
    secondary_min_confidence: float = 0.5
    expiry_bars: dict[str, int] = field(default_factory=lambda: {"M5": 6, "M15": 4, "M30": 3, "H1": 3, "H4": 2, "D1": 1})
    # entrée immédiate : seulement près du niveau du signal et pendant la bougie qui suit (comme les backtests).
    # Leçon du 30/11/2026 : réévaluées toutes les 20 s, les opportunités dont le prix filait vers le stop
    # paraissaient « meilleures » (R/R amélioré) et étaient prises au pire moment.
    max_entry_drift_r: float = 0.25   # écart maximal au prix du signal, en R (vers le stop comme vers l'objectif)
    entry_window_bars: int = 1        # au-delà, le signal est périmé
    trade_tfs: tuple[str, ...] = ()   # unités tradées (vide = toutes les scannées) ; les autres sont observées
    # timing (désactivé : l'attente d'un repli ou d'une confirmation dégradait les résultats mesurés)
    use_timing: bool = False
    chase_frac: float = 0.25
    stretch_atr: float = 1.2
    min_trades_cell: int = 30         # affichage des cellules historiques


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
    p: float = 0.0                   # probabilité de gain (historique)
    ev_hist: float = 0.0             # espérance historique de la cellule (prior), en R
    n_hist: int = 0
    n_live: int = 0                  # trades réels de ce bras (stratégie@TF)
    live_mean_r: float | None = None
    mu_post: float = 0.0             # espérance a posteriori (historique + réel)
    sd_post: float = 0.0
    p_edge: float = 0.0              # confiance : P(espérance nette > 0) de cette opportunité
    arm_conf: float = 0.0            # confiance de la stratégie@TF toutes paires (historique + réel)
    theta: float = 0.0               # tirage de Thompson
    decision: str = ""               # exploiter | tester | écartée
    risk_frac: float = 0.0           # fraction du risque max par trade demandée au Risk Engine
    cost_r_now: float = 0.0
    cost_r_typ: float = 0.0
    rr_ref: float = 0.0
    rr_now: float = 0.0
    ev_now: float = 0.0
    score: float = 0.0
    price_now: float = 0.0
    expected_gain: float = 0.0       # devise du compte, pour le risque demandé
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
        self.learner = LiveLearner(self.cfg.half_life_days)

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

    def estimate(self, strategy: str, tf: str, regime: str, symbol: str, p0: float) -> tuple[float, float, int]:
        """Point de départ historique par rétrécissement hiérarchique : stratégie@TF -> paire -> paire × régime.
        Une bonne série locale est ramenée vers le constat global (limite la « malédiction du gagnant »)."""
        s = self._stats(strategy, tf)
        if not s:
            return p0, 0.0, 0
        allc = s.get("all") or _sum_cells(s.get("by_regime", {}).values())
        levels = [(allc, self.cfg.shrink_k), (s.get("by_symbol_all", {}).get(symbol), self.cfg.shrink_k_local),
                  (s.get("by_symbol", {}).get(symbol, {}).get(regime), self.cfg.shrink_k_local)]
        ev, p = 0.0, p0
        for c, k in levels:
            if not c or not c.get("n"):
                continue
            n = c["n"]
            ev = (c.get("sum_r", 0.0) + k * ev) / (n + k)
            p = (c.get("wins", 0) + k * p) / (n + k)
        return p, ev, int(allc.get("n", 0))  # poids du point de départ = preuve accumulée par la stratégie@TF

    def belief(self, strategy: str, tf: str, mu0: float, n0: float, now: datetime) -> tuple[float, float, int, float | None]:
        """Croyance a posteriori : historique plafonné + trades réels récents du bras stratégie@TF."""
        c = self.cfg
        if n0 > 0:
            n0 = min(float(n0), c.prior_cap_n)
        else:
            mu0, n0 = c.unknown_prior_mu, c.unknown_prior_n
        n_live, sum_live, k = self.learner.stats(f"{strategy}@{tf}", now)
        mu, sd = posterior(mu0, n0, n_live, sum_live, c.sigma_r)
        return mu, sd, k, (sum_live / n_live if n_live else None)

    def arm_confidence(self, strategy: str, tf: str, now: datetime) -> float:
        """P(espérance > 0) de la stratégie@TF toutes paires : historique global plafonné + trades réels."""
        s = self._stats(strategy, tf)
        a = (s.get("all") or _sum_cells(s.get("by_regime", {}).values())) if s else {"n": 0, "sum_r": 0.0}
        n = int(a.get("n", 0))
        mu0 = a.get("sum_r", 0.0) / (n + self.cfg.shrink_k) if n else 0.0
        mu, sd, _, _ = self.belief(strategy, tf, mu0, n, now)
        return p_positive(mu, sd)

    def arms(self, tfs: list[str], now: datetime | None = None) -> list[dict[str, Any]]:
        """État de l'apprentissage par bras (affichage) : historique, réel, confiance, probabilité d'être joué."""
        now = now or datetime.now(timezone.utc)
        out = []
        for st in self.strategies:
            if not st.enabled:
                continue
            for tf in tfs:
                s = self._stats(st.name, tf)
                a = (s.get("all") or _sum_cells(s.get("by_regime", {}).values())) if s else {"n": 0, "sum_r": 0.0}
                n_h = int(a.get("n", 0))
                mu0 = a.get("sum_r", 0.0) / (n_h + self.cfg.shrink_k) if n_h else 0.0
                mu, sd, k, live = self.belief(st.name, tf, mu0, n_h, now)
                conf = p_positive(mu, sd)
                trade_p = conf if self.cfg.mode == "adaptive" else (1.0 if conf >= 0.5 else 0.0)
                out.append({"arm": f"{st.name}@{tf}", "strategy": st.name, "tf": tf, "hist_n": n_h,
                            "hist_mean_r": round(mu0, 3), "live_trades": k, "live_mean_r": None if live is None else round(live, 3),
                            "mu": round(mu, 3), "sd": round(sd, 3), "confidence": round(conf, 3),
                            "play_prob": round(trade_p, 3),
                            "status": ("exploitée" if conf >= 0.5 else "testée" if trade_p >= 0.1 else "rare") if trade_p > 0
                            else "en veille"})
        return sorted(out, key=lambda x: -x["confidence"])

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
                 ctx: dict | None = None, features: dict | None = None, now: datetime | None = None) -> Opportunity:
        price = ask if o.sgn > 0 else bid
        spread = ask - bid
        o.price_now = price
        risk_ref = abs(o.entry_ref - o.sl)
        o.rr_ref = abs(o.tp - o.entry_ref) / risk_ref if risk_ref > 0 else 0.0
        p0 = 1.0 / (1.0 + max(o.rr_ref, 0.1))
        o.p, o.ev_hist, o.n_hist = self.estimate(o.strategy, o.tf, o.regime, o.symbol, p0)
        if self.meta is not None and features is not None:
            try:
                cand = Candidate(o.strategy, o.direction, o.entry_ref, o.sl, o.tp, o.base_score)
                pm = float(self.meta.predict_proba_one(cand, o.regime, features))
                o.p = 0.5 * o.p + 0.5 * pm
                o.ev_hist = 0.5 * o.ev_hist + 0.5 * (pm * o.rr_ref - (1 - pm))
            except Exception:  # noqa: BLE001
                pass
        now = now or datetime.now(timezone.utc)
        o.mu_post, o.sd_post, o.n_live, o.live_mean_r = self.belief(o.strategy, o.tf, o.ev_hist, o.n_hist, now)
        o.arm_conf = self.arm_confidence(o.strategy, o.tf, now)
        risk_now = (price - o.sl) * o.sgn
        reward_now = (o.tp - price) * o.sgn
        if risk_now <= 0 or reward_now <= 0:
            o.ev_now, o.rr_now, o.timing, o.timing_reason = -9.0, 0.0, SKIP, "prix au-delà du stop ou de l'objectif"
            o.decision, o.risk_frac, o.p_edge = "écartée", 0.0, 0.0
            return o
        o.rr_now = reward_now / risk_now
        comm = self.commission if self.commission is not None else spec.commission_per_lot
        comm_price = comm / vpu if vpu > 0 else 0.0
        typ_spread = spec.typical_spread_pips * spec.pip_size
        o.cost_r_now = (spread + comm_price) / risk_now
        o.cost_r_typ = (typ_spread + comm_price) / risk_now
        # espérance a posteriori, pénalisée si le spread du moment est plus cher que d'habitude (jamais de bonus :
        # rapporté à un stop plus proche, un « bonus » favoriserait encore les prix qui filent vers le stop)
        ev = o.mu_post - max(0.0, o.cost_r_now - o.cost_r_typ)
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
            # jamais de bonus : un prix qui file vers le stop n'améliore pas l'opportunité (signal qui échoue)
            ev += float(np.clip(o.p * (adj_rr - rr_fill), -0.5, 0.0)) if cur_rr > 0 else 0.0
        o.ev_now = ev
        o.p_edge = p_positive(ev, o.sd_post)
        o.theta = ev + draw_z(o.id) * o.sd_post  # tirage fixe par opportunité : pas de « clignotement »
        c = self.cfg
        # prudent : la stratégie doit gagner globalement (historique + réel) ET l'opportunité être sûre
        secondary = bool(c.priority_symbols) and o.symbol not in c.priority_symbols
        if c.mode == "adaptive":
            take = o.p_edge >= c.secondary_min_confidence if secondary else o.theta > 0
        else:
            take = o.p_edge >= c.min_confidence and o.arm_conf >= 0.5
        o.decision = ("exploiter" if o.p_edge >= 0.5 else "tester") if take else "écartée"
        o.risk_frac = float(np.clip(1.25 * o.p_edge, c.risk_floor, 1.0)) if take else 0.0
        risk_amt = (risk_amount or 0.0) * (o.risk_frac or 1.0)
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
        if not self.cfg.use_timing and o.timing != SKIP:
            risk_ref = abs(o.entry_ref - o.sl)
            drift = (price - o.entry_ref) * o.sgn / risk_ref if risk_ref > 0 else 0.0
            age = (now - (pd.Timestamp(o.bar_time).to_pydatetime() + timedelta(minutes=TF_MINUTES[o.tf]))).total_seconds()
            if drift < -c.max_entry_drift_r:
                o.timing, o.timing_reason = SKIP, f"le prix va déjà vers le stop ({drift:+.2f} R depuis le signal) : signal qui échoue"
            elif drift > c.max_entry_drift_r:
                o.timing, o.timing_reason = SKIP, f"le prix est déjà parti vers l'objectif ({drift:+.2f} R) : trop tard"
            elif age > c.entry_window_bars * TF_MINUTES[o.tf] * 60:
                o.timing, o.timing_reason = SKIP, "signal périmé (plus d'une bougie depuis sa clôture)"
            elif o.timing in (WAIT_PULLBACK, WAIT_CONFIRM):
                o.timing, o.timing_reason, o.limit_price = ENTER, "entrée immédiate", None
            if o.timing == SKIP:
                o.decision, o.risk_frac = "écartée", 0.0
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
        # décidées d'abord, puis par tirage (adaptatif) ou confiance (prudent)
        key = (lambda o: o.theta) if self.cfg.mode == "adaptive" else (lambda o: o.p_edge)
        prio = set(self.cfg.priority_symbols)
        ranked = sorted(live, key=lambda o: (o.status != "rejetée", o.decision != "écartée", o.symbol in prio, key(o), o.score),
                        reverse=True)
        for o in opps:
            o.rank = 0
            if o.timing == SKIP and o.status not in FINAL:
                o.status_reason = o.timing_reason
        for r, o in enumerate(ranked, 1):
            o.rank = r
        return ranked

    def eligible(self, o: Opportunity) -> tuple[bool, str]:
        if o.status == "rejetée":
            return False, o.status_reason
        c = self.cfg
        if c.trade_tfs and o.tf not in c.trade_tfs:
            return False, f"{o.tf} observée seulement (frais trop lourds pour un avantage nul, dans les deux sens)"
        if c.max_cost_r > 0 and o.cost_r_now > c.max_cost_r:
            return False, f"frais {100 * o.cost_r_now:.0f} % du risque > {100 * c.max_cost_r:.0f} % (stop trop serré pour le spread)"
        if o.decision == "écartée":
            live = f", {o.n_live} trades réels" if o.n_live else ""
            if c.mode == "adaptive" and c.priority_symbols and o.symbol not in c.priority_symbols:
                return False, (f"instrument secondaire : opportunité pas assez claire (confiance {o.p_edge:.0%} < "
                               f"{c.secondary_min_confidence:.0%}, espérance {o.ev_now:+.2f} R{live})")
            if c.mode == "adaptive":
                return False, f"non retenue à ce tirage : confiance {o.p_edge:.0%}, espérance {o.ev_now:+.2f} R{live}"
            if o.arm_conf < 0.5:
                return False, (f"confiance : {o.strategy} en {o.tf} pas encore gagnante toutes paires "
                               f"({o.arm_conf:.0%}{live})")
            return False, f"confiance {o.p_edge:.0%} < {c.min_confidence:.0%} (espérance {o.ev_now:+.2f} R{live})"
        return True, ""

    # ------------------------------------------------------------------ conversion en signal
    def to_signal(self, o: Opportunity, n_total: int, n_pairs: int, tfs: list[str], now: datetime,
                  valid_minutes: int = 30) -> Signal:
        dg = get_spec(o.symbol).digits
        live = (f", {o.n_live} trades réels à {o.live_mean_r:+.2f} R" if o.n_live and o.live_mean_r is not None
                else ", aucun trade réel encore")
        txt = (f"Opportunity Hunter : classée n°{o.rank} sur {n_total} opportunité(s) vivante(s) "
               f"({n_pairs} paires × {'/'.join(tfs)} × {len(self.strategies)} stratégies analysées). "
               f"{o.symbol} {o.direction} — {o.strategy} en {o.tf}, régime {o.regime}. " + " ; ".join(o.reasons) +
               f". Décision : {o.decision.upper()} — confiance {o.p_edge:.0%}, espérance {o.ev_now:+.2f} R "
               f"(historique {o.ev_hist:+.2f} R sur {o.n_hist} trades{live}), coût {o.cost_r_now:.2f} R, "
               f"R/R {o.rr_now:.2f}, taille {o.risk_frac:.0%} du risque max."
               + (f" Confluences : {', '.join(o.confluences)}." if o.confluences else ""))
        return Signal(symbol=o.symbol, timeframe=o.tf, direction=o.direction, strategy=o.strategy,
                      entry=round(o.price_now, dg), sl=round(o.sl, dg), tp=round(o.tp, dg), score=round(o.score, 1),
                      probability=round(o.p, 3), rr=round(o.rr_now, 2), ev_r=round(o.ev_now, 3), regime=o.regime,
                      reasons=o.reasons, explanation=txt, confluences=o.confluences,
                      analysis={**o.analysis, "hunter": {"rank": o.rank, "n_total": n_total, "ev_hist": o.ev_hist,
                                                         "decision": o.decision, "confidence": o.p_edge,
                                                         "n_live": o.n_live, "cost_r_now": o.cost_r_now}},
                      created_at=now, valid_minutes=valid_minutes, trail=o.trail, risk_scale=o.risk_frac or 1.0)
