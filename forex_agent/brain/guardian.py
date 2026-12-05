"""Le gardien : surveille chaque position ouverte et adapte le SL et le TP en plein trade.

C'est la « peur humaine, mais pas trop » :
  * dès +0,5 R : le stop passe au prix d'entrée -> le trade ne peut plus perdre ;
  * ensuite le stop suit et garde toujours au moins la moitié du meilleur gain atteint ;
  * si le gain s'essouffle (retombe nettement depuis son sommet) : l'agent encaisse ;
  * si le mouvement est fort près de l'objectif (famille « gros gain ») : l'objectif est repoussé d'1 R ;
  * famille « petit gain » : clôturée à la fin de sa fenêtre de session ;
  * vendredi soir : les petits et moyens trades ne passent pas le week-end ;
  * grosse annonce imminente : petits gains encaissés, stop resserré sur le reste.
Le stop ne redescend jamais. Les positions externes (ordres manuels) ne sont jamais touchées.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from .present import FAMILIES, in_window


@dataclass
class GuardianConfig:
    be_trigger_r: float = 0.5       # seuil de peur : à +0,5 R le trade ne peut plus perdre
    be_lock_r: float = 0.05
    keep_frac: float = 0.5          # garde au moins 50 % du meilleur gain atteint
    keep_from_peak_r: float = 0.8   # ... dès que le meilleur gain dépasse 0,8 R
    fade_drop_r: float = 0.6        # encaisse si le gain retombe de 0,6 R depuis son sommet
    fade_min_peak_r: float = 0.8
    extend_zone_r: float = 0.25     # près de l'objectif : fenêtre pour décider de repousser
    extend_step_r: float = 1.0
    max_extensions: int = 2
    min_move_r: float = 0.05        # ne modifie le stop que s'il gagne au moins 0,05 R
    friday_close_hour_utc: int = 20  # vendredi à partir de 20 h 45 UTC : petits et moyens clôturés
    friday_close_minute: int = 45
    news_lock_r: float = 0.2        # annonce imminente : si le trade gagne déjà >= 0,2 R, on protège


class Guardian:
    """`event` : fonction (catégorie, message, level, notify) ; `close_msg` : notification Telegram de clôture."""

    def __init__(self, broker, store, calendar, cfg: GuardianConfig | None = None, event=None):
        self.broker, self.store, self.calendar = broker, store, calendar
        self.cfg = cfg or GuardianConfig()
        self.event = event or (lambda *a, **k: None)
        self.state: dict[str, dict] = store.get("guardian") or {}

    def _save(self) -> None:
        self.store.set("guardian", self.state)

    @staticmethod
    def _family(t: dict) -> str:
        an = t.get("analysis") or {}
        fam = an.get("family") if isinstance(an, dict) else None
        return fam if fam in FAMILIES else ("grand" if (t.get("trail") or 0) > 0 else "moyen")

    def manage(self, open_trades: list[dict], positions: dict[int, object], now: datetime) -> None:
        dirty = False
        for t in open_trades:
            if (t.get("source") or "agent") != "agent":
                continue  # ordre externe : jamais touché
            p = positions.get(t["ticket"])
            if p is None:
                continue
            try:
                if self._manage_one(t, p, now):
                    dirty = True
            except Exception as e:  # noqa: BLE001 - un trade en erreur ne bloque pas les autres
                self.event("gestion", f"{t['symbol']} #{t['ticket']} gardien en erreur : {e}", "warning")
        alive = {str(t["ticket"]) for t in open_trades}
        stale = [k for k in self.state if k not in alive]
        for k in stale:
            self.state.pop(k, None)
            dirty = True
        if dirty:
            self._save()

    # ---------- un trade ----------
    def _manage_one(self, t: dict, p, now: datetime) -> bool:
        cfg = self.cfg
        r0 = abs(float(t["entry_price"]) - float(t["sl_initial"] or 0))
        if r0 <= 0:
            return False
        tick = self.broker.tick(p.symbol)
        px = tick.bid if p.direction == "BUY" else tick.ask
        sgn = 1.0 if p.direction == "BUY" else -1.0
        prog = (px - p.entry_price) * sgn / r0
        st = self.state.setdefault(str(t["ticket"]), {"peak": 0.0, "ext": 0})
        prev_peak = float(st.get("peak", 0.0))
        st["peak"] = peak = max(prev_peak, prog)
        fam = self._family(t)
        spec = self.broker.symbol_spec(p.symbol)

        # 1) encaisser ? (fin de session petit gain, week-end, essoufflement, annonce)
        why_close = self._should_close(t, fam, prog, peak, now)
        if why_close:
            return self._close(t, p, prog, why_close)

        # 2) annonce imminente : resserrer le stop sur ce qui gagne déjà
        news = self.calendar.block_reason(p.symbol, now)
        tightened_floor = None
        if news and prog >= cfg.news_lock_r:
            tightened_floor = max(cfg.be_lock_r, prog - 0.3)

        # 3) nouveau stop : la meilleure des protections, jamais plus bas
        cands: list[tuple[float, str]] = []
        if prog >= cfg.be_trigger_r:
            cands.append((cfg.be_lock_r, "Plus de perte possible : stop au prix d'entrée"))
        if peak >= cfg.keep_from_peak_r:
            cands.append((cfg.keep_frac * peak, f"Protection du gain : au moins {cfg.keep_frac:.0%} du sommet ({peak:.1f} R)"))
        trail = float(t.get("trail") or 0)
        if trail > 0 and prog > 0:
            cands.append(((px - sgn * trail - p.entry_price) * sgn / r0, "Stop suiveur"))
        if tightened_floor is not None:
            cands.append((tightened_floor, f"Annonce imminente ({news}) : gain protégé"))
        new_sl_r, what = max(cands, default=(None, ""), key=lambda x: (x[0] is not None, x[0] or -9))
        changed = False
        if new_sl_r is not None:
            new_sl = spec.round_price(p.entry_price + sgn * new_sl_r * r0)
            cur_r = (p.sl - p.entry_price) * sgn / r0 if p.sl else -1.0
            if new_sl_r > cur_r + cfg.min_move_r:
                res = self.broker.modify(t["ticket"], new_sl, None)
                if res.ok:
                    self.store.update_trade(t["ticket"], sl=res.sl, be_done=1)
                    self.store.add_trade_event(t["ticket"], f"{what} -> SL {res.sl}")
                    self.event("gestion", f"{p.symbol} #{t['ticket']} {what} -> SL {res.sl} (gain au mieux {peak:.1f} R)")
                    changed = True
                else:
                    self.event("gestion", f"{p.symbol} #{t['ticket']} stop refusé : {res.message}", "warning")

        # 4) objectif repoussé si le mouvement est fort (famille gros gain)
        if fam == "grand" and p.tp and int(st.get("ext", 0)) < cfg.max_extensions:
            tp_r = (p.tp - p.entry_price) * sgn / r0
            if prog >= tp_r - cfg.extend_zone_r and prog > prev_peak:
                new_tp = spec.round_price(p.entry_price + sgn * (tp_r + cfg.extend_step_r) * r0)
                res = self.broker.modify(t["ticket"], None, new_tp)
                if res.ok:
                    st["ext"] = int(st.get("ext", 0)) + 1
                    self.store.update_trade(t["ticket"], tp=res.tp)
                    self.store.add_trade_event(t["ticket"], f"Mouvement fort : objectif repoussé à {res.tp}")
                    self.event("gestion", f"{p.symbol} #{t['ticket']} mouvement fort : objectif repoussé à {res.tp}",
                               notify=True)
                    changed = True
        return changed or peak != prev_peak

    def _should_close(self, t: dict, fam: str, prog: float, peak: float, now: datetime) -> str:
        cfg = self.cfg
        if peak >= cfg.fade_min_peak_r and prog <= peak - cfg.fade_drop_r:
            return f"le gain s'essoufflait ({peak:.1f} R au mieux, retombé à {prog:.1f} R) : l'agent encaisse"
        if fam == "petit" and not in_window(t["symbol"], now):
            return "fin de la fenêtre de session : un petit gain ne traîne pas"
        friday = now.weekday() == 4 and (now.hour, now.minute) >= (cfg.friday_close_hour_utc, cfg.friday_close_minute)
        if friday and fam in ("petit", "moyen"):
            return "week-end : les petits et moyens trades ne restent pas ouverts"
        news = self.calendar.block_reason(t["symbol"], now)
        if news and fam == "petit" and prog >= cfg.news_lock_r:
            return f"annonce imminente ({news}) : petit gain encaissé avant la tempête"
        return ""

    def _close(self, t: dict, p, prog: float, why: str) -> bool:
        res = self.broker.close(t["ticket"])
        if not res.ok:
            self.event("gestion", f"{p.symbol} #{t['ticket']} clôture refusée : {res.message}", "warning")
            return False
        an = t.get("analysis") or {}
        self.store.update_trade(t["ticket"], analysis={**(an if isinstance(an, dict) else {}),
                                                       "closed_by": "gardien", "close_note": why})
        self.store.add_trade_event(t["ticket"], f"Clôturé par le gardien : {why}")
        self.event("gestion", f"{p.symbol} #{t['ticket']} clôturé à {prog:+.1f} R — {why}", notify=True)
        self.state.pop(str(t["ticket"]), None)
        return True
