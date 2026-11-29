"""Cerveau adaptatif : bandit bayésien sur les « bras » stratégie@unité de temps.

* Point de départ (prior) : l'espérance historique de l'opportunité (paire, régime), avec un poids plafonné
  à l'équivalent de 50 trades réels — l'historique informe, il ne juge pas.
* Apprentissage en direct : chaque trade réel clôturé de l'agent met à jour son bras ; les trades récents comptent
  plus (demi-vie), si bien que l'agent suit le marché présent et désapprend ce qui ne marche plus.
* Décision (Thompson) : on tire une espérance plausible θ ~ N(μ, σ/√n) ; on trade si θ > 0. Un bras prometteur est
  souvent joué, un bras incertain ou perdant est encore testé de temps en temps. La probabilité d'être joué vaut
  exactement la confiance P(espérance > 0).
* Taille : proportionnelle à la confiance (tests petits, convictions plus grosses), plafonnée par le Risk Engine.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


def p_positive(mu: float, sd: float) -> float:
    """P(espérance > 0) pour une loi normale N(mu, sd)."""
    if sd <= 0:
        return 1.0 if mu > 0 else 0.0
    return 0.5 * (1.0 + math.erf(mu / (sd * math.sqrt(2.0))))


def draw_z(seed: str) -> float:
    """Tirage N(0, 1) déterministe par opportunité : la décision ne « clignote » pas d'un cycle à l'autre."""
    h = hashlib.sha256(seed.encode()).digest()
    u1 = (int.from_bytes(h[:8], "big") + 1) / (2 ** 64 + 2)
    u2 = int.from_bytes(h[8:16], "big") / 2 ** 64
    return math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)


def posterior(mu0: float, n0: float, n_live: float, sum_live: float, sigma: float) -> tuple[float, float]:
    n = n0 + n_live
    if n <= 0:
        return mu0, sigma
    return (n0 * mu0 + sum_live) / n, sigma / math.sqrt(n)


@dataclass
class LiveLearner:
    """Résultats réels de l'agent (en R), par bras « stratégie@unité de temps », pondérés par leur ancienneté."""
    half_life_days: float = 60.0
    events: dict[str, list[tuple[datetime, float]]] = field(default_factory=dict)

    def add(self, arm: str, r: float, when: datetime) -> None:
        self.events.setdefault(arm, []).append((when, float(r)))

    def rebuild(self, trades: list[dict[str, Any]]) -> None:
        """Depuis les trades enregistrés (source « agent », clôturés) : seule source des statistiques en direct."""
        ev: dict[str, list[tuple[datetime, float]]] = {}
        for t in trades:
            if (t.get("source") or "agent") != "agent" or t.get("pnl_r") is None or not t.get("close_time"):
                continue
            when = t["close_time"]
            when = datetime.fromisoformat(when) if isinstance(when, str) else when
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            ev.setdefault(f"{t['strategy']}@{t['timeframe']}", []).append((when, float(t["pnl_r"])))
        self.events = ev

    def stats(self, arm: str, now: datetime) -> tuple[float, float, int]:
        """(nombre effectif pondéré, somme pondérée des R, nombre brut de trades)."""
        n = s = 0.0
        evs = self.events.get(arm, [])
        for when, r in evs:
            age = max(0.0, (now - when).total_seconds() / 86400.0)
            w = 0.5 ** (age / self.half_life_days) if self.half_life_days > 0 else 1.0
            n += w
            s += w * r
        return n, s, len(evs)

    def summary(self, arm: str, now: datetime) -> dict[str, float]:
        n, s, k = self.stats(arm, now)
        raw = [r for _, r in self.events.get(arm, [])]
        return {"trades": k, "n_eff": round(n, 1), "mean_r": round(s / n, 3) if n else None,
                "wins": sum(1 for r in raw if r > 0), "sum_r": round(sum(raw), 2)}
