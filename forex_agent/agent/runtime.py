"""Orchestrateur de l'agent épuré : boucle continue, analyse du présent, exécution vérifiée, gardien, sécurité.

Cycle (toutes les ~20 s) : connexion -> limites de risque -> discipline -> gardien des positions ->
synchronisation du compte -> nouvelles bougies -> cerveau « présent » -> Risk Engine -> exécution vérifiée.
Tout est automatique ; Telegram et le tableau de bord servent à suivre et à arrêter.
"""
from __future__ import annotations

import logging
import threading
import time
import traceback
from collections import Counter
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from ..analysis import macro as macro_mod
from ..analysis.features import HTF_FOR, build_features
from ..analysis.orderflow import OrderFlowStore
from ..brain.active import ActiveMode
from ..brain.discipline import Discipline
from ..brain.guardian import Guardian
from ..brain.present import FAMILIES, FINAL, Opportunity, PresentBrain, in_rollover
from ..data.calendar import EconomicCalendar
from ..execution.broker import Broker
from ..models import OrderRequest, Signal
from ..notify import formatter as fmt
from ..notify.telegram import TelegramBot
from ..performance.metrics import compute
from ..risk.engine import RiskConfig, RiskEngine, RiskState
from ..storage.db import Store
from ..strategies.base import FeatureView
from ..symbols import fx_market_open, underlying
from ..version import code_version

log = logging.getLogger("agent")
TRADE_DISABLED = 10017   # code MT5 : trading désactivé sur ce compte / cet instrument
MARKET_CLOSED = 10018    # code MT5 : marché fermé (ex. jour férié américain pour QQQM)
ALGO_OFF = 10027         # code MT5 : bouton « Algo Trading » coupé dans le terminal
ALGO_WAIT = "Algo Trading coupé dans MT5 : l'idée attend sa réactivation (bouton « Algo Trading »)"
SPREAD_WAIT = "spread au-dessus de la limite du Risk Engine : on attend qu'il se resserre"
# Reprise (/reprise, choix de l'utilisateur le 21/12) : une position de l'agent fermée à la main en gain est rouverte
# aussitôt (même sens, même stop, même objectif, même taille), comme si elle n'avait pas été fermée. Seulement pour une
# clôture récente (pas une clôture vue des heures plus tard au redémarrage) ; on réessaie 2 min si le spread gêne.
REOPEN_FRESH_MIN = 5
REOPEN_WAIT_MIN = 2
# Lecture du compte : une équité qui saute de plus de 10 % d'un cycle à l'autre est à vérifier (terminal MT5 qui
# redémarre, autre compte, ou trades extérieurs à l'agent sur le même compte). Avec 0,3-0,5 % de risque par trade,
# l'agent seul ne peut pas faire ça en 20 s. Elle n'est acceptée qu'une fois confirmée ~5 min ; d'ici là, aucune entrée.
EQUITY_JUMP_PCT = 10.0
EQUITY_CONFIRM_CYCLES = 15


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(x) -> datetime | None:
    if x is None:
        return None
    d = datetime.fromisoformat(x) if isinstance(x, str) else x
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def origin_of(comment: str, magic: int) -> str:
    """Qui a passé un ordre que l'agent n'a pas lui-même enregistré ?"""
    c = (comment or "").lower()
    if "fxagent test" in c:
        return "ordre de test (scripts/mt5_check.py --test-order : lot minimum, fermé aussitôt)"
    if c.startswith("fxa "):
        return "ordre de l'agent (enregistrement manquant)"
    if not magic:
        return "ordre manuel (terminal MT5, application mobile ou web)"
    return f"autre programme automatique (Expert Advisor, signal...) : magic {magic}, commentaire « {comment} »"


class AgentRuntime:
    def __init__(self, broker: Broker, store: Store, brain: PresentBrain, risk: RiskEngine | None = None,
                 telegram: TelegramBot | None = None, orderflow: OrderFlowStore | None = None,
                 calendar: EconomicCalendar | None = None, symbols: list[str] | None = None,
                 scan_tfs: list[str] | None = None, loop_seconds: float = 20.0, auto_trading: bool = True,
                 magic: int = 770077, sim_minutes_per_cycle: int = 0, backup_dir: str = "backups",
                 backup_every_hours: float = 24.0, trading_allowed: bool = True,
                 guardian: Guardian | None = None, discipline: Discipline | None = None, active_mode: bool = False):
        self.broker, self.store, self.brain = broker, store, brain
        self.risk = risk or RiskEngine(RiskConfig.from_dict(store.get("risk_config")))
        self.telegram = telegram or TelegramBot(None, [])
        self.orderflow = orderflow or OrderFlowStore()
        self.calendar = calendar or EconomicCalendar(None)
        self.symbols = symbols or ["EURUSD"]
        self.no_trade: set[str] = set()   # instruments lus mais fermés au trading par le broker
        self.ignored_symbols: list[str] = []  # demandés dans .env mais hors des instruments de l'agent
        self.scan_tfs = [t for t in (scan_tfs or ["M15", "H1", "H4"]) if t in ("M15", "H1", "H4")] or ["M15", "H1", "H4"]
        self.loop_seconds, self.magic = loop_seconds, magic
        self.sim_minutes = sim_minutes_per_cycle
        self.backup_dir, self.backup_every = Path(backup_dir), backup_every_hours * 3600
        self.discipline = discipline or Discipline()
        self._discipline_base = self.discipline.cfg   # réglages du mode normal ; le mode actif les raccourcit
        self.active = ActiveMode(active_mode, store.get("active_mode"))   # essai du mode actif (brain/active.py)
        self._day_stop_noted = ""
        self._closing: set[str] = set()   # positions fermées chez le broker, clôture pas encore enregistrée
        self._closed_day: dict[str, str] = {}  # instrument -> jour où le broker a répondu « marché fermé »
        self.guardian = guardian or Guardian(broker, store, self.calendar, event=self._event)
        st = store.get("runtime") or {}
        self.auto_trading = st.get("auto_trading", auto_trading)
        self.paused = st.get("paused", False)
        self.halted = st.get("halted", False)
        self.halt_reason = st.get("halt_reason", "")
        self.evening = False
        self._set_evening(bool(st.get("evening", True)))   # /soir : allumé par défaut (choix de l'utilisateur le 18/12)
        self.reopen = bool(st.get("reopen", True))         # /reprise : allumé par défaut (choix de l'utilisateur le 21/12)
        self._last_pos: dict[int, Any] = {}                # positions vues au cycle précédent (stop/objectif à la clôture)
        self._reopen_wait: dict[int, dict] = {}            # reprises en attente (spread trop large...)
        self.mode = "auto"  # l'agent épuré est toujours automatique ; /auto off coupe l'exécution
        self.trading_allowed = trading_allowed
        self.running = False
        self.lock = threading.RLock()
        self.board: dict[str, Opportunity] = {}
        self._board_view: list[dict] = []
        self.macro = macro_mod.MacroView()
        self.tf_features: dict[tuple[str, str], FeatureView] = {}
        self.tf_last_bar: dict[tuple[str, str], Any] = {}
        self.scan_stats: dict[str, Any] = {}
        self.last_cycle: datetime | None = None
        self.cycle_errors = 0
        self.broker_was_connected = False
        self._last_equity_snap = 0.0
        self._eq_ref: float | None = None   # dernière équité jugée cohérente
        self._eq_new: float | None = None   # équité suspecte en cours de confirmation
        self._eq_odd = 0
        self.account_doubt = ""             # non vide : lecture du compte suspecte, aucune nouvelle entrée
        self.algo_off = False               # bouton « Algo Trading » coupé dans MT5 : aucun ordre ne peut passer
        self._algo_seen_off = False         # ... confirmé par le terminal (sinon : refus du broker seulement)
        self._algo_retry_at = 0.0
        self._algo_alert_at = 0.0
        # la sauvegarde suit la date de la dernière copie, pas le démarrage : sinon chaque mise à jour (redémarrage)
        # repoussait la sauvegarde de 24 h et il n'y en avait plus jamais. Aucune copie récente -> 10 min après le départ.
        self._last_backup = max(self._newest_backup(), time.time() - self.backup_every + 600)
        self._conn_alert_at: float | None = None
        self._data_alerts: dict[tuple[str, str], float] = {}
        self._decision_logged: dict[str, tuple] = {}
        self._qt_up = False
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.started_at = _now()
        self._wire_telegram()

    def _newest_backup(self) -> float:
        try:
            return max((f.stat().st_mtime for f in self.backup_dir.glob("agent-*.db")), default=0.0)
        except OSError:
            return 0.0

    @property
    def simulation(self) -> bool:
        return bool(getattr(self.broker, "is_simulation", False))

    def clock(self) -> datetime:
        m = getattr(self.broker, "market", None)
        return m.now.to_pydatetime() if m is not None else _now()

    # ---------- persistance ----------
    def _persist(self) -> None:
        self.store.set("runtime", {"auto_trading": self.auto_trading, "paused": self.paused,
                                   "halted": self.halted, "halt_reason": self.halt_reason, "evening": self.evening,
                                   "reopen": self.reopen})

    def _set_evening(self, on: bool) -> None:
        self.evening = self.brain.evening = self.guardian.evening = on

    def _event(self, cat: str, msg: str, level: str = "info", data: Any = None, notify: bool = False) -> None:
        log.log(logging.WARNING if level in ("warning", "error") else logging.INFO, "[%s] %s", cat, msg)
        self.store.log(cat, msg, level, data)
        if notify:
            self.telegram.send(fmt.alert_msg(cat.upper(), msg))

    # ---------- démarrage / arrêt ----------
    def start(self, background: bool = True) -> None:
        self.running = True
        self._stop.clear()
        self.telegram.start()
        ok = self.connect()
        if ok:
            try:
                n = self.import_history(days=60)
                if n:
                    self._event("synchro", f"{n} transaction(s) du compte importée(s) depuis l'historique {self.broker.name}")
                self.sync_broker()
            except Exception as e:  # noqa: BLE001
                self._event("synchro", f"Synchronisation initiale impossible : {e}", "warning")
        if self.store.get("brain_version") != "present-1":
            # passage à l'agent épuré : nouveaux réglages de risque (stops resserrés), une seule fois
            cfg = RiskConfig()
            self.risk.cfg = cfg
            self.store.set("risk_config", cfg.to_dict())
            self.store.set("brain_version", "present-1")
            self._event("system", "Agent épuré activé : analyse du présent, 3 familles de gains, gardien de trade, "
                                  "stops et objectifs resserrés", notify=True)
        missing = list(getattr(self.broker, "missing_symbols", []) or [])
        if missing:
            self.symbols = [x for x in self.symbols if x not in missing]
            self._event("connexion", f"Introuvable(s) chez le broker, ignoré(s) : {', '.join(missing)}. Dans MT5 (Market "
                                     "Watch → clic droit → Symbols), cherche le nom exact puis ajoute dans .env : "
                                     'FXA_MT5_SYMBOL_MAP={"NAS100":"<nom chez le broker>"}', "warning", notify=True)
        if self.ignored_symbols:
            self._event("system", f"Ignorés (hors des instruments de l'agent, ancien réglage FXA_SYMBOLS du .env) : "
                                  f"{', '.join(self.ignored_symbols)}", "warning")
        for sym in list(getattr(self.broker, "disabled_symbols", []) or []):
            self._trading_disabled(sym, "à la connexion")
        if how := self.active.begin(self.clock()):
            self.store.set("active_mode", self.active.state)
            c = self.active.cfg
            stops = c.day_limits()
            self._event("system", f"Mode actif : essai {how} sur le compte démo ({c.rules}) — plusieurs positions à la "
                                  f"fois, chacune sur un instrument différent (jamais deux fois le même), environ "
                                  f"{self.risk.cfg.risk_per_trade_pct * c.risk_frac:.1f} % du compte par trade ; petits gains "
                                  f"aussi sur les devises (Londres + New York), quotas de {c.quota} par famille ; "
                                  + (f"nouvelles entrées arrêtées pour la journée à {stops}. " if stops
                                     else "pas d'arrêt de la journée propre au mode actif (le Risk Engine garde sa "
                                          "limite journalière). ")
                                  + f"Jugé {c.judged()} : retour automatique aux réglages normaux si la moyenne par trade "
                                  "est négative.", notify=True)
        self._apply_mode()
        mode = (f"mode actif ({self.active.state.get('status')})" if self.active.on else "mode normal")
        state = (f", ⛔ entrées bloquées : {self.halt_reason}" if self.halted else ", ⏸ en pause" if self.paused else "")
        self._event("system", f"Agent démarré, version {code_version()} (broker {self.broker.name} "
                              f"{'connecté ✅' if ok else 'NON connecté ❌'}, "
                              f"auto {'ON' if self.auto_trading else 'OFF'}, {mode}, présent {'/'.join(self.scan_tfs)}, "
                              f"instruments {', '.join(x + (' (lecture seule)' if x in self.no_trade else '') for x in self.symbols)}"
                              f"{', 🌙 petits gains jusqu’à 21 h 30 (/soir off pour revenir au 11/12)' if self.evening else ''}"
                              f"{', ↩️ position fermée à la main en gain rouverte aussitôt (/reprise off)' if self.reopen else ''}"
                              f"{state})", notify=True)
        if background:
            self._thread = threading.Thread(target=self._loop, name="agent-loop", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self.running = False
        self._stop.set()
        self._event("system", "Agent arrêté", notify=True)

    def connect(self) -> bool:
        """Connexion avec alertes : une alerte par panne, rappel horaire, retour annoncé."""
        name = self.broker.name
        for attempt in range(3):
            try:
                if self.broker.connect():
                    if self._conn_alert_at is not None:
                        self._event("connexion", f"Connexion {name} rétablie", notify=True)
                    elif not self.broker_was_connected:
                        self._event("connexion", f"Connecté à {name}")
                    self._conn_alert_at = None
                    self.broker_was_connected = True
                    return True
            except Exception as e:  # noqa: BLE001
                self.broker.last_error = str(e)
            time.sleep(min(2 ** attempt, 10) if not self.simulation else 0)
        err = getattr(self.broker, "last_error", "")
        now = time.time()
        if self._conn_alert_at is None or now - self._conn_alert_at > 3600:
            what = "Déconnexion" if self.broker_was_connected else "Connexion impossible"
            if self._conn_alert_at is not None:
                what = "Toujours déconnecté de"
            self._event("connexion", f"{what} {name} : {err}. Nouvelles tentatives automatiques en cours.", "error",
                        notify=True)
            self._conn_alert_at = now
        self.broker_was_connected = False
        return False

    def _loop(self) -> None:
        while not self._stop.is_set():
            t0 = time.time()
            try:
                self.cycle()
                self.cycle_errors = 0
            except Exception as e:  # noqa: BLE001 - la boucle ne doit jamais mourir
                self.cycle_errors += 1
                self._event("erreur", f"Cycle en erreur : {e}", "error", {"trace": traceback.format_exc()[-1500:]},
                            notify=self.cycle_errors in (1, 5, 20))
            if self.sim_minutes and hasattr(self.broker, "market"):
                self.broker.market.advance(self.sim_minutes)
            self._stop.wait(max(0.2, self.loop_seconds - (time.time() - t0)))

    # ---------- cycle ----------
    def cycle(self) -> None:
        with self.lock:
            if not self.broker.is_connected() and not self.connect():
                return
            acct = self.broker.account()
            if self._account_ok(acct):
                self._risk_limits(acct)
            self._check_algo()
            rs = self.store.get("risk_state") or {}
            day_pnl = 100 * (acct.equity - rs.get("day_start_equity", acct.equity)) / rs.get("day_start_equity", acct.equity) \
                if rs.get("day_start_equity") else 0.0
            open_trades = self.store.trades(status="open")
            positions = {p.ticket: p for p in self.broker.positions(None)}
            self._last_pos.update(positions)   # dernière vue de chaque position, gardée jusqu'à sa clôture enregistrée
            # clôtures d'abord, discipline ensuite : la leçon d'un stop touché s'applique dès ce cycle
            # (avant, la discipline ne voyait la perte qu'au cycle suivant et l'agent rachetait aussitôt)
            self._closing = set()
            for t in open_trades:
                if t["ticket"] in positions:
                    continue
                if self._record_close(t):
                    self._queue_reopen(t["ticket"], self._last_pos.pop(t["ticket"], None))
                else:
                    self._closing.add(t["symbol"])
            if self._reopen_wait and self._reopen_pending(acct):
                open_trades = self.store.trades(status="open")
                positions = {p.ticket: p for p in self.broker.positions(None)}
                self._last_pos.update(positions)
            known = {t["ticket"] for t in open_trades}
            self._last_pos = {k: v for k, v in self._last_pos.items() if k in positions or k in known}
            open_trades = [t for t in open_trades if t["ticket"] in positions]
            closed = self.store.trades(status="closed", limit=100, source="agent")
            self.discipline.rebuild(closed, day_pnl, self.clock())
            self.guardian.currency = acct.currency or ""
            self.guardian.manage(open_trades, positions, self.clock(), macro=self.macro,
                                 opposite=self._opposites(self.clock()))
            self.sync_broker()
            self.calendar.refresh()
            self._watch_quantower()
            self.scan()
            if not self.account_doubt and time.time() - self._last_equity_snap > (60 if not self.simulation else 0):
                a = self.broker.account()
                self.store.snapshot_equity(a.balance, a.equity)
                self._last_equity_snap = time.time()
            if time.time() - self._last_backup > self.backup_every and "sqlite" in str(self.store.engine.url):
                try:
                    self.store.prune_events("décision", 30)
                    self.store.backup(self.backup_dir / f"agent-{_now():%Y%m%d-%H%M}.db")
                    self._last_backup = time.time()
                except Exception as e:  # noqa: BLE001
                    # nouvel essai dans 1 h (pas à chaque cycle de 20 s : le journal serait noyé)
                    self._last_backup = time.time() - self.backup_every + 3600
                    self._event("sauvegarde", f"Sauvegarde impossible : {e} (nouvel essai dans 1 h)", "warning")
            self.last_cycle = _now()
            self.store.set("heartbeat", {"ts": self.last_cycle.isoformat(), "sim_time": self.clock().isoformat(),
                                         "version": code_version()})

    def _check_algo(self, on: bool | None = None) -> None:
        """Bouton « Algo Trading » de MT5 : un seul message quand il est coupé (au lieu d'un ordre annoncé puis refusé
        pour chaque idée, vu le 10/12 après le changement de compte), un autre quand il revient ; l'agent reprend seul.
        on=False : refus 10027 du broker ; on attend 5 min avant de réessayer (pas de va-et-vient de messages)."""
        refused = on is False
        if on is None:
            if self.algo_off and time.time() < self._algo_retry_at:
                return
            try:
                on = self.broker.algo_trading()
            except Exception:  # noqa: BLE001
                return
            if on is False:
                self._algo_seen_off = True
        if on is None or on == (not self.algo_off):
            return
        self.algo_off = not on
        if self.algo_off:
            self._algo_retry_at = time.time() + 300 if refused else 0.0
            if time.time() - self._algo_alert_at > 3600:
                self._algo_alert_at = time.time()
                self._event("connexion", "⚠️ Algo Trading coupé dans MT5 : aucun ordre ne peut passer et le gardien ne "
                                         "peut plus déplacer les stops (les SL/TP déjà posés restent en place chez le "
                                         "broker). Cliquez sur le bouton « Algo Trading » de MT5 (il doit être vert). "
                                         "Les idées attendent : l'agent reprend tout seul dès que le bouton revient.",
                            "warning", notify=True)
        else:
            if self._algo_seen_off:
                self._algo_alert_at = 0.0
                self._event("connexion", "✅ Algo Trading réactivé dans MT5 : l'agent reprend les ordres et la gestion "
                                         "des positions.", notify=True)
            self._algo_seen_off = False

    def _opposites(self, now: datetime) -> dict[str, list[dict]]:
        """Idées fraîches du cerveau, par instrument : le gardien y repère les signaux inverses à ses positions."""
        out: dict[str, list[dict]] = {}
        for o in self.board.values():
            if o.status in ("nouvelle", "prête", "bloquée") and o.expires_at >= now:
                out.setdefault(o.symbol, []).append({"id": o.id, "direction": o.direction, "tf": o.tf,
                                                     "strategy": o.strategy, "score": o.score})
        return out

    def _account_ok(self, acct) -> bool:
        """Une équité qui saute brutalement est mise de côté et bloque les entrées tant qu'elle n'est pas confirmée
        par ~5 min de lectures cohérentes entre elles : un raté du terminal ne déclenche pas d'arrêt, ne dimensionne
        aucun ordre et ne devient pas une référence. Confirmée (vraie perte, dépôt, retrait), elle compte
        normalement : une vraie chute déclenche l'arrêt de sécurité, qui attend /reset.
        Vu le 10/12 : le compte est réellement tombé à ~70 € à cause de tests extérieurs faits sur le même compte
        démo ; l'arrêt de sécurité a eu raison. Le compte de l'agent ne doit servir qu'à l'agent."""
        eq = float(acct.equity or 0.0)
        ref = self._eq_ref
        if not ref:   # après un redémarrage : la valeur médiane des références enregistrées (une seule peut être fausse)
            rs = self.store.get("risk_state") or {}
            known = sorted(float(v) for k in ("last_equity", "day_start_equity", "week_start_equity", "peak_equity")
                           if (v := rs.get(k)) and float(v) > 0)
            ref = known[len(known) // 2] if known else None
        if eq > 0 and (not ref or abs(eq / ref - 1) * 100 <= EQUITY_JUMP_PCT):
            if self.account_doubt:
                self._event("sécurité", f"Lecture du compte redevenue normale (équité {eq:.2f}) : entrées autorisées")
            self._eq_ref, self._eq_new, self._eq_odd, self.account_doubt = eq, None, 0, ""
            return True
        if eq > 0 and self._eq_new and abs(eq / self._eq_new - 1) * 100 <= EQUITY_JUMP_PCT:
            self._eq_odd += 1
        else:
            self._eq_new, self._eq_odd = (eq if eq > 0 else None), 1
        if self._eq_new and self._eq_odd >= EQUITY_CONFIRM_CYCLES:
            self._event("sécurité", f"Équité {eq:.2f} confirmée pendant ~5 min (avant : {ref or 0:.2f}) : elle devient la "
                                    "référence (dépôt, retrait ou vraie variation)", "warning", notify=True)
            self._eq_ref, self._eq_new, self._eq_odd, self.account_doubt = eq, None, 0, ""
            return True
        was = f"{ref:.2f}" if ref else "?"
        if not self.account_doubt:
            self._event("sécurité", f"Variation brutale du compte {acct.login} : équité {eq:.2f} au lieu d'environ "
                                    f"{was}. Vérifiez dans MT5 (raté de lecture, ou trades extérieurs à l'agent sur ce "
                                    "compte ?). Aucune nouvelle entrée tant que ce n'est pas confirmé (~5 min).",
                        "warning", notify=True)
        self.account_doubt = f"variation brutale du compte à vérifier (équité {eq:.2f} au lieu d'environ {was})"
        return False

    def _risk_limits(self, acct) -> None:
        now = self.clock()
        rs = self.store.get("risk_state") or {}
        rs["last_equity"] = acct.equity
        day, week = now.strftime("%Y-%m-%d"), "%d-W%02d" % now.isocalendar()[:2]
        if rs.get("day") != day:
            rs["day"], rs["day_start_equity"] = day, acct.equity
            if self.paused and self.halt_reason.startswith("Limite journalière"):
                self.paused, self.halted, self.halt_reason = False, False, ""
                self._event("risque", "Nouvelle journée : reprise des entrées après limite journalière", notify=True)
        if rs.get("week") != week:
            rs["week"], rs["week_start_equity"] = week, acct.equity
            if self.halted and self.halt_reason.startswith("Limite hebdomadaire"):
                self.paused, self.halted, self.halt_reason = False, False, ""
                self._event("risque", "Nouvelle semaine : reprise des entrées après limite hebdomadaire", notify=True)
        rs["peak_equity"] = max(rs.get("peak_equity", acct.equity), acct.equity)
        self.store.set("risk_state", rs)
        c = self.risk.cfg
        d = 100 * (rs["day_start_equity"] - acct.equity) / rs["day_start_equity"]
        w = 100 * (rs["week_start_equity"] - acct.equity) / rs["week_start_equity"]
        dd = 100 * (rs["peak_equity"] - acct.equity) / rs["peak_equity"]
        if not self.halted:
            if dd >= c.max_drawdown_pct:
                self._halt(f"Drawdown maximal atteint ({dd:.2f}%, équité {acct.equity:.2f} / plus haut "
                           f"{rs['peak_equity']:.2f}) : intervention manuelle requise")
            elif w >= c.max_weekly_loss_pct:
                self._halt(f"Limite hebdomadaire atteinte ({w:.2f}%)")
            elif d >= c.max_daily_loss_pct:
                self._halt(f"Limite journalière atteinte ({d:.2f}%)")

    def _watch_quantower(self) -> None:
        up = self.orderflow.connected
        if up and not self._qt_up:
            self._event("quantower", f"Flux order flow Quantower reçu ({', '.join(sorted(self.orderflow.all()))})", notify=True)
        elif not up and self._qt_up:
            self._event("quantower", "Flux Quantower interrompu", "warning", notify=True)
        self._qt_up = up

    def risk_state(self) -> RiskState:
        rs = self.store.get("risk_state") or {}
        eq = self.broker.account().equity
        return RiskState(rs.get("day_start_equity", eq), rs.get("week_start_equity", eq), rs.get("peak_equity", eq),
                         self.halted, self.halt_reason)

    def _halt(self, reason: str) -> None:
        self.halted, self.paused, self.halt_reason = True, True, reason
        self._persist()
        self._event("sécurité", f"Nouvelles entrées bloquées : {reason}", "warning", notify=True)

    # ---------- mode actif ----------
    def _apply_mode(self) -> None:
        """Le cerveau et le Risk Engine suivent le mode choisi (actif pendant l'essai, ou gardé après)."""
        on = self.active.on
        self.brain.active = self.active.cfg if on else None
        c = self.active.cfg
        self.discipline.cfg = (replace(self._discipline_base, loss_pause_min=c.loss_pause_min,
                                       strategy_stop_losses=c.strategy_stop_losses) if on else self._discipline_base)

    def _active_mode_check(self, acct, now: datetime) -> str:
        """Juge l'essai quand ses conditions sont réunies ; renvoie la raison d'arrêt de la journée, sinon ''."""
        if not self.active.enabled:
            return ""
        closed = self.store.trades(status="closed", limit=1000, source="agent")
        msg = self.active.judge(closed, now)
        if msg:
            self.store.set("active_mode", self.active.state)
            self._event("system", msg, "warning" if not self.active.on else "info", notify=True)
            self._apply_mode()
        if not self.active.on:
            return ""
        rs = self.store.get("risk_state") or {}
        unit = (rs.get("day_start_equity") or acct.equity) * self.risk.cfg.risk_per_trade_pct \
            * self.active.cfg.risk_frac / 100
        why = self.active.day_stop(closed, now, unit)
        day = now.date().isoformat()
        if why and self._day_stop_noted != day:
            self._day_stop_noted = day
            self._event("discipline", why[0].upper() + why[1:] + " ; les positions ouvertes restent gérées par le gardien",
                        notify=True)
        return why

    # ---------- analyse du présent ----------
    def scan(self) -> list[Opportunity]:
        """Nouvelles bougies -> idées ; évaluation au prix actuel ; classement ; discipline ; Risk Engine ; exécution."""
        now = self.clock()
        t0 = time.time()
        self._apply_mode()
        new = 0
        for sym in self.symbols:
            tfs = set(self.scan_tfs) | {"H1"}  # H1 sert aussi au fondamental simple
            for tf in sorted(tfs):
                try:
                    bars = self.broker.bars(sym, tf, 400)
                except Exception as e:  # noqa: BLE001
                    self._data_alert(sym, tf, f"pas de bougies ({e})")
                    continue
                if len(bars) < 300:
                    self._data_alert(sym, tf, f"seulement {len(bars)} bougies disponibles (300 nécessaires)")
                    continue
                if self.tf_last_bar.get((sym, tf)) == bars.index[-1]:
                    continue
                try:
                    frames = [(h, self.broker.bars(sym, h, 400)) for h in HTF_FOR[tf]]
                    F = FeatureView(build_features(bars, frames, tf))
                except Exception as e:  # noqa: BLE001
                    self._event("analyse", f"{sym} {tf} : {e}", "warning")
                    continue
                self.tf_last_bar[(sym, tf)] = bars.index[-1]
                self.tf_features[(sym, tf)] = F
                if sym in self.no_trade:
                    continue
                keys = {o.key for o in self.board.values()}
                for o in self.brain.detect(sym, tf, F, F.n - 1, now):
                    if o.key not in keys:
                        self.board[o.id] = o
                        new += 1
        self.macro = macro_mod.compute({s: self.tf_features.get((s, "H1")) for s in self.symbols})
        live = [o for o in self.board.values() if o.status not in FINAL]
        acct = self.broker.account()
        risk_amt = acct.equity * self.risk.cfg.risk_per_trade_pct / 100
        ticks: dict[str, Any] = {}
        for o in live:
            try:
                if o.symbol not in ticks:
                    ticks[o.symbol] = self.broker.tick(o.symbol)
                tk = ticks[o.symbol]
                spec = self.broker.symbol_spec(o.symbol)
                vpu = self.broker.value_per_price_unit(spec, tk.bid)
                self.brain.evaluate(o, tk.bid, tk.ask, spec, vpu, risk_amt, self.macro, now)
            except Exception as e:  # noqa: BLE001
                o.status, o.status_reason = "échec", f"évaluation impossible : {e}"
        ranked = self.brain.rank(live)
        blocked = (f"arrêt de sécurité ({self.halt_reason})" if self.halted else self.account_doubt if self.account_doubt
                   else "agent en pause" if self.paused
                   else "exécution automatique coupée (/auto on pour reprendre)" if not self.auto_trading
                   else "observation seulement (compte réel non autorisé)" if not self.trading_allowed else "")
        blocked = self._active_mode_check(acct, now) or blocked
        acted = 0
        positions = list(self.broker.positions(None))
        open_agent = [t for t in self.store.trades(status="open") if (t.get("source") or "agent") == "agent"]
        fam_counts = Counter((t.get("analysis") or {}).get("family", "moyen") for t in open_agent
                             if isinstance(t.get("analysis"), dict))
        for o in ranked:
            if blocked:
                o.status, o.status_reason = "bloquée", blocked
                continue
            if self.algo_off:   # l'idée reste en attente (pas abandonnée) : prise dès la réactivation si encore valable
                o.status, o.status_reason = "bloquée", ALGO_WAIT
                continue
            if acted >= self.brain.new_per_round():
                o.status_reason = "limite d'entrées par cycle : réévaluée au prochain cycle"
                continue
            if o.symbol in self._closing:
                o.status_reason = "clôture en cours d'enregistrement : décision au prochain cycle"
                continue
            if self._closed_day.get(o.symbol) == now.date().isoformat():
                o.status, o.status_reason = "bloquée", "marché fermé aujourd'hui chez le broker (jour férié ?)"
                continue
            okd, why = self.discipline.check(o.symbol, o.strategy, now)
            if not okd:
                o.status, o.status_reason = "bloquée", f"discipline : {why}"
                continue
            oke, why = self.brain.eligible(o, positions, fam_counts)
            if not oke:
                o.status, o.status_reason = "bloquée", why
                continue
            mult, note = self.discipline.size_mult(o.symbol)
            sig = self.brain.to_signal(o, mult, self.macro, now)
            if note:
                sig.explanation += f" Discipline : {note}."
            res = self._try_execute(sig, acct, positions, ticks[o.symbol], now)
            if res.get("status") == "executed":
                o.status, o.status_reason = "exécutée", ""
                fam_counts[o.family] += 1
                positions = list(self.broker.positions(None))
                acted += 1
            elif res.get("algo_off"):
                o.status, o.status_reason = "bloquée", ALGO_WAIT
            elif res.get("spread_wait"):
                o.status, o.status_reason = "bloquée", SPREAD_WAIT
            elif res.get("reasons"):
                o.status, o.status_reason = "écartée", "Risk Engine : " + " | ".join(res["reasons"][:2])
            else:
                o.status, o.status_reason = "échec", res.get("message", "exécution impossible")
        self._journal(live)
        cutoff = now - timedelta(hours=6)
        self.board = {k: o for k, o in self.board.items() if o.status not in FINAL or o.detected_at >= cutoff}
        self._board_view = [o.to_dict() for o in sorted(self.board.values(), key=lambda o: (o.status in FINAL, -o.score))]
        self.scan_stats = {"at": now.isoformat(), "new": new, "live": len(ranked), "scan_tfs": self.scan_tfs,
                           "market_open": self.simulation or fx_market_open(now), "rollover": in_rollover(now),
                           "macro": {"usd": self.macro.usd, "risk": self.macro.risk, "text": self.macro.text},
                           "duration_ms": int(1000 * (time.time() - t0)), "acted": acted}
        return ranked

    def _try_execute(self, sig: Signal, acct, positions, tick, now: datetime) -> dict:
        ref = self._eq_ref
        if self.account_doubt or not acct.equity or acct.equity <= 0 \
                or (ref and abs(acct.equity / ref - 1) * 100 > EQUITY_JUMP_PCT):
            # la taille se calcule sur l'équité : jamais sur une lecture suspecte (une équité gonflée = lot trop gros)
            return {"status": "blocked", "reasons": [f"lecture du compte suspecte (équité {acct.equity:.2f}"
                                                     f"{f', référence {ref:.2f}' if ref else ''}) : pas d'ordre"]}
        news = self.calendar.block_reason(sig.symbol, now)
        price = tick.ask if sig.direction == "BUY" else tick.bid
        rd = self.risk.evaluate(sig, acct, positions, tick, self.risk_state(), self.broker.value_per_price_unit,
                                spec=self.broker.symbol_spec(sig.symbol), news_block=news, now=now,
                                margin_fn=lambda v: self.broker.margin_required(sig.symbol, sig.direction, v, price))
        sig.volume, sig.risk_amount, sig.risk_pct = rd.volume, rd.risk_amount, rd.risk_pct
        if not rd.approved:
            failed = [c for c in rd.checks if not c.ok]
            if failed and all(c.name == "Spread" for c in failed):
                # seul le spread gêne : l'idée attend qu'il se resserre au lieu d'être perdue (le cerveau, qui suit le
                # spread habituel du broker, peut laisser passer un spread que le Risk Engine refuse encore)
                return {"status": "blocked", "spread_wait": True, "reasons": rd.rejections}
            self.store.save_signal(sig, "blocked", "risk_engine", rd.checks, "auto")
            return {"status": "blocked", "reasons": rd.rejections}
        self.store.save_signal(sig, "approved", "auto", rd.checks, "auto")
        self.telegram.send(fmt.signal_msg(sig, acct.currency, "auto", self.simulation))
        return self.execute(sig)

    def _journal(self, live: list[Opportunity]) -> None:
        """Journal lisible : une ligne par décision (nouvelle idée, écartée, bloquée, exécutée)."""
        for o in live:
            state = (o.status, o.status_reason)
            if self._decision_logged.get(o.id) == state:
                continue
            self._decision_logged[o.id] = state
            fam = FAMILIES[o.family]["label"]
            head = f"{o.symbol} {o.direction} · {o.strategy} {o.tf} · {fam}"
            if o.status == "exécutée":
                text = f"{head} — ✅ ordre exécuté (score {o.score:.0f}, objectif {o.rr:.1f} R)"
            elif o.status in ("écartée", "expirée", "échec"):
                text = f"{head} — écartée : {o.status_reason}"
            elif o.status == "bloquée":
                text = f"{head} — en attente : {o.status_reason}"
            else:
                text = f"{head} — idée détectée (score {o.score:.0f}, objectif {o.rr:.1f} R, frais {o.cost_r:.0%})"
            self.store.log("décision", text, data=o.to_dict())
        alive = {o.id for o in live}
        self._decision_logged = {k: v for k, v in self._decision_logged.items() if k in alive}

    def _data_alert(self, sym: str, tf: str, why: str) -> None:
        key, now = (sym, tf), time.time()
        if now - self._data_alerts.get(key, 0) < 3600:
            return
        self._data_alerts[key] = now
        self._event("analyse", f"{sym} {tf} : {why}", "warning")

    # ---------- exécution ----------
    def _trading_disabled(self, sym: str, when: str) -> None:
        """Le broker ferme le trading de cet instrument sur ce compte : plus aucune idée dessus (jusqu'au redémarrage).
        Ses bougies restent lues : le NASDAQ sert aussi de baromètre de l'humeur risque/refuge."""
        if sym not in self.symbols or sym in self.no_trade:
            return
        self.no_trade.add(sym)
        name = (getattr(self.broker, "symbol_map", {}) or {}).get(sym, sym)
        self._event("connexion", f"{sym} : trading désactivé par le broker sur ce compte ({when}). L'agent ne le trade plus "
                                 "(il continue de le lire pour le fondamental). "
                                 f"Vérifie dans MT5 : Market Watch → clic droit sur {name} → Spécification → « Trade ». "
                                 "Pour le garder, il faut un compte démo qui l'autorise.", "warning", notify=True)

    def execute(self, sig: Signal) -> dict:
        req = OrderRequest(sig.symbol, sig.direction, sig.volume, sig.sl, sig.tp, magic=self.magic,
                           comment=f"fxa {sig.strategy[:12]} {sig.id[:6]}", signal_id=sig.id)
        res = self.broker.place_market(req)
        if not res.ok or not res.verified:
            self.store.update_signal(sig.id, status="failed")
            self._event("exécution", f"{sig.symbol} {sig.direction} échec : {res.message} (code {res.retcode})", "error")
            day = self.clock().date().isoformat()
            if res.retcode == ALGO_OFF:   # un seul message, plus aucun essai tant que le bouton n'est pas réactivé
                self._check_algo(False)
                return {"status": "failed", "message": res.message, "algo_off": True}
            if res.retcode == MARKET_CLOSED:
                if self._closed_day.get(sig.symbol) == day:
                    return {"status": "failed", "message": res.message}
                self._closed_day[sig.symbol] = day   # plus d'essai sur cet instrument aujourd'hui (un seul message)
            self.telegram.send(fmt.error_msg(sig.symbol, f"{res.message} (code {res.retcode})"))
            if res.retcode == TRADE_DISABLED:
                self._trading_disabled(sig.symbol, "ordre refusé par le broker")
            return {"status": "failed", "message": res.message}
        spec = self.broker.symbol_spec(sig.symbol)
        vpu = self.broker.value_per_price_unit(spec, res.price)
        risk_amt = abs(res.price - res.sl) * res.volume * vpu
        acct = self.broker.account()
        self.store.open_trade(ticket=res.ticket, signal_id=sig.id, symbol=sig.symbol, direction=sig.direction,
                              strategy=sig.strategy, timeframe=sig.timeframe, regime=sig.regime, volume=res.volume,
                              entry_price=res.price, requested_price=res.requested_price, slippage_pips=res.slippage_pips,
                              sl_initial=res.sl, tp_initial=res.tp, sl=res.sl, tp=res.tp, open_time=self.clock(),
                              risk_amount=risk_amt, risk_pct=100 * risk_amt / acct.equity if acct.equity else 0,
                              mode="auto", broker=self.broker.name,
                              analysis={"explanation": sig.explanation, "reasons": sig.reasons, "score": sig.score,
                                        "family": (sig.analysis or {}).get("family", "moyen"),
                                        "mode": (sig.analysis or {}).get("mode", "normal")},
                              market_conditions=sig.analysis, trail=sig.trail, events=[])
        self.store.update_signal(sig.id, status="executed", trade_ticket=res.ticket)
        self._event("exécution", f"{sig.symbol} {sig.direction} {res.volume:.2f} lot exécuté @ {res.price} "
                                 f"(ticket {res.ticket}, vérifié)")
        self.telegram.send(fmt.execution_msg(sig.symbol, sig.direction, res, self.simulation))
        chk = self.risk.check_slippage(spec, res.slippage_pips)
        if not chk.ok:
            self._event("sécurité", f"Slippage excessif sur {sig.symbol} : {chk.detail}", "warning", notify=True)
        return {"status": "executed", "ticket": res.ticket, "price": res.price, "volume": res.volume}

    def _record_close(self, t: dict) -> bool:
        """True si la clôture est enregistrée ; False si le broker ne la montre pas encore."""
        deal = self.broker.closed_deal(t["ticket"])
        if deal is None:
            return False  # historique pas encore disponible : nouvel essai au prochain cycle
        pnl = deal.profit + deal.commission + deal.swap
        risk_amt = t.get("risk_amount") or 0
        dur = deal.close_time - deal.open_time
        self.store.update_trade(t["ticket"], status="closed", exit_price=deal.exit_price, close_time=deal.close_time,
                                pnl=round(pnl, 2), pnl_r=round(pnl / risk_amt, 3) if risk_amt else None,
                                commission=deal.commission, swap=deal.swap, close_reason=deal.reason)
        t2 = {**t, "exit_price": deal.exit_price, "pnl": pnl, "pnl_r": pnl / risk_amt if risk_amt else 0,
              "close_reason": deal.reason, "duration": str(dur).split(".")[0]}
        self._event("clôture", f"{t['symbol']} #{t['ticket']} clôturée ({deal.reason}) : {pnl:+.2f}")
        self.telegram.send(fmt.close_msg(t2, self.broker.account().currency, self.simulation))
        return True

    # ---------- reprise d'une position fermée à la main en gain (/reprise) ----------
    def _queue_reopen(self, ticket: int, last_pos: Any) -> None:
        """Clôture tout juste enregistrée : si l'utilisateur a fermé à la main une position de l'agent en gain, elle est
        mise en attente de réouverture (tentée dans ce même cycle). En perte, au stop, à l'objectif ou fermée par le
        gardien : rien n'est rouvert."""
        if not self.reopen or last_pos is None:
            return   # last_pos absent : fermée avant que l'agent (re)démarré ne la voie, le prix n'est plus le même
        t = self.store.trade_by_ticket(ticket)
        if not t or (t.get("source") or "agent") != "agent" or t.get("pnl") is None or float(t["pnl"]) <= 0:
            return
        if not Discipline._closed_manually(t):
            return
        now, ct = self.clock(), _aware(t.get("close_time"))
        if ct is None or now - ct > timedelta(minutes=REOPEN_FRESH_MIN):
            return   # clôture ancienne (vue au redémarrage) : le prix n'est plus celui de la clôture
        an = t.get("analysis") if isinstance(t.get("analysis"), dict) else {}
        ot = t.get("open_time")
        # référence = la position d'origine (si elle était déjà une reprise, on garde la toute première)
        ref = an.get("resume") or {"ticket": ticket, "entry": float(t["entry_price"]),
                                   "sl_initial": float(t.get("sl_initial") or t.get("sl") or 0),
                                   "open_time": ot.isoformat() if hasattr(ot, "isoformat") else ot,
                                   "risk_amount": t.get("risk_amount")}
        sl = float(last_pos.sl or t.get("sl") or 0)
        tp = float(last_pos.tp or t.get("tp") or 0)
        vol = float(last_pos.volume or t.get("volume") or 0)
        if sl <= 0 or vol <= 0 or not ref.get("sl_initial"):
            self._event("reprise", f"{t['symbol']} #{ticket} fermée à la main en gain : pas rouverte (stop inconnu)",
                        "warning", notify=True)
            return
        self._reopen_wait[ticket] = {"t": t, "sl": sl, "tp": tp, "volume": vol, "ref": ref,
                                     "until": now + timedelta(minutes=REOPEN_WAIT_MIN)}

    def _reopen_pending(self, acct) -> bool:
        """Rouvre les positions en attente ; True si au moins une l'a été. Les blocages de l'agent (arrêt de sécurité,
        pause, /auto off, Algo Trading coupé...) et le Risk Engine s'appliquent comme pour toute entrée."""
        now, opened = self.clock(), False
        blocked = (f"arrêt de sécurité ({self.halt_reason})" if self.halted else self.account_doubt if self.account_doubt
                   else "agent en pause" if self.paused
                   else "exécution automatique coupée (/auto on)" if not self.auto_trading
                   else "observation seulement (compte réel non autorisé)" if not self.trading_allowed
                   else "bouton « Algo Trading » coupé dans MT5" if self.algo_off else "")
        for ticket, w in list(self._reopen_wait.items()):
            t = w["t"]
            sym = t["symbol"]
            if blocked:
                state, why = "stop", blocked
            elif sym in self.no_trade or self._closed_day.get(sym) == now.date().isoformat():
                state, why = "stop", "instrument fermé au trading aujourd'hui"
            else:
                try:
                    state, why = self._reopen_one(ticket, w, acct, now)
                except Exception as e:  # noqa: BLE001 - une reprise ratée ne casse jamais le cycle
                    state, why = "wait", f"erreur ({e})"
            if state == "executed":
                opened = True
            elif state == "wait" and now < w["until"]:
                continue
            else:
                self._event("reprise", f"{sym} #{ticket} fermée à la main en gain ({float(t['pnl']):+.2f}) : "
                                       f"pas rouverte — {why}", "warning", notify=True)
            self._reopen_wait.pop(ticket, None)
        return opened

    def _reopen_one(self, ticket: int, w: dict, acct, now: datetime) -> tuple[str, str]:
        t, sl, tp = w["t"], w["sl"], w["tp"]
        sym, d = t["symbol"], t["direction"]
        sgn = 1.0 if d == "BUY" else -1.0
        tick = self.broker.tick(sym)
        price = tick.ask if d == "BUY" else tick.bid
        if (price - sl) * sgn <= 0:
            return "stop", "le prix a déjà atteint le stop"
        if tp and (tp - price) * sgn <= 0:
            return "stop", "le prix a déjà atteint l'objectif"
        positions = list(self.broker.positions(None))
        if any(underlying(p.symbol) == underlying(sym) for p in positions):
            return "stop", "une autre position est déjà ouverte sur cet instrument"
        spec = self.broker.symbol_spec(sym)
        vpu = self.broker.value_per_price_unit(spec, price)
        dist = abs(price - sl)
        max_amt = acct.equity * self.risk.cfg.risk_per_trade_pct / 100
        want = (w["volume"] + 0.01 * spec.lot_step) * dist * vpu     # même taille qu'avant (le Risk Engine arrondit)
        an = t.get("analysis") if isinstance(t.get("analysis"), dict) else {}
        pnl = float(t["pnl"])
        expl = (f"Reprise de la position #{ticket} fermée à la main en gain ({pnl:+.2f}) : même sens, même stop, même "
                "objectif, même taille, comme si elle n'avait pas été fermée.")
        sig = Signal(sym, t.get("timeframe") or "H1", d, t.get("strategy") or "reprise", price, sl, tp,
                     max(float(an.get("score") or 0), self.risk.cfg.min_score), 0.0,
                     ((tp - price) * sgn / dist) if tp else 0.0, 0.0, t.get("regime") or "", [f"reprise de #{ticket}"],
                     expl, analysis={"family": an.get("family", "moyen"), "mode": an.get("mode", "normal"),
                                     "resume_of": ticket}, valid_minutes=REOPEN_WAIT_MIN + 1)
        sig.created_at = now
        sig.trail = float(t.get("trail") or 0.0)
        sig.risk_scale = min(1.0, want / max_amt) if max_amt > 0 else 0.0
        vol0 = float(t.get("volume") or 0)
        sig.resume_banked = pnl / (vol0 * vpu) if vol0 > 0 and vpu > 0 else 0.0
        res = self._try_execute(sig, acct, positions, tick, now)
        if res.get("status") != "executed":
            if res.get("spread_wait") or res.get("algo_off"):
                return "wait", "spread trop large" if res.get("spread_wait") else "bouton « Algo Trading » coupé"
            if res.get("reasons"):
                return "stop", "Risk Engine : " + " | ".join(res["reasons"][:2])
            return "stop", res.get("message", "exécution impossible")
        new = int(res["ticket"])
        ref = w["ref"]
        nt = self.store.trade_by_ticket(new) or {}
        nan = nt.get("analysis") if isinstance(nt.get("analysis"), dict) else {}
        r1 = float(ref.get("risk_amount") or 0) or float(nt.get("risk_amount") or 0)   # 1 R = celui de l'origine
        self.store.update_trade(new, analysis={**nan, "resume": ref, "resume_of": ticket,
                                               "resume_risk": nt.get("risk_amount")},
                                risk_amount=r1, risk_pct=100 * r1 / acct.equity if acct.equity else None)
        self.store.add_trade_event(new, f"Reprise de #{ticket}, fermée à la main en gain ({pnl:+.2f})")
        st = self.guardian.state.get(str(ticket))
        if st:   # le gardien reprend là où il en était (sommet atteint, stop déjà protégé...)
            self.guardian.state[str(new)] = dict(st)
            self.guardian._save()
        vol = float(res.get("volume") or 0)
        smaller = (f" Taille ramenée à {vol:.2f} lot (au lieu de {w['volume']:.2f}) : risque maximum par trade."
                   if vol + 1e-9 < w["volume"] else "")
        self._event("reprise", f"↩️ {sym} {d} reprise : fermée à la main en gain ({pnl:+.2f}), rouverte aussitôt "
                               f"{vol:.2f} lot @ {spec.round_price(float(res['price']))} avec le même stop "
                               f"{spec.round_price(sl)} et le même objectif {spec.round_price(tp) if tp else '-'}. "
                               f"Le gardien la suit comme si elle n'avait pas été fermée.{smaller} "
                               "(/reprise off pour ne plus rouvrir)", notify=True)
        return "executed", ""

    def set_reopen(self, on: bool, by: str = "user") -> str:
        """/reprise on|off : une position de l'agent fermée à la main en gain est rouverte aussitôt (même sens, stop,
        objectif et taille) ; fermée en perte, elle reste fermée. Risk Engine et protections inchangés."""
        self.reopen = on
        if not on:
            self._reopen_wait.clear()
        self._persist()
        msg = ("↩️ Reprise ON : une position de l'agent que tu fermes à la main en gain est rouverte aussitôt (même "
               "sens, même stop, même objectif, même taille), comme si tu ne l'avais pas fermée. Fermée en perte : "
               "elle reste fermée. /reprise off pour arrêter." if on else
               "Reprise OFF : une position fermée à la main reste fermée (/reprise on pour la rouvrir quand elle est "
               "fermée en gain).")
        self._event("contrôle", f"{msg} ({by})", notify=True)
        return msg

    # ---------- synchronisation avec le compte ----------
    def sync_broker(self) -> int:
        """Toute position du compte inconnue de l'agent (ordre manuel MT5...) est enregistrée et notifiée."""
        known = {t["ticket"] for t in self.store.trades(status="open", limit=2000)}
        n = 0
        for p in self.broker.positions(None):
            if p.ticket in known or self.store.trade_by_ticket(p.ticket):
                continue
            risk_amt = self.risk.position_risk(p, self.broker.value_per_price_unit) if p.sl else None
            eq = self.broker.account().equity
            self.store.open_trade(ticket=p.ticket, symbol=p.symbol, direction=p.direction, strategy="externe",
                                  timeframe="-", volume=p.volume, entry_price=p.entry_price, requested_price=p.entry_price,
                                  slippage_pips=0.0, sl_initial=p.sl, tp_initial=p.tp, sl=p.sl, tp=p.tp,
                                  open_time=p.open_time, risk_amount=risk_amt,
                                  risk_pct=(100 * risk_amt / eq) if (risk_amt and eq) else None, mode="externe",
                                  broker=self.broker.name, source="externe", events=[],
                                  analysis={"note": "ordre passé hors agent (MT5, test...)",
                                            "origin": origin_of(getattr(p, "comment", ""), getattr(p, "magic", 0)),
                                            "comment": getattr(p, "comment", ""), "magic": getattr(p, "magic", 0)})
            self._event("ordre", f"Ordre externe détecté : {p.symbol} {p.direction} {p.volume} @ {p.entry_price} "
                                 f"(ticket {p.ticket})")
            self.telegram.send(fmt.external_msg(p, self.simulation))
            n += 1
        return n

    def import_history(self, days: int = 60) -> int:
        """Importe (sans notification) les positions clôturées du compte absentes de la base."""
        since = self.clock() - timedelta(days=days)
        n = 0
        for d in self.broker.history(since):
            old = self.store.trade_by_ticket(d.ticket)
            if old:
                an = old.get("analysis") or {}
                if old.get("source") == "externe" and not an.get("origin") and (d.comment or d.magic):
                    self.store.update_trade(d.ticket, analysis={**an, "origin": origin_of(d.comment, d.magic),
                                                                "comment": d.comment, "magic": d.magic})
                continue
            self.store.open_trade(ticket=d.ticket, symbol=d.symbol, direction=d.direction, strategy="externe", timeframe="-",
                                  volume=d.volume, entry_price=d.entry_price, requested_price=d.entry_price,
                                  slippage_pips=0.0, open_time=d.open_time, close_time=d.close_time,
                                  exit_price=d.exit_price, pnl=round(d.profit + d.commission + d.swap, 2),
                                  commission=d.commission, swap=d.swap, close_reason=d.reason, status="closed",
                                  mode="externe", broker=self.broker.name, source="externe", events=[],
                                  analysis={"note": "importé de l'historique du compte",
                                            "origin": origin_of(d.comment, d.magic), "comment": d.comment, "magic": d.magic})
            n += 1
        return n

    # ---------- ordre de test ----------
    def force_best(self, by: str = "user") -> str:
        """La meilleure idée prête du moment, taille minimale, Risk Engine inchangé."""
        with self.lock:
            ready = [o for o in self.board.values() if o.status == "prête"]
            ready.sort(key=lambda o: o.score + 8 * o.tilt, reverse=True)
            if not ready:
                return ("Aucune idée prête en ce moment (marché calme, fermé ou spreads larges) : "
                        "réessaie dans quelques minutes.")
            acct = self.broker.account()
            positions = list(self.broker.positions(None))
            last = ""
            for o in ready[:5]:
                sig = self.brain.to_signal(o, 0.15, self.macro, self.clock())
                sig.risk_scale = 0.15
                sig.explanation = f"Ordre de test demandé par {by}. " + sig.explanation
                res = self._try_execute(sig, acct, positions, self.broker.tick(o.symbol), self.clock())
                if res.get("status") == "executed":
                    o.status, o.status_reason = "exécutée", f"ordre de test demandé par {by}"
                    return (f"✅ Ordre de test exécuté : {o.symbol} {o.direction} ({o.strategy} {o.tf}, "
                            f"{FAMILIES[o.family]['label']}), taille minimale. Suivi sur Telegram.")
                last = " | ".join(res.get("reasons", [])[:2]) or res.get("message", "")
            return f"Aucune des meilleures idées n'a passé le Risk Engine : {last}"

    # ---------- commandes ----------
    def set_auto(self, on: bool, by: str = "user") -> str:
        if on and self.halted:
            return f"Impossible : arrêt de sécurité actif ({self.halt_reason})"
        self.auto_trading = on
        self._persist()
        self._event("contrôle", f"Exécution automatique {'ON' if on else 'OFF'} ({by})", notify=True)
        return f"Exécution automatique {'ON' if on else 'OFF'}"

    def set_evening(self, on: bool, by: str = "user") -> str:
        """/soir on|off : petits gains de l'or, de l'argent et des devises jusqu'à 20:30 UTC (≈ 21 h 30 Paris) au lieu de
        16:30 ; off = exactement le robot du 11/12. Risque, stops et Risk Engine inchangés."""
        self._set_evening(on)
        self._persist()
        msg = ("🌙 Petits gains le soir : l'or, l'argent et les devises peuvent ouvrir des petits gains jusqu'à 21 h 30 "
               "(heure de Paris) au lieu de 17 h 30. Risque par trade et protections inchangés. "
               "/soir off pour revenir exactement au robot du 11/12." if on else
               "Petits gains arrêtés à 17 h 30, comme le robot du 11/12 (/soir on pour les prolonger jusqu'à 21 h 30).")
        self._event("contrôle", f"{msg} ({by})", notify=True)
        return msg

    def pause(self, by: str = "user") -> str:
        self.paused = True
        self._persist()
        self._event("contrôle", f"Nouvelles entrées suspendues ({by})", notify=True)
        return "Nouvelles entrées suspendues (les positions restent gérées par le gardien)"

    def resume(self, by: str = "user") -> str:
        if self.halted and self.halt_reason.startswith("Drawdown"):
            return (f"Reprise refusée : {self.halt_reason}. Vérifiez le compte dans MT5, puis /reset (ou "
                    "« Réinitialiser la sécurité » dans l'application).")
        self.paused, self.halted, self.halt_reason = False, False, ""
        self._persist()
        self._event("contrôle", f"Reprise des entrées ({by})", notify=True)
        return "Fonctionnement repris"

    def reset_safety(self, by: str = "user") -> str:
        rs = self.store.get("risk_state") or {}
        eq = self.broker.account().equity
        rs.update(peak_equity=eq, day_start_equity=eq, week_start_equity=eq, last_equity=eq)
        self.store.set("risk_state", rs)
        # l'arrêt de sécurité avait aussi mis l'agent en pause : la réinitialisation, demandée exprès, le relance
        self.halted, self.halt_reason, self.paused = False, "", False
        self._eq_ref, self._eq_new, self._eq_odd, self.account_doubt = eq, None, 0, ""
        self._persist()
        self._event("sécurité", f"Réinitialisation des compteurs de risque par {by} (référence : équité {eq:.2f}) ; "
                                "entrées reprises", "warning", notify=True)
        return f"Compteurs de risque réinitialisés (référence {eq:.2f}) : entrées reprises"

    def emergency_stop(self, close_all: bool = True, by: str = "user") -> str:
        with self.lock:
            self.auto_trading = False
            self.paused = True
            self.halted, self.halt_reason = True, f"Arrêt d'urgence déclenché par {by}"
            closed = []
            if close_all:
                for p in self.broker.positions(self.magic):
                    r = self.broker.close(p.ticket)
                    closed.append(f"#{p.ticket} {'OK' if r.ok else r.message}")
            self._persist()
        self._event("sécurité", f"ARRÊT D'URGENCE ({by}) — positions clôturées : {', '.join(closed) or 'aucune'}",
                    "error", notify=True)
        return "Arrêt d'urgence exécuté : exécution auto OFF, entrées bloquées" + (
            f", {len(closed)} position(s) clôturée(s)" if closed else "")

    def close_position(self, ticket: int, by: str = "user") -> str:
        r = self.broker.close(int(ticket))
        if r.ok:
            self.store.add_trade_event(int(ticket), f"Clôture manuelle par {by}")
            return f"Position #{ticket} clôturée"
        return f"Échec : {r.message}"

    # ---------- état ----------
    def performance(self) -> dict:
        closed = [t for t in self.store.trades(status="closed", limit=5000, source="agent") if t.get("pnl") is not None]
        df = pd.DataFrame(closed)
        if len(df):
            df["close_time"] = pd.to_datetime(df["close_time"])
        acct = None
        try:
            acct = self.broker.account()
        except Exception:  # noqa: BLE001
            pass
        initial = (acct.balance - df["pnl"].sum()) if (acct and len(df)) else (acct.balance if acct else None)
        out = compute(df, initial)
        if len(df):  # résultats par famille d'intention (petits / moyens / gros gains)
            fam = df["analysis"].map(lambda a: (a or {}).get("family", "moyen") if isinstance(a, dict) else "moyen")
            out["by_family"] = {}
            for k, g in df.groupby(fam):
                m = compute(g, None)
                out["by_family"][k] = {x: m.get(x) for x in ("n_trades", "net_profit", "win_rate", "profit_factor",
                                                             "expectancy_r", "avg_win", "avg_loss")}
        return out

    def opportunity_board(self, limit: int = 30) -> list[dict]:
        return list(self._board_view[:limit])

    def status(self) -> dict:
        acct = None
        try:
            a = self.broker.account()
            acct = {"balance": a.balance, "equity": a.equity, "margin_free": a.margin_free, "currency": a.currency,
                    "login": a.login, "server": a.server, "is_demo": a.is_demo, "leverage": a.leverage}
        except Exception as e:  # noqa: BLE001
            acct = {"error": str(e)}
        rs = self.store.get("risk_state") or {}
        eq = (acct or {}).get("equity")
        pnl_today = (eq - rs["day_start_equity"]) if eq is not None and rs.get("day_start_equity") else 0.0
        pnl_week = (eq - rs["week_start_equity"]) if eq is not None and rs.get("week_start_equity") else 0.0
        try:
            n_open = len(self.broker.positions(None))
        except Exception:  # noqa: BLE001
            n_open = 0
        return {"running": self.running, "paused": self.paused, "halted": self.halted, "halt_reason": self.halt_reason,
                "algo_trading_off": self.algo_off, "account_doubt": self.account_doubt,
                "mode": "auto", "auto_trading": self.auto_trading, "simulation": self.simulation,
                "trading_allowed": self.trading_allowed,
                "broker": {"name": self.broker.name, "connected": self.broker.is_connected(),
                           "error": getattr(self.broker, "last_error", "")},
                "quantower": {"connected": self.orderflow.connected, "symbols": list(self.orderflow.all().keys())},
                "telegram": {"enabled": self.telegram.enabled, "connected": self.telegram.connected,
                             "sent": self.telegram.sent, "error": self.telegram.last_error},
                "calendar": {"events": len(self.calendar.events), "error": self.calendar.error},
                "account": acct, "pnl_today": round(pnl_today, 2), "pnl_week": round(pnl_week, 2),
                "open_positions": n_open, "symbols": self.symbols, "no_trade": sorted(self.no_trade),
                "evening": self.evening, "reopen": self.reopen,
                "scan_tfs": self.scan_tfs,
                "families": {k: v["label"] for k, v in FAMILIES.items()},
                "discipline": self.discipline.summary(), "scan": self.scan_stats,
                "active_mode": self.active.summary(),
                "macro": {"usd": self.macro.usd, "risk": self.macro.risk, "text": self.macro.text},
                "guardian": self.guardian.snapshot(), "version": code_version(),
                "last_cycle": self.last_cycle.isoformat() if self.last_cycle else None,
                "clock": self.clock().isoformat(), "started_at": self.started_at.isoformat(),
                "cycle_errors": self.cycle_errors}

    # ---------- Telegram ----------
    def _wire_telegram(self) -> None:
        tg = self.telegram
        cur = lambda: (self.broker.account().currency if self.broker.is_connected() else "")  # noqa: E731
        tg.handlers = {
            "/start": lambda a: fmt.status_msg(self.status()),
            "/help": lambda a: ("Agent IA Forex — /status /positions /performance /pause /resume /reset /auto /go "
                                "/stop /close /soir /reprise /utilisateurs"),
            "/status": lambda a: fmt.status_msg(self.status()),
            "/positions": lambda a: fmt.positions_msg(self.broker.positions(None), cur()),
            "/performance": lambda a: fmt.performance_msg(self.performance(), cur()),
            "/pause": lambda a: self.pause("telegram"),
            "/resume": lambda a: self.resume("telegram"),
            "/reset": lambda a: self.reset_safety("telegram"),
            "/auto": lambda a: self.set_auto(a[0].lower() == "on", "telegram") if a
            else f"Exécution auto : {'ON' if self.auto_trading else 'OFF'} (/auto on|off)",
            "/go": lambda a: self.force_best("telegram"),
            "/stop": lambda a: self.emergency_stop(True, "telegram"),
            "/close": lambda a: self.close_position(int(a[0]), "telegram") if a else "Usage : /close <ticket>",
            "/soir": lambda a: self.set_evening(a[0].lower() == "on", "telegram") if a
            else f"Petits gains le soir (jusqu'à 21 h 30) : {'ON' if self.evening else 'OFF'} (/soir on|off)",
            "/reprise": lambda a: self.set_reopen(a[0].lower() == "on", "telegram") if a
            else (f"Reprise d'une position fermée à la main en gain : {'ON' if self.reopen else 'OFF'} "
                  "(/reprise on|off)"),
        }
        tg.on_security = lambda m: self._event("sécurité", m, "warning")
        if hasattr(tg, "load_members"):
            tg.load_members(self.store.get("telegram_members"))

            def members_changed(members: dict) -> None:
                self.store.set("telegram_members", members)
                self._event("sécurité", f"Utilisateurs Telegram mis à jour : {len(members)} membre(s) en plus du propriétaire")
            tg.on_members_change = members_changed
