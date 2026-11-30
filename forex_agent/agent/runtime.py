"""Orchestrateur de l'agent : boucle continue, modes manuel/automatique, exécution, suivi, sécurité.

Cycle : connexion -> état du compte -> limites de risque -> gestion des positions -> analyse des paires
-> décision -> Risk Engine -> notification / validation / exécution vérifiée -> journalisation.
"""
from __future__ import annotations

import logging
from collections import Counter
import threading
import time
import traceback
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from ..analysis.features import HTF_FOR, build_features
from ..analysis.orderflow import OrderFlowStore
from ..brain.decision import DecisionEngine
from ..brain.hunter import ENTER, FINAL, SKIP, HunterConfig, Opportunity, OpportunityHunter, m5_context
from ..data.calendar import EconomicCalendar
from ..execution.broker import Broker
from ..models import OrderRequest, Signal
from ..notify import formatter as fmt
from ..notify.telegram import TelegramBot
from ..performance.metrics import compute
from ..risk.engine import RiskConfig, RiskEngine, RiskState
from ..storage.db import Store
from ..symbols import fx_market_open
from . import profiles as prof
from ..strategies.base import FeatureView

log = logging.getLogger("agent")


def _now() -> datetime:
    return datetime.now(timezone.utc)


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
    def __init__(self, broker: Broker, store: Store, engine: DecisionEngine, model_info: dict,
                 risk: RiskEngine | None = None, telegram: TelegramBot | None = None,
                 orderflow: OrderFlowStore | None = None, calendar: EconomicCalendar | None = None,
                 symbols: list[str] | None = None, entry_tf: str = "H1", loop_seconds: float = 20.0,
                 mode: str = "manual", auto_trading: bool = False, magic: int = 770077,
                 be_trigger_r: float = 1.0, be_lock_r: float = 0.1, sim_minutes_per_cycle: int = 0,
                 backup_dir: str = "backups", backup_every_hours: float = 24.0, hunter_enabled: bool = True,
                 scan_tfs: list[str] | None = None, hunter_config: HunterConfig | None = None,
                 hunter_strategies: list | None = None, hunter_perf: dict | None = None, trading_allowed: bool = True):
        self.broker, self.store, self.engine, self.model_info = broker, store, engine, model_info
        self.risk = risk or RiskEngine(RiskConfig(**(store.get("risk_config") or {})))
        self.telegram = telegram or TelegramBot(None, [])
        self.orderflow = orderflow or OrderFlowStore()
        self.calendar = calendar or EconomicCalendar(None)
        self.symbols, self.entry_tf, self.loop_seconds = symbols or ["EURUSD"], entry_tf, loop_seconds
        self.magic, self.be_trigger_r, self.be_lock_r = magic, be_trigger_r, be_lock_r
        self.sim_minutes = sim_minutes_per_cycle
        self.backup_dir, self.backup_every = Path(backup_dir), backup_every_hours * 3600
        st = store.get("runtime") or {}
        self.mode = st.get("mode", mode)
        self.auto_trading = st.get("auto_trading", auto_trading)
        self.paused = st.get("paused", False)
        self.halted = st.get("halted", False)
        self.halt_reason = st.get("halt_reason", "")
        self.running = False
        self.lock = threading.RLock()
        self.pending: dict[str, Signal] = {}
        self.decisions: dict[str, dict] = {}
        self.features_cache: dict[str, pd.DataFrame] = {}
        self.last_bar: dict[str, Any] = {}
        self.last_cycle: datetime | None = None
        self.cycle_errors = 0
        self.broker_was_connected = False
        self._last_equity_snap = 0.0
        self._last_backup = time.time()
        self._block_notified: dict[tuple, datetime] = {}
        self._conn_alert_at: float | None = None
        self._qt_up = False
        # Opportunity Hunter : toutes paires x unités de temps x stratégies, classement global, timing
        self.hunter_enabled = hunter_enabled
        self.scan_tfs = list(scan_tfs or ["M5", "M15", "H1"])
        self.hunter = OpportunityHunter(hunter_strategies or engine.strategies,
                                        hunter_perf if hunter_perf is not None else engine.perf,
                                        hunter_config or HunterConfig(), getattr(engine, "meta", None), legacy_tf=entry_tf)
        self.hunter_base = self.hunter.cfg
        self.profile = prof.resolve(st.get("profile"))
        self.hunter.cfg = replace(self.hunter_base, **prof.PROFILES[self.profile]["hunter"])
        self.trading_allowed = trading_allowed  # faux : compte réel sans version validée -> observation seulement
        self.board: dict[str, Opportunity] = {}
        self._board_view: list[dict] = []
        self._hh: dict | None = None
        self._thought_last: dict[str, tuple] = {}  # dernière décision journalisée par opportunité
        self._data_alerts: dict[tuple[str, str], float] = {}
        self.hunt_hourly: dict[str, dict] = store.get("hunt_hourly") or {}
        self.tf_features: dict[tuple[str, str], FeatureView] = {}
        self.tf_last_bar: dict[tuple[str, str], Any] = {}
        self.hunt_stats: dict[str, Any] = {}
        self._wait_notified: set[str] = set()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self.started_at = _now()
        self._wire_telegram()

    @property
    def simulation(self) -> bool:
        return bool(getattr(self.broker, "is_simulation", False))

    def clock(self) -> datetime:
        m = getattr(self.broker, "market", None)
        return m.now.to_pydatetime() if m is not None else _now()

    # ---------- persistance de l'état ----------
    def _persist(self) -> None:
        self.store.set("runtime", {"mode": self.mode, "auto_trading": self.auto_trading, "paused": self.paused,
                                   "halted": self.halted, "halt_reason": self.halt_reason,
                                   "profile": getattr(self, "profile", "prudent")})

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
        bv = self.store.get("brain_version")
        if bv != "adaptatif-3":
            # première mise en route du cerveau adaptatif : profil adaptatif ; ensuite, le profil choisi est conservé
            # et seule sa géométrie de risque est réappliquée (nouvelles limites : indices)
            self.set_profile(prof.DEFAULT if bv is None else self.profile, "mise à jour (cerveau adaptatif)")
            self.store.set("brain_version", "adaptatif-3")
        missing = list(getattr(self.broker, "missing_symbols", []) or [])
        if missing:
            self.symbols = [x for x in self.symbols if x not in missing]
            self._event("connexion", f"Introuvable(s) chez le broker, ignoré(s) : {', '.join(missing)}. Dans MT5 (Market "
                                     "Watch → clic droit → Symbols), cherche le nom exact puis ajoute dans .env : "
                                     'FXA_MT5_SYMBOL_MAP={"NAS100":"<nom chez le broker>"}', "warning", notify=True)
        self.hunter.learner.rebuild(self.store.trades(status="closed", limit=5000, source="agent"))
        stale = self.store.expire_pending("redémarrage de l'agent")
        if stale:
            self._event("signal", f"{stale} signal(s) en attente de validation expiré(s) : l'agent a redémarré")
        state = (f", ⛔ entrées bloquées : {self.halt_reason}" if self.halted else ", ⏸ en pause" if self.paused else "")
        prio = self.hunter.cfg.priority_symbols
        hunter = (f", Hunter {'/'.join(self.scan_tfs)}, profil {prof.PROFILES[self.profile]['label']}"
                  + (f", priorité {' + '.join(prio)}" if prio else "") if self.hunter_enabled else ", Hunter désactivé")
        self._event("system", f"Agent démarré (broker {self.broker.name} {'connecté ✅' if ok else 'NON connecté ❌'}, "
                              f"mode {self.mode}, auto {'ON' if self.auto_trading else 'OFF'}, "
                              f"modèle {self.model_info.get('version') or 'aucun'} [{self.model_info.get('status') or '-'}]"
                              f"{hunter}{state})", notify=True)
        if background:
            self._thread = threading.Thread(target=self._loop, name="agent-loop", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self.running = False
        self._stop.set()
        self._event("system", "Agent arrêté", notify=True)

    def connect(self) -> bool:
        """Connexion avec alertes : une alerte par panne (au démarrage ou en cours), rappel horaire, retour annoncé."""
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
            # Rejeu : l'horloge simulée se fige tant qu'un signal attend la validation humaine
            if self.sim_minutes and hasattr(self.broker, "market") and not self.pending:
                self.broker.market.advance(self.sim_minutes)
            self._stop.wait(max(0.2, self.loop_seconds - (time.time() - t0)))

    # ---------- cycle ----------
    def cycle(self) -> None:
        with self.lock:
            if not self.broker.is_connected() and not self.connect():
                return
            acct = self.broker.account()
            self._risk_limits(acct)
            self.manage_positions(acct)
            self.sync_broker()
            self._expire_pending()
            self.calendar.refresh()
            self._watch_quantower()
            for sym in self.symbols:
                try:
                    self.analyze_symbol(sym, act=not self.hunter_enabled)
                except Exception as e:  # noqa: BLE001
                    self._event("analyse", f"{sym} : {e}", "warning")
            if self.hunter_enabled:
                # apprentissage en direct : les trades réels clôturés mettent à jour la confiance de chaque stratégie
                self.hunter.learner.rebuild(self.store.trades(status="closed", limit=5000, source="agent"))
                self.hunt()
            if time.time() - self._last_equity_snap > (60 if not self.simulation else 0):
                a = self.broker.account()
                self.store.snapshot_equity(a.balance, a.equity)
                self._last_equity_snap = time.time()
            if time.time() - self._last_backup > self.backup_every and "sqlite" in str(self.store.engine.url):
                try:
                    self.store.prune_events("réflexion", 30)  # journal de réflexion : 30 jours
                    self.store.backup(self.backup_dir / f"agent-{_now():%Y%m%d-%H%M}.db")
                    self._last_backup = time.time()
                except Exception as e:  # noqa: BLE001
                    self._event("sauvegarde", f"Sauvegarde impossible : {e}", "warning")
            self.last_cycle = _now()
            self.store.set("heartbeat", {"ts": self.last_cycle.isoformat(), "sim_time": self.clock().isoformat()})

    def _risk_limits(self, acct) -> None:
        now = self.clock()
        rs = self.store.get("risk_state") or {}
        day, week = now.strftime("%Y-%m-%d"), "%d-W%02d" % now.isocalendar()[:2]
        if rs.get("day") != day:
            rs["day"], rs["day_start_equity"] = day, acct.equity
            if self.paused and self.halt_reason.startswith("Limite journalière"):
                self.paused, self.halted, self.halt_reason = False, False, ""
                self._event("risque", "Nouvelle journée : reprise des entrées après limite journalière", notify=True)
        if rs.get("week") != week:
            rs["week"], rs["week_start_equity"] = week, acct.equity
            if self.halted and self.halt_reason.startswith("Limite hebdomadaire"):
                # la pause venait de la limite : elle est levée avec elle (sinon l'agent resterait bloqué indéfiniment)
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
                self._halt(f"Drawdown maximal atteint ({dd:.2f}%) : intervention manuelle requise")
            elif w >= c.max_weekly_loss_pct:
                self._halt(f"Limite hebdomadaire atteinte ({w:.2f}%)")
            elif d >= c.max_daily_loss_pct:
                self._halt(f"Limite journalière atteinte ({d:.2f}%)")

    def _watch_quantower(self) -> None:
        """Alerte quand le flux Quantower démarre ou s'interrompt (au-delà de 30 s sans donnée)."""
        up = self.orderflow.connected
        if up and not self._qt_up:
            self._event("quantower", f"Flux order flow Quantower reçu ({', '.join(sorted(self.orderflow.all()))})", notify=True)
        elif not up and self._qt_up:
            self._event("quantower", "Flux Quantower interrompu : l'agent repasse sur les proxys de volume", "warning",
                        notify=True)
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

    # ---------- analyse ----------
    def analyze_symbol(self, sym: str, act: bool = True) -> dict | None:
        htf = HTF_FOR[self.entry_tf]
        entry = self.broker.bars(sym, self.entry_tf, 700)
        if len(entry) < 300:
            return None
        if self.last_bar.get(sym) == entry.index[-1] and sym in self.decisions:
            return self.decisions[sym]  # bougie déjà analysée : rien de nouveau
        frames = [(tf, self.broker.bars(sym, tf, 400)) for tf in htf]
        f = build_features(entry, frames, self.entry_tf)
        self.features_cache[sym] = f
        F = FeatureView(f)
        i = F.n - 1
        bar_time = f.index[i]
        news = self.calendar.block_reason(sym, self.clock())
        dec = self.engine.decide(sym, F, i, self.entry_tf, orderflow=self.orderflow.get(sym), news_block=news,
                                 now=self.clock())
        d = dec.to_dict()
        d["bar_time"] = bar_time.isoformat()
        self.decisions[sym] = d
        if self.last_bar.get(sym) == bar_time:
            return d  # une seule décision par bougie clôturée
        self.last_bar[sym] = bar_time
        if dec.signal is not None and act:
            self.store.log("décision", f"{sym} : opportunité {dec.signal.strategy} {dec.signal.direction} "
                                       f"(score {dec.signal.score:.0f})", data={"explanation": dec.explanation})
            if not self.paused and not self.halted:
                self.process_signal(dec.signal)
            else:
                self.store.save_signal(dec.signal, "ignored", "pause", mode=self.mode)
        return d

    def process_signal(self, sig: Signal) -> dict:
        tick = self.broker.tick(sig.symbol)
        acct = self.broker.account()
        positions = self.broker.positions(None)  # le risque se mesure sur tout le compte, ordres externes compris
        recent = list(self.pending.values()) + [self._sig_obj(r) for r in self.store.signals(30) if r["status"] in ("executed", "approved")]
        news = self.calendar.block_reason(sig.symbol, self.clock())
        rd = self.risk.evaluate(sig, acct, positions, tick, self.risk_state(), self.broker.value_per_price_unit,
                                recent=recent, spec=self.broker.symbol_spec(sig.symbol), news_block=news,
                                now=self.clock())
        sig.volume, sig.risk_amount, sig.risk_pct = rd.volume, rd.risk_amount, rd.risk_pct
        if not rd.approved:
            self.store.save_signal(sig, "blocked", "risk_engine", rd.checks, self.mode)
            self._event("risque", f"{sig.symbol} {sig.direction} refusé : " + " | ".join(rd.rejections), "warning")
            key = (sig.symbol, sig.direction, sig.strategy)
            last = self._block_notified.get(key)
            if sig.score >= 70 and (last is None or (self.clock() - last) > timedelta(hours=6)):
                self._block_notified[key] = self.clock()
                self.telegram.send(fmt.rejected_msg(sig.symbol, sig.direction, rd.rejections, self.simulation))
            return {"status": "blocked", "reasons": rd.rejections}
        if self.mode == "auto" and self.auto_trading:
            self.store.save_signal(sig, "approved", "auto", rd.checks, self.mode)
            self.telegram.send(fmt.signal_msg(sig, acct.currency, "auto", self.simulation))
            return self.execute(sig)
        sig.status = "pending"
        self.pending[sig.id] = sig
        self.store.save_signal(sig, "pending", "agent", rd.checks, self.mode)
        self.telegram.send(fmt.signal_msg(sig, acct.currency, "manual", self.simulation),
                           buttons=[[("✅ Valider", f"approve:{sig.id}"), ("❌ Refuser", f"reject:{sig.id}")]])
        self._event("signal", f"{sig.symbol} {sig.direction} {sig.strategy} en attente de validation")
        return {"status": "pending", "id": sig.id}

    @staticmethod
    def _sig_obj(r: dict) -> Signal:
        s = Signal(r["symbol"], r["timeframe"], r["direction"], r["strategy"], r["entry"], r["sl"], r["tp"],
                   r["score"] or 0, r["probability"] or 0, r["rr"] or 0, r["ev_r"] or 0, r["regime"] or "",
                   r["reasons"] or [], r["explanation"] or "", id=r["id"],
                   created_at=datetime.fromisoformat(r["created_at"]))
        s.status = r["status"]
        return s

    # ---------- validation humaine ----------
    def approve(self, sid: str, by: str = "user") -> dict:
        with self.lock:
            sig = self.pending.pop(sid, None)
            if sig is None:
                return {"ok": False, "message": "Signal introuvable ou déjà traité"}
            if sig.expired(self.clock()):
                self.store.update_signal(sid, status="expired")
                return {"ok": False, "message": "Signal expiré"}
            # Re-contrôle complet du risque au prix courant
            tick = self.broker.tick(sig.symbol)
            rd = self.risk.evaluate(sig, self.broker.account(), self.broker.positions(None), tick,
                                    self.risk_state(), self.broker.value_per_price_unit,
                                    spec=self.broker.symbol_spec(sig.symbol), now=self.clock(),
                                    news_block=self.calendar.block_reason(sig.symbol, self.clock()))
            if not rd.approved:
                self.store.save_signal(sig, "blocked", f"risk_engine (validation {by})", rd.checks, self.mode)
                return {"ok": False, "message": "Refusé par le Risk Engine : " + " | ".join(rd.rejections)}
            sig.volume, sig.risk_amount, sig.risk_pct = rd.volume, rd.risk_amount, rd.risk_pct
            self.store.save_signal(sig, "approved", by, rd.checks, self.mode)
            self._event("signal", f"{sig.symbol} {sig.direction} validé par {by}")
            res = self.execute(sig)
            return {"ok": res.get("status") == "executed", **res}

    def reject(self, sid: str, by: str = "user") -> dict:
        with self.lock:
            sig = self.pending.pop(sid, None)
            if sig is None:
                return {"ok": False, "message": "Signal introuvable ou déjà traité"}
            self.store.update_signal(sid, status="rejected", decided_by=by)
            self._event("signal", f"{sig.symbol} {sig.direction} refusé par {by}")
            return {"ok": True, "message": "Signal refusé"}

    def _expire_pending(self) -> None:
        now = self.clock()
        for sid, sig in list(self.pending.items()):
            if sig.expired(now):
                self.pending.pop(sid, None)
                self.store.update_signal(sid, status="expired")
                self._event("signal", f"{sig.symbol} {sig.direction} expiré sans validation")

    # ---------- exécution ----------
    def execute(self, sig: Signal) -> dict:
        req = OrderRequest(sig.symbol, sig.direction, sig.volume, sig.sl, sig.tp, magic=self.magic,
                           comment=f"fxa {sig.strategy[:12]} {sig.id[:6]}", signal_id=sig.id)
        res = self.broker.place_market(req)
        if not res.ok or not res.verified:
            self.store.update_signal(sig.id, status="failed")
            self._event("exécution", f"{sig.symbol} {sig.direction} échec : {res.message} (code {res.retcode})", "error")
            self.telegram.send(fmt.error_msg(sig.symbol, f"{res.message} (code {res.retcode})"))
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
                              mode=self.mode, broker=self.broker.name, analysis={"explanation": sig.explanation,
                              "reasons": sig.reasons, "score": sig.score, "probability": sig.probability,
                              "profile": self.profile},
                              market_conditions=sig.analysis, trail=sig.trail, events=[])
        self.store.update_signal(sig.id, status="executed", trade_ticket=res.ticket)
        self._event("exécution", f"{sig.symbol} {sig.direction} {res.volume:.2f} lot exécuté @ {res.price} "
                                 f"(ticket {res.ticket}, vérifié)")
        self.telegram.send(fmt.execution_msg(sig.symbol, sig.direction, res, self.simulation))
        chk = self.risk.check_slippage(spec, res.slippage_pips)
        if not chk.ok:
            self._event("sécurité", f"Slippage excessif sur {sig.symbol} : {chk.detail}", "warning", notify=True)
        return {"status": "executed", "ticket": res.ticket, "price": res.price, "volume": res.volume}

    # ---------- suivi des positions ----------
    def manage_positions(self, acct=None) -> None:
        positions = {p.ticket: p for p in self.broker.positions(None)}
        for t in self.store.trades(status="open"):
            tk = t["ticket"]
            if tk not in positions:
                self._record_close(t)
                continue
            if (t.get("source") or "agent") != "agent":
                continue  # ordre externe : suivi et notifié, jamais modifié par l'agent
            p = positions[tk]
            risk0 = abs(t["entry_price"] - t["sl_initial"])
            if risk0 <= 0:
                continue
            tick = self.broker.tick(p.symbol)
            px = tick.bid if p.direction == "BUY" else tick.ask
            prog = ((px - p.entry_price) if p.direction == "BUY" else (p.entry_price - px)) / risk0
            new_sl, what = None, ""
            if not t.get("be_done") and self.be_trigger_r > 0 and prog >= self.be_trigger_r and not t.get("trail"):
                lock = self.be_lock_r * risk0
                new_sl = p.entry_price + lock if p.direction == "BUY" else p.entry_price - lock
                what = "Break-even activé"
            trail = t.get("trail") or 0
            if trail > 0:
                cand = px - trail if p.direction == "BUY" else px + trail
                better = (cand > p.sl + 0.1 * risk0) if p.direction == "BUY" else (cand < p.sl - 0.1 * risk0)
                if better:
                    new_sl, what = cand, "Trailing stop"
            if new_sl is not None:
                new_sl = round(new_sl, self.broker.symbol_spec(p.symbol).digits)
                res = self.broker.modify(tk, new_sl, None)
                if res.ok:
                    self.store.update_trade(tk, sl=res.sl, be_done=1 if what.startswith("Break") else t.get("be_done", 0))
                    self.store.add_trade_event(tk, f"{what} : SL {res.sl}")
                    self._event("gestion", f"{p.symbol} #{tk} {what} -> SL {res.sl}")
                    self.telegram.send(fmt.modify_msg(p.symbol, tk, what, res.sl, res.tp, self.simulation))
                else:
                    self._event("gestion", f"{p.symbol} #{tk} modification refusée : {res.message}", "warning")

    def _record_close(self, t: dict) -> None:
        deal = self.broker.closed_deal(t["ticket"])
        if deal is None:
            return  # l'historique n'est pas encore disponible : nouvel essai au prochain cycle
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

    # ---------- Opportunity Hunter ----------
    def hunt(self) -> list[Opportunity]:
        """Scan continu : nouvelles bougies M5/M15/H1 -> opportunités ; évaluation au prix actuel ; classement
        global ; timing ; la meilleure opportunité exécutable est transmise au Risk Engine puis à l'exécution."""
        now = self.clock()
        t0 = time.time()
        new = 0
        new_ids: set[str] = set()
        prio = set(self.hunter.cfg.priority_symbols)
        for sym in self.symbols:
            for tf in self.scan_tfs:
                try:
                    bars = self.broker.bars(sym, tf, 600)
                except Exception as e:  # noqa: BLE001
                    self._data_alert(sym, tf, f"pas de bougies ({e})", sym in prio)
                    continue
                if len(bars) < 300:
                    self._data_alert(sym, tf, f"seulement {len(bars)} bougies disponibles (300 nécessaires)", sym in prio)
                    continue
                if self.tf_last_bar.get((sym, tf)) == bars.index[-1]:
                    continue
                try:
                    frames = [(h, self.broker.bars(sym, h, 400)) for h in HTF_FOR[tf]]
                    F = FeatureView(build_features(bars, frames, tf))
                except Exception as e:  # noqa: BLE001
                    self._event("hunter", f"{sym} {tf} : {e}", "warning")
                    continue
                self.tf_last_bar[(sym, tf)] = bars.index[-1]
                self.tf_features[(sym, tf)] = F
                keys = {o.key for o in self.board.values()}
                found = self.hunter.detect(sym, tf, F, F.n - 1, now)
                for o in found:
                    if o.key not in keys:
                        self.board[o.id] = o
                        new_ids.add(o.id)
                        new += 1
                if not found and sym in prio and tf != "M5":
                    # veille des instruments prioritaires : preuve qu'ils sont analysés même sans signal
                    regime = str(F["regime"][F.n - 1])
                    n_st = len([x for x in self.hunter.strategies if x.enabled])
                    self.store.log("réflexion", f"{sym} {tf} · régime {regime} — nouvelle bougie de {bars.index[-1]:%H:%M} UTC "
                                               f"analysée ({n_st} stratégies) : aucune configuration → rien à faire",
                                   data={"symbol": sym, "tf": tf, "regime": regime, "outcome": "veille", "decision": ""})
        for o in self.board.values():
            if o.status not in FINAL and now > o.expires_at:
                o.status, o.status_reason = "expirée", "fenêtre de validité dépassée"
        live = [o for o in self.board.values() if o.status not in FINAL]
        acct = self.broker.account()
        risk_amt = acct.equity * self.risk.cfg.risk_per_trade_pct / 100
        ticks: dict[str, Any] = {}
        for o in live:
            try:
                if o.symbol not in ticks:
                    ticks[o.symbol] = self.broker.tick(o.symbol)
                t = ticks[o.symbol]
                spec = self.broker.symbol_spec(o.symbol)
                vpu = self.broker.value_per_price_unit(spec, t.bid)
                ctx = m5_context(self.tf_features.get((o.symbol, "M5")))
                self.hunter.evaluate(o, t.bid, t.ask, spec, vpu, risk_amt, self.orderflow.get(o.symbol), ctx, now=now)
            except Exception as e:  # noqa: BLE001
                o.status, o.status_reason = "rejetée", f"évaluation impossible : {e}"
        ranked = self.hunter.rank(live)
        acted = 0
        elig = {o.id: self.hunter.eligible(o) for o in ranked}
        blocked = (f"arrêt de sécurité ({self.halt_reason})" if self.halted else "agent en pause" if self.paused
                   else "observation seulement : compte réel sans version validée" if not self.trading_allowed else "")
        positions = self.broker.positions(None) if not blocked else []
        for o in ranked:
            okk, why = elig[o.id]
            if not okk:
                o.status_reason = why
                continue
            if o.timing == SKIP:
                continue
            if blocked:
                o.status_reason = f"entrées bloquées : {blocked}"
                continue
            if acted >= self.hunter.cfg.max_new_per_round:
                o.status_reason = "une entrée par cycle : réévaluée au cycle suivant"
                continue
            if o.timing != ENTER:  # meilleure opportunité, mais le timing n'est pas bon : surveillance
                o.status = "surveillée"
                if o.rank == 1 and o.id not in self._wait_notified:
                    self._wait_notified.add(o.id)
                    self.telegram.send(fmt.waiting_msg(o, self.simulation))
                continue
            sig = self.hunter.to_signal(o, len(ranked), len(self.symbols), self.scan_tfs, now)
            t = ticks[o.symbol]
            dry = self.risk.evaluate(sig, acct, positions, t, self.risk_state(), self.broker.value_per_price_unit,
                                     spec=self.broker.symbol_spec(o.symbol), now=now,
                                     news_block=self.calendar.block_reason(o.symbol, now))
            if not dry.approved:
                o.status, o.status_reason = "rejetée", "Risk Engine : " + " | ".join(dry.rejections[:2])
                continue
            self.store.log("hunter", f"Sélection n°{o.rank}/{len(ranked)} : {o.symbol} {o.direction} {o.strategy}@{o.tf} "
                                     f"EV {o.ev_now:+.2f}R", data={"explanation": sig.explanation})
            res = self.process_signal(sig)
            o.status = {"executed": "exécutée", "pending": "en attente de validation"}.get(res.get("status"), "rejetée")
            o.status_reason = res.get("message", "") or (
                "Risk Engine : " + " | ".join(res.get("reasons", [])[:2]) if res.get("reasons") else "")
            acted += 1
        self._track_hour(now, new_ids, live, ranked, elig)
        self._journal(live)
        # conserve 6 h d'historique du tableau pour l'affichage
        cutoff = now - timedelta(hours=6)
        self.board = {k: o for k, o in self.board.items() if o.status not in FINAL or o.detected_at >= cutoff}
        self._board_view = self._board_snapshot()  # remplacement atomique : l'API ne lit jamais un classement en cours
        self.hunt_stats = {"at": now.isoformat(), "new": new, "live": len(ranked), "scan_tfs": self.scan_tfs,
                           "market_open": self.simulation or fx_market_open(now),
                           "pairs": len(self.symbols), "strategies": len([s for s in self.hunter.strategies if s.enabled]),
                           "duration_ms": int(1000 * (time.time() - t0)), "acted": acted}
        return ranked

    # ---------- réflexion de l'IA (journal lisible des décisions) ----------
    def _journal(self, live: list[Opportunity]) -> None:
        """Une entrée par décision : à la première évaluation d'une opportunité, puis à chaque changement d'issue."""
        for o in live:
            state = (o.status, o.decision, self._reason_category(o) if o.status not in FINAL else "")
            if self._thought_last.get(o.id) == state:
                continue
            first = o.id not in self._thought_last
            self._thought_last[o.id] = state
            outcome = self._outcome(o)
            if not first and outcome == "écartée":
                continue  # une opportunité écartée ne se répète pas tant que rien ne change vraiment
            self.store.log("réflexion", self._thought_text(o), data={
                "symbol": o.symbol, "tf": o.tf, "strategy": o.strategy, "direction": o.direction, "regime": o.regime,
                "decision": o.decision, "outcome": outcome, "confidence": round(o.p_edge, 3), "ev": round(o.ev_now, 3),
                "hist_ev": round(o.ev_hist, 3), "hist_n": o.n_hist, "live_n": o.n_live, "theta": round(o.theta, 3),
                "size": round(o.risk_frac, 2), "cost": round(o.cost_r_now, 3), "status": o.status,
                "reason": o.status_reason, "signals": o.reasons[:4]})
        alive = {o.id for o in live}
        self._thought_last = {k: v for k, v in self._thought_last.items() if k in alive or k in self.board}

    def _data_alert(self, sym: str, tf: str, why: str, priority: bool) -> None:
        """Données manquantes : signalées au plus une fois par heure et par instrument × unité de temps."""
        key, now = (sym, tf), time.time()
        if now - self._data_alerts.get(key, 0) < 3600:
            return
        self._data_alerts[key] = now
        self._event("hunter", f"{sym} {tf} : {why}", "warning")
        if priority:
            self.store.log("réflexion", f"{sym} {tf} — ⚠ impossible d'analyser : {why}",
                           data={"symbol": sym, "tf": tf, "outcome": "données", "decision": ""})

    @staticmethod
    def _outcome(o: Opportunity) -> str:
        if o.status == "exécutée":
            return "ordre"
        if o.status == "en attente de validation":
            return "validation"
        if o.timing == SKIP or o.decision == "écartée" or (o.status_reason or "").startswith("frais"):
            return "écartée"
        if (o.status_reason or "").startswith("Risk Engine"):
            return "risque"
        return "bloquée" if o.status_reason else "attente"

    def _thought_text(self, o: Opportunity) -> str:
        hist = f"historique {o.ev_hist:+.2f} R sur {o.n_hist} trades" if o.n_hist else "aucun historique"
        live = (f"{o.n_live} trade(s) réel(s) à {o.live_mean_r:+.2f} R" if o.n_live and o.live_mean_r is not None
                else "aucun trade réel")
        head = f"{o.symbol} {o.direction} · {o.strategy} {o.tf} · régime {o.regime}"
        if o.timing == SKIP:
            return f"{head} — {o.timing_reason} → IGNORÉE"
        belief = (f"{hist} · {live} → espérance {o.ev_now:+.2f} R, confiance {o.p_edge:.0%}, "
                  f"frais {o.cost_r_now:.0%} du risque")
        draw = f" · tirage {o.theta:+.2f} R" if self.hunter.cfg.mode == "adaptive" else ""
        if o.decision == "écartée" or (o.status_reason or "").startswith("frais"):
            return f"{head} — {belief}{draw} → ÉCARTÉE : {o.status_reason}"
        verdict = f"{o.decision.upper()} (taille {o.risk_frac:.0%} du risque max)"
        if o.status == "exécutée":
            end = f" → ✅ ordre exécuté {o.status_reason}".rstrip()
        elif o.status == "en attente de validation":
            end = " → en attente de ta validation"
        elif o.status_reason:
            end = f" → ⛔ {o.status_reason}"
        else:
            end = ""
        return f"{head} — {belief}{draw} → {verdict}{end}"

    def force_best(self, by: str = "user") -> str:
        """Ordre de test à la demande : la meilleure opportunité vivante, taille minimale, Risk Engine inchangé."""
        with self.lock:
            live = [o for o in self.board.values() if o.status not in FINAL and o.timing != SKIP and o.status != "rejetée"
                    and o.ev_now > -9]
            if not live:
                return ("Aucune opportunité vivante en ce moment (marché calme, fermé, ou spreads trop larges) : "
                        "réessaie dans quelques minutes.")
            cap = self.hunter.cfg.max_cost_r
            live.sort(key=lambda o: (not (cap and o.cost_r_now > cap), o.ev_now, o.p_edge), reverse=True)
            last = ""
            for o in live[:5]:
                o.risk_frac = self.hunter.cfg.risk_floor  # taille minimale
                o.decision = o.decision if o.decision != "écartée" else "tester"
                sig = self.hunter.to_signal(o, len(live), len(self.symbols), self.scan_tfs, self.clock())
                sig.explanation = f"Ordre de test demandé par {by} (meilleure opportunité du moment, taille minimale). " + sig.explanation
                res = self.process_signal(sig)
                if res.get("status") in ("executed", "pending"):
                    done = res["status"] == "executed"
                    o.status = "exécutée" if done else "en attente de validation"
                    o.status_reason = f"ordre de test demandé par {by}"
                    self.store.log("réflexion", f"{o.symbol} {o.direction} · {o.strategy} {o.tf} · régime {o.regime} — ordre de TEST "
                                               f"demandé par {by} : meilleure opportunité du moment (espérance {o.ev_now:+.2f} R, "
                                               f"confiance {o.p_edge:.0%}), taille minimale → "
                                               + ("✅ ordre exécuté" if done else "en attente de ta validation"),
                                   data={"symbol": o.symbol, "tf": o.tf, "strategy": o.strategy, "direction": o.direction,
                                         "decision": "test manuel", "outcome": "ordre" if done else "validation",
                                         "confidence": round(o.p_edge, 3), "ev": round(o.ev_now, 3), "size": o.risk_frac})
                    return (f"{'✅ Ordre de test exécuté' if done else '⏳ Ordre de test en attente de validation'} : "
                            f"{o.symbol} {o.direction} ({o.strategy} {o.tf}), taille minimale. Suivi sur Telegram.")
                last = " | ".join(res.get("reasons", [])[:2]) or res.get("message", "")
            return f"Aucune des meilleures opportunités n'a passé le Risk Engine : {last}"

    def behaviour(self) -> dict[str, Any]:
        """Comportement de l'agent face à ses limites : l'agent exagère-t-il ?"""
        c = self.risk.cfg
        try:
            acct = self.broker.account()
            eq = acct.equity
            positions = self.broker.positions(None)
            open_risk = sum(self.risk.position_risk(p, self.broker.value_per_price_unit) for p in positions if p.sl)
        except Exception:  # noqa: BLE001
            return {"error": "broker indisponible"}
        rs = self.store.get("risk_state") or {}
        day = 100 * (rs.get("day_start_equity", eq) - eq) / rs.get("day_start_equity", eq) if rs.get("day_start_equity") else 0.0
        week = 100 * (rs.get("week_start_equity", eq) - eq) / rs.get("week_start_equity", eq) if rs.get("week_start_equity") else 0.0
        dd = 100 * (rs.get("peak_equity", eq) - eq) / rs.get("peak_equity", eq) if rs.get("peak_equity") else 0.0
        today = self.clock().date()
        trades = [t for t in self.store.trades(limit=1000, source="agent") if t.get("open_time")]

        def dec(t: dict) -> str:
            return (((t.get("market_conditions") or {}).get("hunter") or {}).get("decision")) or "autre"
        opened_today = [t for t in trades if datetime.fromisoformat(t["open_time"]).date() == today]
        week_ago = self.clock() - timedelta(days=7)
        closed = [t for t in trades if t.get("status") == "closed" and t.get("pnl") is not None
                  and datetime.fromisoformat(t["close_time"]) >= week_ago]
        by_dec: dict[str, dict] = {}
        for t in closed:
            b = by_dec.setdefault(dec(t), {"n": 0, "net": 0.0, "sum_r": 0.0})
            b["n"] += 1
            b["net"] += t["pnl"]
            b["sum_r"] += t.get("pnl_r") or 0.0
        for b in by_dec.values():
            b["net"] = round(b["net"], 2)
            b["mean_r"] = round(b["sum_r"] / b["n"], 2) if b["n"] else None
        hourly = self.hunter_hourly(24)

        def gauge(label: str, value: float, limit: float, unit: str = "%", hint: str = "") -> dict:
            ratio = value / limit if limit else 0.0
            return {"label": label, "value": round(value, 2), "limit": limit, "unit": unit, "ratio": round(ratio, 3),
                    "level": "ok" if ratio < 0.5 else "warn" if ratio < 0.8 else "alert", "hint": hint}
        gauges = [
            gauge("Perte du jour", max(day, 0.0), c.max_daily_loss_pct, hint="pause automatique jusqu'au lendemain"),
            gauge("Perte de la semaine", max(week, 0.0), c.max_weekly_loss_pct, hint="pause jusqu'à la semaine suivante"),
            gauge("Baisse depuis le plus haut", max(dd, 0.0), c.max_drawdown_pct, hint="arrêt, réinitialisation manuelle"),
            gauge("Risque ouvert", 100 * open_risk / eq if eq else 0.0, c.max_total_risk_pct, hint="somme des stops"),
            gauge("Positions ouvertes", float(len(positions)), float(c.max_open_positions), unit=""),
        ]
        worst = max((g["ratio"] for g in gauges), default=0.0)
        verdict = ("bloqué par sécurité" if self.halted else "en pause" if self.paused
                   else "à surveiller" if worst >= 0.8 else "soutenu" if worst >= 0.5 else "normal")
        sizes = [t.get("risk_pct") or 0.0 for t in opened_today]
        return {"verdict": verdict, "gauges": gauges,
                "today": {"orders": len(opened_today), "by_decision": dict(Counter(dec(t) for t in opened_today)),
                          "avg_risk_pct": round(sum(sizes) / len(sizes), 3) if sizes else None,
                          "orders_last_hour": hourly[0]["accepted"] if hourly else 0,
                          "orders_24h": sum(h["accepted"] for h in hourly)},
                "week_by_decision": by_dec, "profile": self.profile, "mode": self.hunter.cfg.mode}

    def _reason_category(self, o: Opportunity) -> str:
        """Motif normalisé (agrégeable) pour lequel une opportunité n'a pas donné d'ordre."""
        r = o.status_reason or ""
        if o.timing == SKIP:
            tr = o.timing_reason or ""
            return ("signal qui échoue (le prix va vers le stop)" if "vers le stop" in tr else
                    "trop tard (le prix est parti vers l'objectif)" if "trop tard" in tr else
                    "signal périmé" if "périmé" in tr else "prix trop près du stop (ou au-delà de l'objectif)")
        if r.startswith("entrées bloquées"):
            return r[:120]
        if r.startswith("frais"):
            return "frais trop lourds pour ce stop (> 10 % du risque)"
        if "observée seulement" in r:
            return "unité de temps observée seulement (M5)"
        if r.startswith("non retenue à ce tirage"):
            return "non retenue au tirage (stratégie peu sûre pour l'instant)"
        if r.startswith("confiance"):
            return "confiance insuffisante (profil prudent)"
        if "conflit" in r or "inverse" in r:
            return "conflit de sens sur la paire"
        if r.startswith("Risk Engine"):
            return "Risk Engine : " + r[len("Risk Engine : "):].split(":")[0].strip()
        if r.startswith("une entrée par cycle"):
            return "limite d'entrées par cycle (reprise au cycle suivant)"
        if r.startswith("évaluation impossible"):
            return "évaluation impossible (données)"
        if o.timing and o.timing != ENTER:
            return f"timing : {o.timing}"
        return r[:80] or "surveillée"

    def _track_hour(self, now: datetime, new_ids: set[str], live: list[Opportunity], ranked: list[Opportunity],
                    elig: dict[str, tuple[bool, str]]) -> None:
        """Compteurs par heure (opportunités uniques) : détectées, classées, éligibles, acceptées, ignorées + motifs."""
        key = now.strftime("%Y-%m-%d %H:00")
        h = self._hh
        if h is None or h["hour"] != key:
            h = self._hh = {"hour": key, "detected": set(), "evaluated": set(), "ranked": set(), "eligible": set(),
                            "executed": set(), "pending": set(), "reason": {}}
        h["detected"] |= new_ids
        h["evaluated"] |= {o.id for o in live}
        h["ranked"] |= {o.id for o in ranked}
        h["eligible"] |= {i for i, (ok, _) in elig.items() if ok}
        for o in live:
            if o.status == "exécutée":
                h["executed"].add(o.id)
            elif o.status == "en attente de validation":
                h["pending"].add(o.id)
            else:
                h["reason"][o.id] = self._reason_category(o)
        accepted = h["executed"] | h["pending"]
        reasons: dict[str, int] = {}
        for i, cat in h["reason"].items():
            if i not in accepted:
                reasons[cat] = reasons.get(cat, 0) + 1
        self.hunt_hourly[key] = {
            "hour": key, "detected": len(h["detected"]), "evaluated": len(h["evaluated"]), "ranked": len(h["ranked"]),
            "eligible": len(h["eligible"]), "executed": len(h["executed"]), "pending": len(h["pending"]),
            "accepted": len(accepted), "ignored": len(h["evaluated"] - accepted),
            "reasons": sorted(reasons.items(), key=lambda kv: -kv[1])[:10], "blocked": bool(self.paused or self.halted),
            "market_open": self.simulation or fx_market_open(now)}
        for k in sorted(self.hunt_hourly)[:-72]:
            self.hunt_hourly.pop(k, None)
        self.store.set("hunt_hourly", self.hunt_hourly)

    def hunter_hourly(self, hours: int = 24) -> list[dict]:
        return [self.hunt_hourly[k] for k in sorted(self.hunt_hourly, reverse=True)[:hours]]

    def _board_snapshot(self) -> list[dict]:
        live = sorted([o for o in self.board.values() if o.status not in FINAL], key=lambda o: o.rank or 9999)
        done = sorted([o for o in self.board.values() if o.status in FINAL], key=lambda o: o.detected_at, reverse=True)
        out = []
        for o in live + done:
            d = o.to_dict()
            if o.status in FINAL:
                d["rank"] = 0  # le rang n'a de sens que pour le classement en cours
            out.append(d)
        return out

    def opportunity_board(self, limit: int = 40) -> list[dict]:
        return list(self._board_view[:limit])

    # ---------- synchronisation avec le compte ----------
    def sync_broker(self) -> int:
        """Toute position du compte inconnue de l'agent (ordre manuel MT5, test...) est enregistrée et notifiée."""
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
        """Importe (sans notification) les positions clôturées du compte absentes de la base : tests, ordres manuels."""
        since = self.clock() - timedelta(days=days)  # horloge de l'agent (identique au temps réel avec MT5)
        n = 0
        for d in self.broker.history(since):
            old = self.store.trade_by_ticket(d.ticket)
            if old:
                an = old.get("analysis") or {}
                if old.get("source") == "externe" and not an.get("origin") and (d.comment or d.magic):
                    # ordres importés avant l'enregistrement de leur origine : complétés une fois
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

    # ---------- commandes ----------
    def set_mode(self, mode: str, by: str = "user") -> str:
        if mode not in ("manual", "auto"):
            return "Mode inconnu (manual|auto)"
        self.mode = mode
        self._persist()
        self._event("contrôle", f"Mode {mode.upper()} activé par {by}", notify=True)
        return f"Mode {mode.upper()} actif"

    def _is_demo(self) -> bool:
        if self.simulation:
            return True
        try:
            return bool(self.broker.account().is_demo)
        except Exception:  # noqa: BLE001
            return False

    def set_profile(self, name: str, by: str = "user") -> str:
        """Change la façon de décider (Hunter) et la géométrie de risque (Risk Engine) ; réversible à tout moment."""
        key = (name or "").lower().replace("é", "e")
        key = prof.LEGACY.get(key, key)
        p = prof.PROFILES.get(key)
        if p is None:
            return f"Profil inconnu. Profils : {', '.join(prof.PROFILES)}"
        if p["demo_only"] and not self._is_demo():
            return f"Refusé : le profil « {p['label']} » est réservé au compte démo."
        with self.lock:
            new = {**self.risk.cfg.to_dict(), **p["risk"]}
            self.risk.cfg = RiskConfig(**new)
            self.store.set("risk_config", new)
            self.profile = key
            self.hunter.cfg = replace(self.hunter_base, **p["hunter"])
            self._persist()
        real = not self._is_demo()
        self._event("contrôle", f"Profil « {p['label']} » activé par {by}" + (" sur un compte RÉEL" if real else ""),
                    "warning" if real else "info", notify=True)
        return (f"Profil « {p['label']} » actif" + (" ⚠ sur un compte RÉEL : les pertes sont réelles" if real else "")
                + f" — {p['description']}")

    def set_auto(self, on: bool, by: str = "user") -> str:
        if on and self.halted:
            return f"Impossible : arrêt de sécurité actif ({self.halt_reason})"
        self.auto_trading = on
        self._persist()
        self._event("contrôle", f"Exécution automatique {'ON' if on else 'OFF'} ({by})", notify=True)
        return f"Exécution automatique {'ON' if on else 'OFF'}"

    def pause(self, by: str = "user") -> str:
        self.paused = True
        self._persist()
        self._event("contrôle", f"Nouvelles entrées suspendues ({by})", notify=True)
        return "Nouvelles entrées suspendues (les positions restent gérées)"

    def resume(self, by: str = "user") -> str:
        if self.halted and self.halt_reason.startswith("Drawdown"):
            return f"Reprise refusée : {self.halt_reason}. Utilisez la réinitialisation de sécurité dans l'application."
        self.paused, self.halted, self.halt_reason = False, False, ""
        self._persist()
        self._event("contrôle", f"Reprise des entrées ({by})", notify=True)
        return "Fonctionnement repris"

    def reset_safety(self, by: str = "user") -> str:
        rs = self.store.get("risk_state") or {}
        eq = self.broker.account().equity
        rs.update(peak_equity=eq, day_start_equity=eq, week_start_equity=eq)
        self.store.set("risk_state", rs)
        self.halted, self.halt_reason = False, ""
        self._persist()
        self._event("sécurité", f"Réinitialisation des compteurs de risque par {by}", "warning", notify=True)
        return "Compteurs de risque réinitialisés"

    def emergency_stop(self, close_all: bool = True, by: str = "user") -> str:
        with self.lock:
            self.auto_trading = False
            self.paused = True
            self.halted, self.halt_reason = True, f"Arrêt d'urgence déclenché par {by}"
            for sid in list(self.pending):
                self.pending.pop(sid)
                self.store.update_signal(sid, status="cancelled")
            closed = []
            if close_all:
                for p in self.broker.positions(self.magic):
                    r = self.broker.close(p.ticket)
                    closed.append(f"#{p.ticket} {'OK' if r.ok else r.message}")
                self.manage_positions()
            self._persist()
        self._event("sécurité", f"ARRÊT D'URGENCE ({by}) — positions clôturées : {', '.join(closed) or 'aucune'}",
                    "error", notify=True)
        return "Arrêt d'urgence exécuté : exécution auto OFF, entrées bloquées" + (f", {len(closed)} position(s) clôturée(s)" if closed else "")

    def close_position(self, ticket: int, by: str = "user") -> str:
        r = self.broker.close(int(ticket))
        if r.ok:
            self.store.add_trade_event(int(ticket), f"Clôture manuelle par {by}")
            self.manage_positions()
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
        if len(df):  # résultats séparés par profil (trades enregistrés uniquement)
            prof_col = df["analysis"].map(lambda a: (a or {}).get("profile", "prudent") if isinstance(a, dict) else "prudent")
            out["by_profile"] = {}
            for k, g in df.groupby(prof_col):
                m = compute(g, None)
                out["by_profile"][k] = {x: m.get(x) for x in ("n_trades", "net_profit", "win_rate", "profit_factor",
                                                              "expectancy_r", "avg_win", "avg_loss")}
        return out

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
        try:
            n_open = len(self.broker.positions(self.magic))
        except Exception:  # noqa: BLE001
            n_open = 0
        return {"running": self.running, "paused": self.paused, "halted": self.halted, "halt_reason": self.halt_reason,
                "mode": self.mode, "auto_trading": self.auto_trading, "simulation": self.simulation,
                "broker": {"name": self.broker.name, "connected": self.broker.is_connected(),
                           "error": getattr(self.broker, "last_error", "")},
                "quantower": {"connected": self.orderflow.connected,
                              "symbols": list(self.orderflow.all().keys())},
                "telegram": {"enabled": self.telegram.enabled, "connected": self.telegram.connected,
                             "sent": self.telegram.sent, "error": self.telegram.last_error},
                "calendar": {"events": len(self.calendar.events), "error": self.calendar.error},
                "model": self.model_info, "account": acct, "pnl_today": round(pnl_today, 2), "open_positions": n_open,
                "pending_signals": len(self.pending), "symbols": self.symbols, "entry_tf": self.entry_tf,
                "last_cycle": self.last_cycle.isoformat() if self.last_cycle else None,
                "clock": self.clock().isoformat(), "started_at": self.started_at.isoformat(),
                "cycle_errors": self.cycle_errors,
                "hunter": {"enabled": self.hunter_enabled, "mode": self.hunter.cfg.mode, "trading_allowed": self.trading_allowed,
                           **self.hunt_stats},
                "priority": list(self.hunter.cfg.priority_symbols),
                "profile": {"name": self.profile, "label": prof.PROFILES[self.profile]["label"],
                            "description": prof.PROFILES[self.profile]["description"]}}

    # ---------- Telegram ----------
    def _wire_telegram(self) -> None:
        tg = self.telegram
        cur = lambda: (self.broker.account().currency if self.broker.is_connected() else "")  # noqa: E731
        tg.handlers = {
            "/start": lambda a: fmt.status_msg(self.status()),
            "/help": lambda a: "Agent IA Forex — " + "/status /positions /performance /signals /pause /resume /mode /auto /profil /apprentissage /go /stop /close /utilisateurs",
            "/status": lambda a: fmt.status_msg(self.status()),
            "/positions": lambda a: fmt.positions_msg(self.broker.positions(None), cur()),
            "/performance": lambda a: fmt.performance_msg(self.performance(), cur()),
            "/signals": lambda a: fmt.signals_msg(self.store.signals(10)),
            "/pause": lambda a: self.pause("telegram"),
            "/resume": lambda a: self.resume("telegram"),
            "/mode": lambda a: self.set_mode(a[0].lower(), "telegram") if a else f"Mode actif : {self.mode.upper()} · auto {'ON' if self.auto_trading else 'OFF'}",
            "/auto": lambda a: self.set_auto(a[0].lower() == "on", "telegram") if a else f"Exécution auto : {'ON' if self.auto_trading else 'OFF'}",
            "/profil": lambda a: self.set_profile(a[0], "telegram") if a else (
                f"Profil actif : {prof.PROFILES[self.profile]['label']}\n"
                + "\n".join(f"• /profil {k} — {v['label']}" for k, v in prof.PROFILES.items())),
            "/apprentissage": lambda a: fmt.learning_msg(self.hunter.arms(self.scan_tfs, self.clock())),
            "/go": lambda a: self.force_best("telegram"),
            "/stop": lambda a: self.emergency_stop(True, "telegram"),
            "/close": lambda a: self.close_position(int(a[0]), "telegram") if a else "Usage : /close <ticket>",
        }

        def cb(action: str, sid: str) -> str:
            r = self.approve(sid, "telegram") if action == "approve" else self.reject(sid, "telegram")
            return r.get("message") or ("Ordre exécuté" if r.get("ok") else "Échec")
        tg.callback_handler = cb
        tg.on_security = lambda m: self._event("sécurité", m, "warning")
        # membres autorisés par le propriétaire depuis Telegram : conservés en base, accès complet
        if hasattr(tg, "load_members"):
            tg.load_members(self.store.get("telegram_members"))

            def members_changed(members: dict) -> None:
                self.store.set("telegram_members", members)
                self._event("sécurité", f"Utilisateurs Telegram mis à jour : {len(members)} membre(s) en plus du propriétaire")
            tg.on_members_change = members_changed
