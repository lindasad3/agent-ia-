"""Assemblage de l'application épurée : broker, stockage, cerveau « présent », risque, Telegram, API."""
from __future__ import annotations

import logging
import secrets

import pandas as pd

from .agent.runtime import AgentRuntime
from .analysis.orderflow import OrderFlowStore
from .api.app import create_app
from .api.auth import Auth, hash_password
from .brain.present import PresentBrain, PresentConfig
from . import logging_setup
from .config import INSTRUMENTS, Settings
from .data.calendar import EconomicCalendar
from .notify.telegram import TelegramBot
from .risk.engine import RiskConfig, RiskEngine
from .risk.prop import DayClock, FirmGuard, FirmRules
from .storage.db import Store
from .strategies.library import default_strategies

log = logging.getLogger("main")


def _secret(s) -> str | None:
    return s.get_secret_value() if s is not None else None


def effective_symbols(st: Settings) -> tuple[list[str], list[str]]:
    """Instruments prioritaires d'abord (ajoutés s'ils manquent dans FXA_SYMBOLS), puis les autres.

    Tous les instruments de l'agent (config.INSTRUMENTS) sont suivis, même si un ancien FXA_SYMBOLS du .env en liste
    moins ; un instrument hors de cette liste est ignoré (pas d'élargissement en silence). Renvoie (gardés, ignorés)."""
    prio = [x.upper() for x in st.priority_symbols if x.upper() in INSTRUMENTS]
    wanted = prio + [x.upper() for x in st.symbols if x.upper() not in prio]
    kept = [x for x in dict.fromkeys(wanted + INSTRUMENTS) if x in INSTRUMENTS]
    return kept, [x for x in dict.fromkeys(wanted) if x not in INSTRUMENTS]


def build_broker(st: Settings):
    if st.broker == "mt5":
        from .execution.mt5_broker import MT5Broker
        return MT5Broker(st.mt5_login, _secret(st.mt5_password), st.mt5_server, st.mt5_path,
                         allow_live=st.allow_live_account, symbol_suffix=st.mt5_symbol_suffix, magic=st.magic,
                         symbol_map=st.mt5_symbol_map, server_utc_offset=st.mt5_server_utc_offset,
                         symbols=st.symbols)
    from .data.hf_dataset import load_m1
    from .execution.paper import PaperBroker, ReplayMarket
    start = pd.Timestamp(st.paper_start)
    m1 = {}
    for s in st.symbols:
        try:
            m1[s] = load_m1(s)
        except Exception as e:  # noqa: BLE001 - simulation : pas d'historique local pour cet instrument
            log.warning("Simulation : pas de données locales pour %s (%s), instrument ignoré", s, e)
    st.symbols = list(m1)
    warm = start - pd.Timedelta(days=400)
    m1 = {s: d[d.index >= warm] for s, d in m1.items()}
    return PaperBroker(ReplayMarket(m1, start.to_pydatetime(), tfs=("H1", "H4", "D1", "M15")), st.paper_balance)


def build_firm(st: Settings, store: Store) -> tuple[FirmGuard | None, DayClock]:
    """Règles d'une société de financement (risk/prop.py) ; rien dans le .env -> le fonctionnement du démo."""
    clock = DayClock.parse(st.firm_day_start)
    rules = FirmRules(st.firm_initial_balance, st.firm_cut_day_pct, st.firm_cut_total_pct)
    if (rules.cut_day_pct or rules.cut_total_pct) and rules.initial_balance <= 0:
        raise ValueError("Coupe-circuit de la firme demandé sans capital de départ : ajoutez FXA_FIRM_INITIAL_BALANCE "
                         "(ex. 25000) dans .env")
    if rules.cut_day_pct and not clock.custom:
        raise ValueError("Coupe-circuit de la journée sans l'heure de la firme : ajoutez FXA_FIRM_DAY_START "
                         "(ex. 17:00 America/New_York) dans .env")
    unknown = set(st.firm_risk) - set(RiskConfig().to_dict())
    if unknown:
        raise ValueError(f"FXA_FIRM_RISK : réglage(s) inconnu(s) {', '.join(sorted(unknown))}")
    return (FirmGuard(rules, clock, store.get("firm")) if rules.enabled else None), clock


def build(st: Settings | None = None):
    st = st or Settings()
    logging_setup.setup("logs")
    store = Store(st.db_url)
    # Mot de passe de l'application : .env, sinon généré une fois et affiché au premier démarrage
    pw_hash = store.get("api_password_hash")
    if st.api_password is not None:
        pw_hash = hash_password(st.api_password.get_secret_value())
        store.set("api_password_hash", pw_hash)
    elif pw_hash is None:
        pw = secrets.token_urlsafe(10)
        pw_hash = hash_password(pw)
        store.set("api_password_hash", pw_hash)
        print(f"\n*** Mot de passe initial de l'application (utilisateur '{st.api_user}') : {pw}\n"
              f"*** Définissez FXA_API_PASSWORD dans .env pour le remplacer.\n", flush=True)
    jwt_secret = _secret(st.jwt_secret) or store.get("jwt_secret")
    if not jwt_secret:
        jwt_secret = secrets.token_hex(32)
        store.set("jwt_secret", jwt_secret)
    auth = Auth(st.api_user, pw_hash, jwt_secret)

    st.symbols, ignored = effective_symbols(st)
    broker = build_broker(st)
    # Garde-fou : le broker MT5 refuse lui-même de se connecter à un compte réel sans FXA_ALLOW_LIVE_ACCOUNT.
    trading_allowed = True
    brain = PresentBrain(default_strategies(),
                         PresentConfig(priority_symbols=tuple(x.upper() for x in st.priority_symbols
                                                              if x.upper() in st.symbols),
                                       trade_tfs=tuple(t for t in st.scan_timeframes if t in ("M15", "H1", "H4"))
                                       or ("M15", "H1", "H4")))
    tg = TelegramBot(_secret(st.telegram_token), st.telegram_chat_ids, _secret(st.telegram_pin))
    cal = EconomicCalendar(st.calendar_url if st.calendar_enabled else None, st.news_block_minutes)
    risk = RiskEngine(RiskConfig.from_dict(store.get("risk_config")))
    firm, day_clock = build_firm(st, store)
    rt = AgentRuntime(broker, store, brain, risk, tg, OrderFlowStore(), cal, st.symbols,
                      scan_tfs=st.scan_timeframes, loop_seconds=st.loop_seconds, auto_trading=st.auto_trading,
                      magic=st.magic, sim_minutes_per_cycle=st.paper_sim_minutes_per_cycle if st.broker == "paper" else 0,
                      backup_dir=st.backup_dir, backup_every_hours=st.backup_every_hours,
                      trading_allowed=trading_allowed, active_mode=st.active_mode,
                      day_clock=day_clock, firm=firm, firm_risk=st.firm_risk)
    rt.quantower_map = st.quantower_symbol_map
    rt.ignored_symbols = ignored
    app = create_app(rt, auth, _secret(st.quantower_token))

    @app.on_event("startup")
    def _start():
        rt.start(background=True)

    @app.on_event("shutdown")
    def _stop():
        rt.stop()

    return app, rt, st
