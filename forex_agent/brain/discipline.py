"""Discipline : l'agent apprend de son dernier trade, sans historique long.

Règles, reconstruites à chaque cycle à partir des trades enregistrés :
  * après une perte sur un instrument : pause (45 min), puis prochaine taille réduite de moitié jusqu'à un gain ;
  * la même stratégie perd 2 fois de suite dans la journée : stoppée jusqu'au lendemain ;
  * l'utilisateur ferme une position à la main : pas de nouvelle entrée sur cet instrument pendant 2 h ; cette clôture
    (MT5, /close, /stop) ne compte pas dans les pertes de la stratégie : c'est sa décision, pas un échec de la recette
    (choix de l'utilisateur le 17/12, après un /stop qui avait arrêté la recette des gros gains pour la journée) ;
  * journée déjà bien gagnante (>= +1,5 %) : tailles réduites de moitié pour ne pas rendre les gains ;
  * journée déjà en perte (<= -1,5 %) : tailles réduites de moitié avant la limite de sécurité (3 %).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone


@dataclass
class DisciplineConfig:
    loss_pause_min: float = 45.0        # pause sur l'instrument après une perte
    manual_pause_min: float = 120.0     # pause après une clôture manuelle de l'utilisateur
    strategy_stop_losses: int = 2       # pertes consécutives le même jour -> stratégie stoppée jusqu'au lendemain
    size_after_loss: float = 0.5
    day_guard_pct: float = 1.5          # au-delà de +/-1,5 % sur la journée : tailles réduites
    day_guard_size: float = 0.5


def _aware(x) -> datetime | None:
    if x is None:
        return None
    d = datetime.fromisoformat(x) if isinstance(x, str) else x
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


class Discipline:
    def __init__(self, cfg: DisciplineConfig | None = None):
        self.cfg = cfg or DisciplineConfig()
        self.cooldowns: dict[str, tuple[datetime, str]] = {}   # instrument -> (fin, raison)
        self.small_size: dict[str, str] = {}                   # instrument -> raison de la taille réduite
        self.stopped_strategies: dict[str, str] = {}           # stratégie -> raison (jusqu'au lendemain)
        self.day_mult: float = 1.0
        self.day_note: str = ""

    def rebuild(self, closed: list[dict], day_pnl_pct: float, now: datetime) -> None:
        cfg = self.cfg
        self.cooldowns, self.small_size, self.stopped_strategies = {}, {}, {}
        today = now.date()
        per_symbol: dict[str, list[dict]] = {}
        per_strategy: dict[str, list[dict]] = {}
        for t in closed:
            ct = _aware(t.get("close_time"))
            if ct is None or t.get("pnl") is None:
                continue
            t = {**t, "_ct": ct}
            per_symbol.setdefault(t["symbol"], []).append(t)
            if ct.date() == today and t.get("strategy") and not self._closed_manually(t):
                per_strategy.setdefault(t["strategy"], []).append(t)
        for sym, ts in per_symbol.items():
            ts.sort(key=lambda x: x["_ct"])
            last = ts[-1]
            manual = self._closed_manually(last)
            if manual:
                until = last["_ct"] + timedelta(minutes=cfg.manual_pause_min)
                if now < until:
                    self.cooldowns[sym] = (until, "tu as fermé la dernière position à la main : l'agent respecte ta décision")
            if last["pnl"] <= 0:
                until = last["_ct"] + timedelta(minutes=cfg.loss_pause_min)
                if now < until and sym not in self.cooldowns:
                    self.cooldowns[sym] = (until, f"dernier trade perdant ({last['pnl']:+.2f}) : pause avant de réessayer")
                self.small_size[sym] = f"dernier trade perdant ({last['pnl']:+.2f}) : taille réduite jusqu'à un gain"
        for strat, ts in per_strategy.items():
            ts.sort(key=lambda x: x["_ct"])
            streak = 0
            for t in ts:
                streak = streak + 1 if t["pnl"] <= 0 else 0
            if streak >= cfg.strategy_stop_losses:
                self.stopped_strategies[strat] = (f"{streak} pertes de suite aujourd'hui : stratégie stoppée "
                                                  "jusqu'à demain")
        self.day_mult, self.day_note = 1.0, ""
        if day_pnl_pct >= cfg.day_guard_pct:
            self.day_mult = cfg.day_guard_size
            self.day_note = f"journée déjà gagnante ({day_pnl_pct:+.1f} %) : tailles réduites pour protéger le gain"
        elif day_pnl_pct <= -cfg.day_guard_pct:
            self.day_mult = cfg.day_guard_size
            self.day_note = f"journée difficile ({day_pnl_pct:+.1f} %) : tailles réduites"

    @staticmethod
    def _closed_manually(t: dict) -> bool:
        reason = (t.get("close_reason") or "").lower()
        if reason in ("sl", "tp", "stop loss", "take profit", "so"):
            return False
        an = t.get("analysis") or {}
        return not (isinstance(an, dict) and an.get("closed_by") == "gardien")

    # ---------- interrogation ----------
    def check(self, symbol: str, strategy: str, now: datetime) -> tuple[bool, str]:
        cd = self.cooldowns.get(symbol)
        if cd and now < cd[0]:
            mins = int((cd[0] - now).total_seconds() // 60) + 1
            return False, f"{cd[1]} (encore {mins} min)"
        if strategy in self.stopped_strategies:
            return False, self.stopped_strategies[strategy]
        return True, ""

    def size_mult(self, symbol: str) -> tuple[float, str]:
        mult, notes = self.day_mult, ([self.day_note] if self.day_note else [])
        if symbol in self.small_size:
            mult *= self.cfg.size_after_loss
            notes.append(self.small_size[symbol])
        return max(mult, 0.15), " ; ".join(notes)

    def summary(self) -> dict:
        return {"cooldowns": {s: {"until": u.isoformat(), "reason": r} for s, (u, r) in self.cooldowns.items()},
                "small_size": self.small_size, "stopped_strategies": self.stopped_strategies,
                "day_mult": self.day_mult, "day_note": self.day_note}
