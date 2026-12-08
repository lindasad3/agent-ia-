"""Cerveau « présent » : décide avec ce que le marché montre maintenant, pas avec l'historique.

À chaque bougie clôturée (M15/H1/H4), les stratégies proposent des idées complètes (sens, entrée, SL, TP).
Chaque idée est classée dans une famille d'intention :
  * petit  — petits gains (objectif 1 R) : or pendant Londres+New York, NASDAQ à l'ouverture américaine ;
  * moyen  — gains moyens (objectif 2 R) : repli de tendance et momentum en H1/H4 ;
  * grand  — gros gains (objectif 3 R puis stop suiveur) : cassures de tendance.
Puis le présent tranche : frais, spread, prix déjà parti, fenêtre horaire, fondamental simple (dollar, humeur),
discipline (leçon du dernier trade), une position par instrument, pas d'empilement de devise.
Mode actif (brain/active.py) : jusqu'à 3 positions par instrument (familles différentes, même sens), mises plus petites.
Le Risk Engine, indépendant, garde le dernier mot.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta

from ..analysis.macro import MacroView
from .active import ActiveConfig
from ..models import Candidate, Signal
from ..strategies.base import FeatureView, Strategy
from ..symbols import SymbolSpec, fx_market_open

TF_MINUTES = {"M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
FINAL = ("exécutée", "écartée", "expirée", "échec")

FAMILIES = {
    "petit": {"label": "Petit gain", "tp_r": 1.0, "quota": 2, "risk_frac": 0.6},
    "moyen": {"label": "Gain moyen", "tp_r": 2.0, "quota": 2, "risk_frac": 1.0},
    "grand": {"label": "Gros gain", "tp_r": 3.0, "quota": 1, "risk_frac": 1.0},
}

# Fenêtres horaires UTC des « petits gains » (hiver ; l'été, tout glisse d'une heure, les sessions aussi)
WINDOWS = {
    "XAUUSD": (time(7, 0), time(16, 30)),    # Londres + New York (≈ 8 h → 17 h 30 Paris)
    "NAS100": (time(14, 30), time(16, 30)),  # ouverture américaine (≈ 15 h 30 → 17 h 30 Paris)
}
ROLLOVER = (time(21, 55), time(23, 5))       # changement de jour : spreads énormes, aucune entrée


def in_window(sym: str, now: datetime) -> bool:
    w = WINDOWS.get(sym)
    return bool(w and w[0] <= now.time() <= w[1])


def in_rollover(now: datetime) -> bool:
    return ROLLOVER[0] <= now.time() <= ROLLOVER[1]


def family_of(strategy: str, tf: str, trail: float) -> str:
    if strategy == "session_breakout":
        return "petit"
    if trail > 0 or strategy in ("trend_trail", "trend_breakout"):
        return "grand"
    if tf == "M15":
        return "petit"
    return "moyen"


@dataclass
class PresentConfig:
    trade_tfs: tuple[str, ...] = ("M15", "H1", "H4")
    priority_symbols: tuple[str, ...] = ("XAUUSD", "NAS100")   # ordre d'analyse seulement, plus de priorité au classement
    min_score: float = 55.0
    expiry_bars: float = 2.0            # une idée vit 2 bougies, après elle est périmée
    max_cost_r: float = 0.10            # frais (spread + commission) <= 10 % du risque
    spread_wide_mult: float = 1.6       # spread anormal : > 1,6 x le spread habituel -> on attend
    max_entry_drift_r: float = 0.25     # prix déjà parti de plus de 0,25 R vers l'objectif -> trop tard
    max_adverse_r: float = 0.5          # prix parti de 0,5 R vers le stop -> signal qui échoue
    macro_veto: float = -0.6            # petit gain fortement à contre-courant du fondamental -> écarté
    max_new_per_round: int = 2
    max_same_currency: int = 2          # au plus 2 positions qui parient sur la même devise


@dataclass
class Opportunity:
    symbol: str
    tf: str
    strategy: str
    direction: str
    entry: float
    sl: float
    tp: float
    score: float
    reasons: list[str]
    regime: str
    family: str
    trail: float
    bar_time: datetime
    detected_at: datetime
    expires_at: datetime
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:10])
    # état vivant (mis à jour à chaque évaluation)
    status: str = "nouvelle"            # nouvelle | prête | bloquée | exécutée | écartée | expirée | échec
    status_reason: str = ""
    cost_r: float = 0.0
    drift_r: float = 0.0
    spread_now: float = 0.0
    tilt: float = 0.0
    tilt_reason: str = ""
    rank: int = 0

    @property
    def key(self) -> tuple:
        return (self.symbol, self.tf, self.strategy, self.direction, self.bar_time)

    @property
    def risk_dist(self) -> float:
        return abs(self.entry - self.sl)

    @property
    def rr(self) -> float:
        return abs(self.tp - self.entry) / self.risk_dist if self.risk_dist > 0 else 0.0

    def to_dict(self) -> dict:
        return {"id": self.id, "symbol": self.symbol, "tf": self.tf, "strategy": self.strategy,
                "direction": self.direction, "family": self.family, "family_label": FAMILIES[self.family]["label"],
                "entry": self.entry, "sl": self.sl, "tp": self.tp, "score": round(self.score, 0),
                "rr": round(self.rr, 2), "status": self.status, "reason": self.status_reason,
                "cost_r": round(self.cost_r, 3), "drift_r": round(self.drift_r, 2), "rank": self.rank,
                "tilt": round(self.tilt, 2), "tilt_reason": self.tilt_reason, "reasons": self.reasons[:5],
                "bar_time": self.bar_time.isoformat(), "detected_at": self.detected_at.isoformat()}


class PresentBrain:
    def __init__(self, strategies: list[Strategy], cfg: PresentConfig | None = None):
        self.strategies = [s for s in strategies if s.enabled]
        self.cfg = cfg or PresentConfig()
        self.active: ActiveConfig | None = None   # réglages du mode actif quand il est en marche (posé par la boucle)

    # ---------- détection (à chaque bougie clôturée) ----------
    def detect(self, symbol: str, tf: str, F: FeatureView, i: int, now: datetime) -> list[Opportunity]:
        cfg = self.cfg
        if tf not in cfg.trade_tfs:
            return []
        out: list[Opportunity] = []
        bar_time = F.index[i].to_pydatetime() if hasattr(F.index[i], "to_pydatetime") else F.index[i]
        expiry = timedelta(minutes=cfg.expiry_bars * TF_MINUTES.get(tf, 60))
        regime = str(F["regime"][i]) if "regime" in F else ""
        for st in self.strategies:
            # M15 = petits gains : seulement les instruments qui ont une fenêtre de session (or, NASDAQ) ;
            # sur les devises, spread + commission mangent un petit gain (testé : 49 % des idées refusées pour frais)
            if tf == "M15" and not in_window(symbol, now):
                continue
            if st.name == "session_breakout" and tf != "M15":
                continue
            if tf == "M15" and st.name in ("trend_trail", "trend_breakout"):
                continue  # les cassures longues se jouent en H1/H4
            try:
                c: Candidate | None = st.evaluate(F, i)
            except Exception:  # noqa: BLE001 - une stratégie en panne ne bloque pas les autres
                continue
            if c is None or c.base_score < cfg.min_score:
                continue
            fam = family_of(c.strategy, tf, c.trail)
            tp = self._family_tp(c, fam)
            out.append(Opportunity(symbol, tf, c.strategy, c.direction, c.entry, c.sl, tp, c.base_score,
                                   list(c.reasons), regime, fam, c.trail, bar_time, now, now + expiry))
        return out

    @staticmethod
    def _family_tp(c: Candidate, family: str) -> float:
        """L'objectif suit la famille : 1 R / 2 R / 3 R. Jamais plus loin que ce que propose la stratégie."""
        cap = FAMILIES[family]["tp_r"]
        risk = c.risk
        if risk <= 0:
            return c.tp
        tp_cap = c.entry + cap * risk if c.direction == "BUY" else c.entry - cap * risk
        if c.direction == "BUY":
            return min(c.tp, tp_cap) if c.tp > c.entry else tp_cap
        return max(c.tp, tp_cap) if c.tp < c.entry else tp_cap

    # ---------- évaluation au prix actuel (le présent tranche) ----------
    def evaluate(self, o: Opportunity, bid: float, ask: float, spec: SymbolSpec, vpu: float,
                 risk_amount: float, macro: MacroView, now: datetime) -> None:
        cfg = self.cfg
        if o.status in FINAL:
            return
        if now > o.expires_at:
            o.status, o.status_reason = "expirée", "signal périmé (la bougie est trop vieille)"
            return
        if not fx_market_open(now) and spec.asset != "index":
            o.status, o.status_reason = "bloquée", "marché fermé"
            return
        if in_rollover(now):
            o.status, o.status_reason = "bloquée", "heure de rollover (spreads énormes) : aucune entrée 23h-minuit"
            return
        if o.family == "petit" and not in_window(o.symbol, now):
            o.status, o.status_reason = "écartée", "fenêtre de session terminée pour un petit gain"
            return
        price = ask if o.direction == "BUY" else bid
        r0 = o.risk_dist
        if r0 <= 0:
            o.status, o.status_reason = "écartée", "niveaux invalides"
            return
        o.drift_r = ((price - o.entry) if o.direction == "BUY" else (o.entry - price)) / r0
        if o.drift_r >= cfg.max_entry_drift_r:
            o.status, o.status_reason = "écartée", f"trop tard : le prix est déjà parti de {o.drift_r:.2f} R"
            return
        if o.drift_r <= -cfg.max_adverse_r:
            o.status, o.status_reason = "écartée", "signal qui échoue : le prix va vers le stop"
            return
        o.spread_now = max(0.0, ask - bid)
        typical = spec.typical_spread_pips * spec.pip_size
        if typical > 0 and o.spread_now > cfg.spread_wide_mult * typical:
            o.status, o.status_reason = "bloquée", "spread anormalement large : on attend qu'il se resserre"
            return
        # coût en fraction du risque : spread + commission par lot, ramenés au risque du trade
        lots = risk_amount / (r0 * vpu) if r0 * vpu > 0 else 0.0
        cost_money = o.spread_now * vpu * lots + spec.commission_per_lot * lots
        o.cost_r = cost_money / risk_amount if risk_amount > 0 else 1.0
        if o.cost_r > cfg.max_cost_r:
            o.status, o.status_reason = "écartée", f"frais trop lourds pour ce stop ({o.cost_r:.0%} du risque, max {cfg.max_cost_r:.0%})"
            return
        o.tilt, o.tilt_reason = macro.tilt(o.symbol, o.direction)
        if o.family == "petit" and o.tilt <= cfg.macro_veto:
            o.status, o.status_reason = "écartée", f"à contre-courant du fondamental ({macro.text})"
            return
        o.status, o.status_reason = "prête", ""

    # ---------- classement ----------
    def rank(self, live: list[Opportunity]) -> list[Opportunity]:
        """Les 5 instruments ont la même importance : seul compte la qualité de l'idée (score + fondamental)."""
        ready = [o for o in live if o.status == "prête"]
        ready.sort(key=lambda o: o.score + 8 * o.tilt, reverse=True)
        for k, o in enumerate(ready, start=1):
            o.rank = k
        return ready

    # ---------- règles d'organisation (1 par instrument, ou 3 en mode actif ; pas d'empilement) ----------
    def eligible(self, o: Opportunity, positions: list, open_families: dict[str, int],
                 families: dict[int, str] | None = None) -> tuple[bool, str]:
        """`families` : famille de chaque position de l'agent (ticket -> petit/moyen/grand)."""
        cfg, act = self.cfg, self.active
        same = [p for p in positions if p.symbol == o.symbol]
        if same and act is None:
            return False, "déjà une position sur cet instrument (une seule à la fois)"
        renfort = False
        if same:
            if any(p.direction != o.direction for p in same):
                return False, "position en sens inverse déjà ouverte sur cet instrument"
            fams = [(families or {}).get(p.ticket) for p in same]
            if None in fams:
                return False, "position sans famille (manuelle ou ancienne) sur cet instrument : on n'empile pas dessus"
            # renfort (or) : la tendance continue et tout ce qui est ouvert ne peut plus perdre -> on ajoute
            renfort = (o.symbol in act.renfort_symbols and o.family in act.renfort_families
                       and all(self._protected(p) for p in same))
            if o.family in fams and not renfort:
                return False, f"déjà un « {FAMILIES[o.family]['label']} » sur cet instrument"
            cap = act.renfort_max if o.symbol in act.renfort_symbols else act.per_symbol
            if len(same) >= cap:
                return False, f"déjà {len(same)} positions sur cet instrument (max {cap})"
            renfort = renfort and o.family in fams
        quota = act.quota if act else FAMILIES[o.family]["quota"]
        if not renfort and open_families.get(o.family, 0) >= quota:
            return False, f"quota de la famille « {FAMILIES[o.family]['label']} » atteint ({quota})"
        bets = self._currency_bets(positions)
        sgn = 1 if o.direction == "BUY" else -1
        from ..symbols import get_spec
        sp = get_spec(o.symbol)
        for ccy, s in ((sp.base, sgn), (sp.quote, -sgn)):
            if len(ccy) != 3 or ccy in ("NAS",):
                continue
            syms = bets.get((ccy, s), set())
            if o.symbol not in syms and len(syms) >= cfg.max_same_currency:
                return False, f"déjà {len(syms)} instrument(s) qui parient sur {ccy} dans le même sens"
        return True, ("renfort" if renfort else "")

    @staticmethod
    def _protected(p) -> bool:
        """La position ne peut plus perdre : son stop est au-delà du prix d'entrée."""
        if not p.sl:
            return False
        return p.sl >= p.entry_price if p.direction == "BUY" else p.sl <= p.entry_price

    @staticmethod
    def _currency_bets(positions: list) -> dict[tuple[str, int], set[str]]:
        """Instruments qui parient sur chaque devise (plusieurs positions sur un même instrument = un seul pari)."""
        from ..symbols import get_spec
        bets: dict[tuple[str, int], set[str]] = {}
        for p in positions:
            sp = get_spec(p.symbol)
            s = 1 if p.direction == "BUY" else -1
            for ccy, sg in ((sp.base, s), (sp.quote, -s)):
                if len(ccy) == 3 and ccy != "NAS":
                    bets.setdefault((ccy, sg), set()).add(p.symbol)
        return bets

    # ---------- signal ----------
    def to_signal(self, o: Opportunity, size_mult: float, macro: MacroView, now: datetime) -> Signal:
        fam = FAMILIES[o.family]
        mode = "actif" if self.active else "normal"
        base = self.active.risk_frac if self.active else fam["risk_frac"]
        frac = max(0.15, min(1.0, base * size_mult))
        expl = (f"{fam['label']} ({o.strategy} {o.tf}) : {' ; '.join(o.reasons[:3])}. "
                f"Fondamental : {macro.text} (inclinaison {o.tilt:+.1f}). "
                f"Objectif {o.rr:.1f} R, frais {o.cost_r:.0%} du risque, taille {frac:.0%} du risque max"
                + (" (mode actif)." if self.active else "."))
        sig = Signal(o.symbol, o.tf, o.direction, o.strategy, o.entry, o.sl, o.tp, o.score, 0.0, o.rr, 0.0,
                     o.regime, o.reasons, expl, analysis={"present": o.to_dict(), "family": o.family, "mode": mode,
                                                          "macro": {"usd": macro.usd, "risk": macro.risk}},
                     valid_minutes=max(10, int(TF_MINUTES.get(o.tf, 60))))
        sig.trail = o.trail
        sig.risk_scale = frac
        sig.created_at = now
        return sig
