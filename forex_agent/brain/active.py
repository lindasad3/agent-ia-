"""Mode actif (« essai libéré », voulu par l'utilisateur le 10/12 : agent débloqué, beaucoup de positions
dynamiques, gestion du risque sans être restrictif) : plus de positions dans la journée, des mises plus petites, et
l'agent sait s'arrêter.

  * plus d'occasions : petits gains aussi sur les devises pendant Londres + New York (le filtre des frais <= 10 % du
    risque reste), un prix déjà parti jusqu'à 0,4 R accepté (0,25 R en mode normal), score minimal 50, quotas de 5
    par famille, 4 paris au plus sur une même devise, jusqu'à 3 entrées par cycle ; discipline plus courte (pause de
    20 min après une perte au lieu de 45, stratégie stoppée après 3 pertes du jour au lieu de 2) ;

  * plusieurs positions en même temps, chacune sur un instrument différent : jamais deux fois le même
    (choix de l'utilisateur) ; 11 instruments (or, argent, NASDAQ, 8 paires) pour en avoir plus dans la journée ;
    quotas de 5 par famille au lieu de 2 petits / 2 moyens / 1 gros ; 4 instruments au plus qui parient sur une
    même devise dans le même sens (4 x 0,3 % = 1,2 %, sous la limite d'exposition par devise du Risk Engine) ;
  * environ 0,3 % du compte par trade (0,6 x le maximum du Risk Engine) : le plafond de risque total (2,5 %)
    ne bouge pas ;
  * plus d'arrêt de la journée propre au mode actif : ni côté gains depuis le 20/12 (avant : +3 R, choisi le 8/12),
    ni côté pertes depuis le 21/12 (avant : -2 R réalisés, 1 R = la mise du mode actif) — choix de l'utilisateur.
    La limite journalière du Risk Engine (-3 % du compte) reste. Mesuré (robot actuel, sans gardien) : sans le seuil
    côté gains, ≈ 6 % de trades en plus, même moyenne (2010-2026 : −0,063 → −0,065 R) ; sans le seuil côté pertes
    (depuis 2023-03, 1 R ≈ 75 $) : moyenne −0,049 → −0,056 R, pire journée −5,6 R → −10 R (≈ −750 $), journées
    à −5 R ou pire 7 → 51. Les seuils restent réglables (ActiveConfig.day_win_r / day_loss_r > 0) ;
  * c'est un essai sur le compte démo, jugé avec des conditions fixées à l'avance (décision de l'utilisateur) :
    au bout de 7 jours (au moins 10 trades), si la moyenne par trade est négative -> retour automatique aux
    réglages normaux ; sinon le mode actif est gardé. Quand les règles changent (`ActiveConfig.rules`), l'essai
    repart de zéro : seuls les trades ouverts depuis comptent.
  * ne bougent pas : risque max par trade, stop toujours posé et jamais élargi, une seule position par instrument,
    limites du Risk Engine (-3 %/jour, -6 %/semaine, drawdown 10 %, risque total 2,5 %, exposition par devise 1,5 %).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

TRIAL, KEPT, STOPPED = "essai", "gardé", "arrêté"


@dataclass
class ActiveConfig:
    rules: str = "essai libéré 7 jours : petits gains devises, stops x2, quotas 5, panier protégé"   # si elle change, l'essai repart
    quota: int = 5                 # par famille, tous instruments confondus (10 positions au plus au total)
    same_currency: int = 4         # instruments qui parient sur une même devise dans le même sens (4 x 0,3 % < 1,5 %)
    risk_frac: float = 0.6         # 0,6 x 0,5 % = 0,3 % du compte par trade
    day_win_r: float = 0.0         # 0 = pas de limite côté gains (choix de l'utilisateur le 20/12 ; avant : +3 R)
    day_loss_r: float = 0.0        # 0 = pas d'arrêt côté pertes (choix de l'utilisateur le 21/12 ; avant : -2 R) ;
                                   # la limite journalière du Risk Engine (-3 % du compte) reste
    # plus d'occasions (le mode normal garde ses réglages prudents)
    min_score: float = 50.0
    max_entry_drift_r: float = 0.4   # prix déjà parti vers l'objectif : accepté jusqu'à 0,4 R (le Risk Engine
                                     # refuse toujours un objectif restant < 0,8 x le risque)
    max_new_per_round: int = 3
    fx_petits: bool = True           # petits gains M15 sur les devises pendant Londres + New York
    loss_pause_min: float = 20.0     # discipline : pause sur l'instrument après une perte
    strategy_stop_losses: int = 3    # discipline : pertes du jour avant d'arrêter une stratégie
    trial_trades: int = 0            # 0 : pas de verdict au nombre de trades, seulement au bout de trial_days
    trial_days: float = 7.0
    trial_min_trades: int = 10       # au bout de 7 jours, on ne juge pas sur moins de 10 trades

    def day_limits(self) -> str:
        """Seuils de la journée encore actifs (« +3 R ou -2 R », « -2 R »…), '' s'il n'y en a aucun."""
        return " ou ".join(([f"+{self.day_win_r:g} R"] if self.day_win_r > 0 else [])
                           + ([f"-{self.day_loss_r:g} R"] if self.day_loss_r > 0 else []))

    def judged(self) -> str:
        if self.trial_trades:
            return f"après {self.trial_trades} trades ou {self.trial_days:.0f} jours"
        return f"au bout de {self.trial_days:.0f} jours (au moins {self.trial_min_trades} trades)"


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
        if c.day_win_r > 0 and r >= c.day_win_r:
            return (f"mode actif : journée gagnante ({r:+.1f} R, {pnl:+.2f}) — objectif +{c.day_win_r:g} R atteint, "
                    "plus de nouvelle position aujourd'hui")
        if c.day_loss_r > 0 and r <= -c.day_loss_r:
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
        if not ((c.trial_trades and n >= c.trial_trades) or (days >= c.trial_days and n >= c.trial_min_trades)):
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
                          "day_loss_r": c.day_loss_r, "day_limits": c.day_limits(), "trial_trades": c.trial_trades, "trial_days": c.trial_days,
                          "judged": c.judged()}}
