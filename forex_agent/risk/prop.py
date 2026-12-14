"""Compte d'une société de financement (prop firm) : sa journée et un coupe-circuit avant ses limites.

Désactivé par défaut : le compte démo garde exactement son fonctionnement (journée UTC de minuit à minuit, pas de
coupe-circuit). Activé par le .env du compte de la firme, par exemple pour Funded Trader Markets, Instant Standard
25 000 $ (choix de l'utilisateur le 14/12/2026) :

    FXA_FIRM_DAY_START=17:00 America/New_York   # leur journée : de 17 h à 17 h à New York (23 h à Paris)
    FXA_FIRM_INITIAL_BALANCE=25000              # capital de départ du compte
    FXA_FIRM_CUT_DAY_PCT=2.5                    # tout fermer à 625 $ de perte sur leur journée (leur limite : 3 %)
    FXA_FIRM_CUT_TOTAL_PCT=4.5                  # tout fermer à 1 125 $ sous le plus haut solde (leur limite : 5 %)

Calculs copiés de leur FAQ (lue le 14/12/2026) :
- journée : la référence est le plus haut entre le solde et les fonds à 17 h (New York) ; la limite est dépassée si le
  solde OU les fonds passent dessous ;
- total : le plancher suit le plus haut SOLDE atteint (pas les fonds) et ne redescend jamais ; il ne revient au départ
  qu'après un retrait complet des gains ;
- les deux limites sont un pourcentage du capital de DÉPART, pas du solde du moment.

Comme le Risk Engine, il est indépendant du cerveau : il ne fait que fermer les positions de l'agent et bloquer les
entrées. Les positions manuelles ne sont jamais touchées.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


@dataclass
class DayClock:
    """Quand commence la journée de trading. Sans fuseau : minuit UTC, exactement comme avant."""
    tz: str = ""
    hour: int = 0
    minute: int = 0
    _zone: ZoneInfo | None = field(default=None, init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        self._zone = ZoneInfo(self.tz) if self.tz else None

    @classmethod
    def parse(cls, text: str | None) -> "DayClock":
        """« 17:00 America/New_York » -> journée de 17 h à 17 h à New York ; vide -> minuit UTC."""
        text = (text or "").strip()
        if not text:
            return cls()
        try:
            hm, tz = text.split(None, 1)
            h, m = (int(x) for x in hm.split(":"))
            if not (0 <= h < 24 and 0 <= m < 60):
                raise ValueError
            return cls(tz.strip(), h, m)
        except Exception as e:  # noqa: BLE001
            raise ValueError(f"FXA_FIRM_DAY_START illisible : « {text} » (attendu par exemple « 17:00 America/New_York »)"
                             ) from e

    @property
    def custom(self) -> bool:
        return self._zone is not None

    def day(self, dt: datetime) -> date:
        """Jour de trading auquel appartient l'instant `dt`."""
        if self._zone is None:
            return dt.date()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt.astimezone(self._zone) - timedelta(hours=self.hour, minutes=self.minute)).date()

    def label(self) -> str:
        if self._zone is None:
            return "minuit UTC"
        start = datetime.now(timezone.utc).astimezone(self._zone).replace(hour=self.hour, minute=self.minute)
        return f"{self.hour:02d}:{self.minute:02d} {self.tz} ({start.astimezone(ZoneInfo('Europe/Paris')):%H:%M} à Paris)"


@dataclass
class FirmRules:
    initial_balance: float = 0.0
    cut_day_pct: float = 0.0     # 0 = pas de coupe-circuit sur la journée
    cut_total_pct: float = 0.0   # 0 = pas de coupe-circuit total

    @property
    def enabled(self) -> bool:
        return self.initial_balance > 0 and (self.cut_day_pct > 0 or self.cut_total_pct > 0)


class FirmGuard:
    """Coupe-circuit : touche la ligne de la journée ou la ligne totale -> l'agent ferme ses positions.

    État (clé `firm` de la base) : login, jour, référence du jour, plus haut solde, total des dépôts/retraits."""

    def __init__(self, rules: FirmRules, clock: DayClock, state: dict | None = None):
        self.rules, self.clock = rules, clock
        self.state: dict = dict(state or {})

    def _amount(self, pct: float) -> float:
        return self.rules.initial_balance * pct / 100

    def lines(self) -> dict:
        st = self.state
        out = {}
        if self.rules.cut_day_pct and st.get("day_ref") is not None:
            out["day"] = round(st["day_ref"] - self._amount(self.rules.cut_day_pct), 2)
        if self.rules.cut_total_pct and st.get("peak_balance") is not None:
            out["total"] = round(st["peak_balance"] - self._amount(self.rules.cut_total_pct), 2)
        return out

    def check(self, balance: float, equity: float, now: datetime, login: int | None = None,
              balance_ops: float | None = None) -> tuple[str, str]:
        """Met à jour les références ; renvoie ("day" | "total", explication) si une ligne est touchée, sinon ("", "").

        balance_ops : total des dépôts (+) et retraits (-) du compte ; s'il baisse, c'est un retrait -> le plancher
        total repart du solde actuel, comme chez la firme."""
        st = self.state
        notes = []
        if login is not None and st.get("login") not in (None, login):
            self.state = st = {}   # autre compte : tout repart de zéro
        if login is not None:
            st["login"] = login
        if balance_ops is not None:
            before = st.get("balance_ops")
            if before is not None and balance_ops < before - 0.01:
                st["peak_balance"] = balance
                notes.append(f"retrait de {before - balance_ops:.2f} détecté : le plancher total repart du solde "
                             f"actuel ({balance:.2f}), comme chez la firme")
            st["balance_ops"] = balance_ops
        day = self.clock.day(now).isoformat()
        if st.get("day") != day:
            st["day"], st["day_ref"] = day, max(balance, equity)
        st["peak_balance"] = max(float(st.get("peak_balance", balance)), balance)
        st["notes"] = notes
        low = min(balance, equity)
        lines = self.lines()
        if "total" in lines and low <= lines["total"]:
            return "total", (f"solde ou fonds à {low:.2f}, sous la ligne de l'agent {lines['total']:.2f} "
                             f"(plus haut solde {st['peak_balance']:.2f} - {self.rules.cut_total_pct:g} % du capital de "
                             f"départ)")
        if "day" in lines and low <= lines["day"]:
            return "day", (f"solde ou fonds à {low:.2f}, sous la ligne de l'agent {lines['day']:.2f} (référence du jour "
                           f"{st['day_ref']:.2f} - {self.rules.cut_day_pct:g} % du capital de départ)")
        return "", ""

    def summary(self) -> dict:
        st = self.state
        return {"day_start": self.clock.label(), "initial_balance": self.rules.initial_balance,
                "cut_day_pct": self.rules.cut_day_pct, "cut_total_pct": self.rules.cut_total_pct,
                "day": st.get("day"), "day_ref": st.get("day_ref"), "peak_balance": st.get("peak_balance"),
                "lines": self.lines()}
