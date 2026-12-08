"""Mode actif : plus de positions dans la journée, des mises plus petites, et l'agent sait s'arrêter.

  * plusieurs positions en même temps, chacune sur un instrument différent : jamais deux fois le même
    (choix de l'utilisateur) ; 11 instruments (or, argent, NASDAQ, 8 paires) pour en avoir plus dans la journée ;
    quotas de 3 par famille au lieu de 2 petits / 2 moyens / 1 gros ; 3 instruments au plus qui parient sur une
    même devise dans le même sens (3 x 0,3 % ≈ 2 x 0,5 % du mode normal : même risque par devise) ;
  * environ 0,3 % du compte par trade (0,6 x le maximum du Risk Engine) : le plafond de risque total (2,5 %)
    ne bouge pas ;
  * la journée est finie pour les nouvelles entrées dès que le résultat réalisé du jour atteint +3 R ou -2 R
    (1 R = la mise du mode actif ; les positions ouvertes restent gérées par le gardien ; +3 R choisi par
    l'utilisateur le 8/12 pour laisser place à plusieurs gains dans la journée) ;
  * c'est un essai sur le compte démo, jugé avec des conditions fixées à l'avance (décision de l'utilisateur) :
    après 40 trades, ou après 3 semaines avec au moins 10 trades, si la moyenne par trade est négative
    -> retour automatique aux réglages normaux ; sinon le mode actif est gardé. Quand les règles changent
    (`ActiveConfig.rules`), l'essai repart de zéro : seuls les trades ouverts depuis comptent.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

TRIAL, KEPT, STOPPED = "essai", "gardé", "arrêté"


@dataclass
class ActiveConfig:
    rules: str = "1 position par instrument, 11 instruments, arrêt +3 R"   # si elle change, l'essai repart de zéro
    quota: int = 3                 # par famille, tous instruments confondus
    same_currency: int = 3         # instruments qui parient sur une même devise dans le même sens
    risk_frac: float = 0.6         # 0,6 x 0,5 % = 0,3 % du compte par trade
    day_win_r: float = 3.0         # journée finie à +3 R réalisés
    day_loss_r: float = 2.0        # ... ou à -2 R réalisés
    trial_trades: int = 40
    trial_days: float = 21.0
    trial_min_trades: int = 10     # au bout de 3 semaines, on ne juge pas sur moins de 10 trades


def _aware(x) -> datetime | None:
    if x is None:
        return None
    d = datetime.fromisoformat(x) if isinstance(x, str) else x
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def is_active_trade(t: dict) -> bool:
    an = t.get("analysis")
    return isinstance(an, dict) and an.get("mode") == "actif"


class ActiveMode:
    def __init__(self, enabled: bool, state: dict | None = None, cfg: ActiveConfig | None = None):
        self.enabled = enabled            # FXA_ACTIVE_MODE (true par défaut)
        self.state = dict(state or {})    # {"since", "status", "verdict"} : conservé dans la base
        self.cfg = cfg or ActiveConfig()
        self.progress: dict = {}
        self.day: dict = {}

    @property
    def on(self) -> bool:
        return self.enabled and self.state.get("status") in (TRIAL, KEPT)

    def begin(self, now: datetime) -> str:
        """Premier démarrage avec le mode actif, ou règles changées depuis l'essai précédent : l'essai (re)commence
        maintenant. Renvoie « lancé », « relancé » ou ''."""
        if not self.enabled or (self.state.get("status") and self.state.get("rules") == self.cfg.rules):
            return ""
        how = "relancé" if self.state.get("status") else "lancé"
        self.state = {"since": now.isoformat(), "status": TRIAL, "verdict": "", "rules": self.cfg.rules}
        return how

    # ---------- la journée : savoir s'arrêter ----------
    def day_stop(self, closed: list[dict], now: datetime, unit: float) -> str:
        """Résultat réalisé du jour (trades de l'agent clôturés aujourd'hui, UTC) en R du mode actif."""
        pnl = sum(float(t["pnl"]) for t in closed if t.get("pnl") is not None
                  and (ct := _aware(t.get("close_time"))) is not None and ct.date() == now.date())
        r = pnl / unit if unit > 0 else 0.0
        self.day = {"date": now.date().isoformat(), "pnl": round(pnl, 2), "r": round(r, 2)}
        c = self.cfg
        if r >= c.day_win_r:
            return (f"mode actif : journée gagnante ({r:+.1f} R, {pnl:+.2f}) — objectif +{c.day_win_r:g} R atteint, "
                    "plus de nouvelle position aujourd'hui")
        if r <= -c.day_loss_r:
            return (f"mode actif : journée perdante ({r:+.1f} R, {pnl:+.2f}) — limite -{c.day_loss_r:g} R atteinte, "
                    "plus de nouvelle position aujourd'hui")
        return ""

    # ---------- l'essai : jugé avec des conditions fixées à l'avance ----------
    def measure(self, closed: list[dict], now: datetime) -> dict:
        since = _aware(self.state.get("since"))
        mine = [t for t in closed if is_active_trade(t)
                and (since is None or ((ot := _aware(t.get("open_time"))) is not None and ot >= since))]
        rs = [float(t["pnl_r"]) for t in mine if t.get("pnl_r") is not None]
        net = sum(float(t["pnl"]) for t in mine if t.get("pnl") is not None)
        days = (now - since).total_seconds() / 86400 if since else 0.0
        self.progress = {"n": len(rs), "mean_r": round(sum(rs) / len(rs), 3) if rs else None,
                         "net": round(net, 2), "days": round(days, 1)}
        return self.progress

    def judge(self, closed: list[dict], now: datetime) -> str:
        """Verdict de l'essai quand les conditions sont réunies ; message à envoyer, sinon ''."""
        if self.state.get("status") != TRIAL:
            return ""
        m, c = self.measure(closed, now), self.cfg
        n, days = m["n"], m["days"]
        if not (n >= c.trial_trades or (days >= c.trial_days and n >= c.trial_min_trades)):
            return ""
        mean = m["mean_r"] or 0.0
        base = f"{n} trades en {days:.0f} jours, moyenne {mean:+.2f} R par trade, total {m['net']:+.2f}"
        if mean < 0:
            self.state.update(status=STOPPED, verdict=f"{base} : moyenne négative, retour aux réglages normaux",
                              judged_at=now.isoformat())
            return (f"Essai du mode actif terminé — {base}. Moyenne négative : retour automatique aux réglages "
                    "normaux (1 position par instrument, 0,5 % par trade).")
        self.state.update(status=KEPT, verdict=f"{base} : moyenne positive ou nulle, mode actif gardé",
                          judged_at=now.isoformat())
        return f"Essai du mode actif terminé — {base}. Moyenne positive ou nulle : le mode actif est gardé."

    def summary(self) -> dict:
        c = self.cfg
        return {"enabled": self.enabled, "on": self.on, "status": self.state.get("status", ""),
                "since": self.state.get("since"), "verdict": self.state.get("verdict", ""),
                "progress": self.progress, "day": self.day,
                "rules": {"name": c.rules, "quota": c.quota, "same_currency": c.same_currency,
                          "risk_frac": c.risk_frac, "day_win_r": c.day_win_r,
                          "day_loss_r": c.day_loss_r, "trial_trades": c.trial_trades, "trial_days": c.trial_days}}
