"""Connecteur MetaTrader 5 (package officiel `MetaTrader5`, Windows / terminal MT5 requis).

Chaque ordre est vérifié auprès de MT5 (position réellement ouverte, prix et volume réels) avant d'être
considéré comme exécuté. Rejets, requotes, volumes invalides, modes de remplissage refusés et déconnexions
sont gérés. Les noms de symboles du broker (suffixes « EURUSDm », « EURUSD.a », alias « GOLD ») sont détectés.
Sécurité : refuse de trader sur un compte réel sauf si `allow_live=True` est explicitement configuré.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np
import pandas as pd

from ..models import AccountInfo, ClosedDeal, OrderRequest, OrderResult, Position, Tick
from ..symbols import SymbolSpec, get_spec
from .broker import Broker

log = logging.getLogger("mt5")

RETRYABLE = {10004, 10020, 10021, 10031}  # requote, price changed, price off, no connection
RETCODE_TEXT = {
    10004: "Requote", 10006: "Ordre rejeté", 10007: "Annulé par le client", 10008: "Ordre placé",
    10009: "Exécuté", 10010: "Exécution partielle", 10013: "Requête invalide", 10014: "Volume invalide",
    10015: "Prix invalide", 10016: "Stops invalides (trop proches du prix ?)", 10017: "Trading désactivé sur ce compte/symbole",
    10018: "Marché fermé", 10019: "Fonds insuffisants", 10020: "Prix modifié", 10021: "Pas de prix",
    10024: "Trop de requêtes", 10026: "AutoTrading désactivé par le serveur",
    10027: "AutoTrading désactivé dans le terminal : cliquez sur le bouton « Algo Trading » de MT5",
    10030: "Mode de remplissage refusé", 10031: "Pas de connexion au serveur du broker",
    10040: "Limite de positions atteinte",
}
TF = {"M1": "TIMEFRAME_M1", "M5": "TIMEFRAME_M5", "M15": "TIMEFRAME_M15", "M30": "TIMEFRAME_M30",
      "H1": "TIMEFRAME_H1", "H4": "TIMEFRAME_H4", "D1": "TIMEFRAME_D1"}
ALIASES = {"XAUUSD": ["XAUUSD", "GOLD"], "XAGUSD": ["XAGUSD", "SILVER"],
           "NAS100": ["NAS100", "US100", "USTEC", "USTECH", "NDX100", "NQ100", "NASDAQ100", "NASDAQ", "NASUSD", "NDX"]}
# dernier recours : mots-clés dans la description du symbole chez le broker
KEYWORDS = {"NAS100": ["nasdaq 100", "nasdaq100", "us tech 100", "nasdaq"]}


class MT5Broker(Broker):
    name = "MT5"
    CLOSE_WAIT_STEPS = 10   # clôture exécutée : jusqu'à 10 x 0,2 s pour que la position disparaisse du terminal

    def __init__(self, login: int | None, password: str | None, server: str | None, path: str | None = None,
                 allow_live: bool = False, symbol_suffix: str = "auto", magic: int = 770077, mt5_module: Any = None,
                 symbol_map: dict[str, str] | None = None, server_utc_offset: float | None = None,
                 symbols: list[str] | None = None):
        self.login, self.password, self.server, self.path = login, password, server, path
        self.allow_live, self.magic = allow_live, magic
        self.suffix = symbol_suffix if symbol_suffix is not None else "auto"
        self.symbol_map: dict[str, str] = dict(symbol_map or {})
        self.configured_offset = server_utc_offset
        self.wanted = list(symbols or [])
        self._mt5 = mt5_module
        self._connected = False
        self.server_offset = timedelta(0)
        self.offset_source = "défaut (0)"
        self.last_error = ""
        self.missing_symbols: list[str] = []
        self.disabled_symbols: list[str] = []   # présents chez le broker mais trading désactivé sur ce compte
        self._spread_cache: dict[str, tuple[float, float]] = {}  # symbole -> (heure de mesure, spread habituel en pips)

    # ---------- connexion ----------
    @property
    def mt5(self):
        if self._mt5 is None:
            import MetaTrader5 as mt5  # type: ignore[import-not-found]  # Windows uniquement
            self._mt5 = mt5
        return self._mt5

    def _auth_error(self, where: str) -> str:
        err = self.mt5.last_error()
        hint = ("mot de passe ou serveur refusé par le broker : relancez « python scripts\\setup.py mt5 » "
                "(collez le mot de passe par CLIC DROIT)" if err and err[0] == -6 else
                "vérifiez que le terminal MT5 est installé, ouvert et connecté (FXA_MT5_PATH)")
        return f"{where} a échoué : {err} — {hint}"

    def connect(self) -> bool:
        """1) Rattachement à la session déjà ouverte du terminal ; 2) authentification seulement si nécessaire.

        Le terminal garde sa propre session (mot de passe mémorisé) : une coupure réseau passagère ne doit pas
        obliger à se réauthentifier.
        """
        try:
            ok = self.mt5.initialize(path=self.path) if self.path else self.mt5.initialize()
            if not ok and self.login:
                ok = self.mt5.initialize(**({"path": self.path} if self.path else {}), login=int(self.login),
                                         password=self.password or "", server=self.server or "")
        except Exception as e:  # noqa: BLE001 - module absent, terminal introuvable...
            self.last_error = f"Impossible de démarrer MT5 : {e}"
            return False
        if not ok:
            self.last_error = self._auth_error("initialize()")
            self._connected = False
            return False
        info = self.mt5.account_info()
        if self.login and (info is None or int(info.login) != int(self.login)):
            # Terminal sans session, ou connecté à un autre compte : authentification explicite
            if not self.mt5.login(int(self.login), password=self.password or "", server=self.server or ""):
                self.last_error = self._auth_error(f"login({self.login})")
                self._connected = False
                return False
            info = self.mt5.account_info()
        if info is None:
            self.last_error = f"Compte indisponible : {self.mt5.last_error()} (terminal non connecté au broker ?)"
            self._connected = False
            return False
        ti = self.mt5.terminal_info()
        if ti is not None and not getattr(ti, "connected", True):
            # Le terminal se reconnecte seul au serveur : on attend, sans se réauthentifier
            self.last_error = "Terminal MT5 ouvert mais pas connecté au serveur du broker (réseau / serveur indisponible)"
            self._connected = False
            return False
        if not self.is_demo_account(info) and not self.allow_live:
            self.last_error = "Compte RÉEL détecté : exécution refusée (FXA_ALLOW_LIVE_ACCOUNT=false)"
            self.mt5.shutdown()
            self._connected = False
            return False
        self._connected = True
        if self.suffix == "auto" or self.wanted:
            self.resolve_symbols(self.wanted or ["EURUSD"])
        self._detect_offset()
        return True

    def verify_credentials(self) -> tuple[bool, str]:
        """Vérifie réellement le mot de passe auprès du broker (authentification explicite).

        À utiliser dans l'assistant de configuration, agent arrêté : en cas d'échec le terminal peut se déconnecter.
        """
        if not self.login:
            return False, "aucun login configuré"
        if self.mt5.login(int(self.login), password=self.password or "", server=self.server or ""):
            return True, "identifiants acceptés par le broker"
        return False, self._auth_error(f"login({self.login})")

    def is_demo_account(self, info) -> bool:
        return info.trade_mode == getattr(self.mt5, "ACCOUNT_TRADE_MODE_DEMO", 0)

    def resolve_symbols(self, wanted: list[str]) -> dict[str, str]:
        """Associe chaque symbole de l'agent au nom réel chez le broker (suffixe / alias)."""
        try:
            infos = list(self.mt5.symbols_get() or [])
        except Exception:  # noqa: BLE001
            infos = []
        names = {s.name for s in infos}
        if not names:
            return self.symbol_map
        # symbole présent mais fermé au trading sur ce compte (Spécification MT5 : « Trade : Disabled / Close only »)
        closed_modes = {getattr(self.mt5, "SYMBOL_TRADE_MODE_DISABLED", 0), getattr(self.mt5, "SYMBOL_TRADE_MODE_CLOSEONLY", 3)}
        tradable_infos = [i for i in infos if getattr(i, "trade_mode", None) not in closed_modes]
        tradable = {i.name for i in tradable_infos}
        suffix = "" if self.suffix == "auto" else self.suffix
        self.missing_symbols, self.disabled_symbols = [], []

        def find(sym: str, pool: set[str], pool_infos: list) -> str | None:
            for base in ALIASES.get(sym, [sym]):
                if base + suffix in pool:
                    return base + suffix
                cands = sorted((n for n in pool if n.upper().startswith(base) and len(n) <= len(base) + 6), key=len)
                if cands:
                    return cands[0]
            for kw in KEYWORDS.get(sym, []):
                # jamais une action ou un ETF (« Invesco NASDAQ 100 ETF ») pris pour l'indice : prix et unités différents
                cands = sorted((i.name for i in pool_infos if kw in f"{i.name} {getattr(i, 'description', '')}".lower()
                                and "100" in f"{i.name} {getattr(i, 'description', '')}"
                                and not any(w in str(getattr(i, "path", "")).lower() for w in ("stock", "etf", "share"))),
                               key=len)
                if cands:
                    return cands[0]
            return None

        for sym in wanted:
            mapped = self.symbol_map.get(sym)
            if mapped in tradable:
                continue
            found = find(sym, tradable, tradable_infos)       # d'abord un nom ouvert au trading
            if found:
                self.symbol_map[sym] = found
                continue
            closed = mapped if mapped in names else find(sym, names, infos)
            if closed:
                self.symbol_map[sym] = closed
                self.disabled_symbols.append(sym)
            else:
                self.missing_symbols.append(sym)
        return self.symbol_map

    def _detect_offset(self) -> None:
        """MT5 horodate en heure serveur. Décalage = configuré, sinon mesuré sur un tick récent."""
        if self.configured_offset is not None:
            self.server_offset = timedelta(hours=float(self.configured_offset))
            self.offset_source = "configuré"
            return
        try:
            t = self.mt5.symbol_info_tick(self._s(self.wanted[0] if self.wanted else "EURUSD"))
            if t and t.time:
                diff = t.time - datetime.now(timezone.utc).timestamp()
                hours = round(diff / 3600)
                # Tick frais uniquement : l'écart doit être un nombre entier d'heures (± 3 min) et plausible
                if abs(diff - hours * 3600) <= 180 and -12 <= hours <= 14:
                    self.server_offset = timedelta(hours=hours)
                    self.offset_source = "détecté"
                    return
            self.offset_source = "non détecté (marché fermé ?) : définissez FXA_MT5_SERVER_UTC_OFFSET"
        except Exception:  # noqa: BLE001
            pass

    def is_connected(self) -> bool:
        if not self._connected:
            return False
        try:
            ti = self.mt5.terminal_info()
            return bool(ti and ti.connected and self.mt5.account_info() is not None)
        except Exception:  # noqa: BLE001
            return False

    def disconnect(self) -> None:
        try:
            self.mt5.shutdown()
        finally:
            self._connected = False

    def _s(self, symbol: str) -> str:
        if symbol in self.symbol_map:
            return self.symbol_map[symbol]
        return symbol + ("" if self.suffix == "auto" else self.suffix)

    def _agent_symbol(self, broker_name: str) -> str:
        for k, v in self.symbol_map.items():
            if v == broker_name:
                return k
        suffix = "" if self.suffix == "auto" else self.suffix
        if suffix and broker_name.endswith(suffix):
            return broker_name[: -len(suffix)]
        return broker_name

    def _ensure_symbol(self, symbol: str):
        s = self._s(symbol)
        info = self.mt5.symbol_info(s)
        if info is None:
            raise RuntimeError(f"Symbole {s} introuvable chez le broker (voir FXA_MT5_SYMBOL_MAP)")
        if not info.visible:
            self.mt5.symbol_select(s, True)
        return info

    def algo_trading(self) -> bool | None:
        """Bouton « Algo Trading » du terminal (coupé : tout ordre et toute modification de SL/TP échouent, code 10027).
        MT5 le coupe aussi tout seul quand on change de compte si l'option « Désactiver le trading algorithmique
        lors du changement de compte » est cochée (Outils -> Options -> Expert Advisors)."""
        try:
            ti = self.mt5.terminal_info()
        except Exception:  # noqa: BLE001
            return None
        v = getattr(ti, "trade_allowed", None) if ti is not None else None
        return None if v is None else bool(v)

    def diagnostics(self) -> dict[str, Any]:
        """État du terminal et du compte : utile pour comprendre un refus d'ordre."""
        out: dict[str, Any] = {"connected": self.is_connected(), "server_offset_h": self.server_offset.total_seconds() / 3600,
                               "offset_source": self.offset_source, "symbol_map": self.symbol_map,
                               "missing_symbols": self.missing_symbols,
                               "disabled_symbols": self.disabled_symbols}
        try:
            ti = self.mt5.terminal_info()
            out["terminal"] = {"name": getattr(ti, "name", ""), "build": getattr(ti, "build", ""),
                               "path": getattr(ti, "path", ""), "connected": getattr(ti, "connected", None),
                               "algo_trading_enabled": getattr(ti, "trade_allowed", None)}
            ai = self.mt5.account_info()
            out["account"] = {"login": ai.login, "server": ai.server, "demo": self.is_demo_account(ai),
                              "trade_allowed": getattr(ai, "trade_allowed", None),
                              "expert_allowed": getattr(ai, "trade_expert", None)}
        except Exception as e:  # noqa: BLE001
            out["error"] = str(e)
        return out

    # ---------- données ----------
    def account(self) -> AccountInfo:
        a = self.mt5.account_info()
        if a is None:
            raise ConnectionError("Compte MT5 indisponible")
        if self.login and int(a.login) != int(self.login):
            # terminal passé sur un autre compte : jamais ses chiffres pour les limites de risque ; reconnexion
            self._connected = False
            raise ConnectionError(f"Le terminal MT5 est sur le compte {a.login} au lieu de {self.login} : reconnexion")
        return AccountInfo(balance=a.balance, equity=a.equity, margin_free=a.margin_free, currency=a.currency,
                           leverage=a.leverage, login=a.login, server=a.server, is_demo=self.is_demo_account(a), name=a.name)

    def tick(self, symbol: str) -> Tick:
        self._ensure_symbol(symbol)
        t = self.mt5.symbol_info_tick(self._s(symbol))
        if t is None:
            raise ConnectionError(f"Pas de cotation pour {symbol}")
        ts = datetime.fromtimestamp(t.time, timezone.utc) - self.server_offset
        return Tick(symbol, t.bid, t.ask, ts)

    def bars(self, symbol: str, timeframe: str, count: int) -> pd.DataFrame:
        self._ensure_symbol(symbol)
        rates = self.mt5.copy_rates_from_pos(self._s(symbol), getattr(self.mt5, TF[timeframe]), 1, count)
        if rates is None or len(rates) == 0:
            raise ConnectionError(f"Pas d'historique {symbol} {timeframe} : {self.mt5.last_error()}")
        df = pd.DataFrame(rates)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True) - self.server_offset
        df = df.set_index("time").rename(columns={"tick_volume": "volume"})
        return df[["open", "high", "low", "close", "volume"]].astype(float)

    def history_bars(self, symbol: str, timeframe: str, start: datetime, end: datetime,
                     chunk_days: int = 20) -> pd.DataFrame:
        """Historique profond (ex. M1 sur 15 mois) téléchargé par tranches (limite « Max bars » du terminal)."""
        self._ensure_symbol(symbol)
        tf = getattr(self.mt5, TF[timeframe])
        parts = []
        cur = start
        while cur < end:
            nxt = min(cur + timedelta(days=chunk_days), end)
            rates = None
            for _ in range(3):  # le terminal télécharge l'historique à la demande
                rates = self.mt5.copy_rates_range(self._s(symbol), tf, cur + self.server_offset, nxt + self.server_offset)
                if rates is not None and len(rates):
                    break
                time.sleep(1.0)
            if rates is not None and len(rates):
                parts.append(pd.DataFrame(rates))
            cur = nxt
        if not parts:
            raise ConnectionError(f"Aucun historique {symbol} {timeframe} entre {start:%Y-%m-%d} et {end:%Y-%m-%d} : "
                                  f"{self.mt5.last_error()}")
        df = pd.concat(parts, ignore_index=True)
        df["time"] = pd.to_datetime(df["time"], unit="s", utc=True) - self.server_offset
        df = df.drop_duplicates("time").set_index("time").sort_index().rename(columns={"tick_volume": "volume"})
        return df[["open", "high", "low", "close", "volume"]].astype(float)

    def symbol_spec(self, symbol: str) -> SymbolSpec:
        base = get_spec(symbol)
        try:
            i = self._ensure_symbol(symbol)
            pip = i.point * 10 if i.digits in (3, 5) else i.point
            if base.asset != "fx":  # or, indices : le « pip » de l'agent est fixé (0,1 $ pour l'or, 1 point d'indice)
                pip = base.pip_size
            typical = max(base.typical_spread_pips, self._broker_spread_pips(symbol, i, pip))
            return SymbolSpec(symbol, base.base, base.quote, pip, i.digits, i.trade_contract_size, i.volume_min,
                              i.volume_step, i.volume_max, typical, base.commission_per_lot, base.asset)
        except Exception:  # noqa: BLE001
            return base

    def _broker_spread_pips(self, symbol: str, info, pip: float) -> float:
        """Spread habituel de CE broker, relu toutes les heures : médiane des écarts achat-vente de ses vrais prix
        (ticks) des 6 dernières heures ; à défaut, médiane des bougies M15 du jour (qui gardent souvent le spread le plus
        bas de chaque bougie, donc une mesure trop basse).

        Le spread « habituel » du code vient du démo ; chez un broker plus large (firme : or à 0,35-0,45 $ contre
        0,25 $), un spread normal passait pour anormal et l'or attendait des heures. On garde le plus large des deux :
        un broker aussi serré que le démo ne change rien, et un vrai pic (annonce, nuit) reste bloqué."""
        now = time.time()
        hit = self._spread_cache.get(symbol)
        if hit and now - hit[0] < 3600:
            return hit[1]
        pips = 0.0
        if pip > 0:
            try:
                since = datetime.now(timezone.utc) - timedelta(hours=6)
                ticks = self.mt5.copy_ticks_from(self._s(symbol), since, 200_000, self.mt5.COPY_TICKS_INFO)
                if ticks is not None and len(ticks) >= 200:
                    bid, ask = np.asarray(ticks["bid"], float), np.asarray(ticks["ask"], float)
                    ok = (bid > 0) & (ask > bid)
                    if ok.sum() >= 200:
                        pips = float(np.median(ask[ok] - bid[ok])) / pip
            except Exception:  # noqa: BLE001 - pas de ticks : on lit les bougies
                pips = 0.0
            if pips <= 0:
                try:
                    rates = self.mt5.copy_rates_from_pos(self._s(symbol), self.mt5.TIMEFRAME_M15, 1, 96)
                    if rates is not None and len(rates) >= 20:
                        pips = float(pd.DataFrame(rates)["spread"].median()) * float(info.point) / pip
                except Exception:  # noqa: BLE001 - sans mesure, le spread habituel du code s'applique
                    pips = 0.0
        self._spread_cache[symbol] = (now, pips)
        return pips

    def value_per_price_unit(self, spec: SymbolSpec, price: float) -> float:
        """Valeur fournie par le broker : tick_value / tick_size (déjà en devise du compte)."""
        i = self._ensure_symbol(spec.name)
        if i.trade_tick_size:
            return i.trade_tick_value / i.trade_tick_size
        return spec.contract_size

    def margin_required(self, symbol: str, direction: str, volume: float, price: float) -> float | None:
        """Marge calculée par MT5 (order_calc_margin) ; None si le terminal ne sait pas la donner."""
        try:
            kind = self.mt5.ORDER_TYPE_BUY if direction == "BUY" else self.mt5.ORDER_TYPE_SELL
            m = self.mt5.order_calc_margin(kind, self._s(symbol), float(volume), float(price))
            return float(m) if m is not None else None
        except Exception:  # noqa: BLE001
            return None

    def positions(self, magic: int | None = None) -> list[Position]:
        return [self._pos(p) for p in (self.mt5.positions_get() or []) if magic is None or p.magic == magic]

    def _pos(self, p) -> Position:
        return Position(ticket=p.ticket, symbol=self._agent_symbol(p.symbol),
                        direction="BUY" if p.type == self.mt5.POSITION_TYPE_BUY else "SELL",
                        volume=p.volume, entry_price=p.price_open, sl=p.sl, tp=p.tp,
                        open_time=datetime.fromtimestamp(p.time, timezone.utc) - self.server_offset, profit=p.profit,
                        swap=p.swap, comment=p.comment, magic=p.magic, price_current=p.price_current)

    def pending_orders(self) -> list[dict]:
        return [{"ticket": o.ticket, "symbol": self._agent_symbol(o.symbol), "type": o.type, "volume": o.volume_current,
                 "price": o.price_open, "sl": o.sl, "tp": o.tp} for o in (self.mt5.orders_get() or [])]

    # ---------- exécution ----------
    def _fillings(self, info) -> list[int]:
        """Modes de remplissage à essayer, celui annoncé par le symbole en premier."""
        mt5 = self.mt5
        fm = getattr(info, "filling_mode", 0)
        order = []
        if fm & 1:
            order.append(mt5.ORDER_FILLING_FOK)
        if fm & 2:
            order.append(mt5.ORDER_FILLING_IOC)
        for f in (mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_RETURN):
            if f not in order:
                order.append(f)
        return order

    def place_market(self, req: OrderRequest) -> OrderResult:
        mt5 = self.mt5
        try:
            info = self._ensure_symbol(req.symbol)
        except Exception as e:  # noqa: BLE001
            return OrderResult(False, message=str(e))
        spec = self.symbol_spec(req.symbol)
        vol = max(info.volume_min, min(info.volume_max, round(req.volume / info.volume_step) * info.volume_step))
        if abs(vol - req.volume) > 1e-9:
            return OrderResult(False, message=f"Volume invalide {req.volume} (pas {info.volume_step}, min {info.volume_min})")
        fillings = self._fillings(info)
        fi = 0
        last: OrderResult | None = None
        for attempt in range(1, 6):
            t = mt5.symbol_info_tick(self._s(req.symbol))
            if t is None:
                last = OrderResult(False, message="Pas de cotation", attempts=attempt)
                time.sleep(0.5)
                continue
            buy = req.direction == "BUY"
            price = t.ask if buy else t.bid
            request = {"action": mt5.TRADE_ACTION_DEAL, "symbol": self._s(req.symbol), "volume": float(round(vol, 8)),
                       "type": mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL, "price": price,
                       "sl": round(req.sl, info.digits), "tp": round(req.tp, info.digits),
                       "deviation": req.deviation_points, "magic": req.magic, "comment": req.comment[:31],
                       "type_time": mt5.ORDER_TIME_GTC, "type_filling": fillings[fi]}
            check = mt5.order_check(request)
            if check is not None and check.retcode == 10030 and fi + 1 < len(fillings):
                fi += 1
                continue
            if check is not None and check.retcode not in (0, 10009, 10008):
                return OrderResult(False, retcode=check.retcode, attempts=attempt,
                                   message=f"order_check : {RETCODE_TEXT.get(check.retcode, check.comment)}")
            res = mt5.order_send(request)
            if res is None:
                last = OrderResult(False, message=f"order_send None : {mt5.last_error()}", attempts=attempt)
                time.sleep(0.5)
                continue
            if res.retcode in (10008, 10009, 10010):
                return self._verify(req, res, price, spec, attempt)
            last = OrderResult(False, retcode=res.retcode, message=RETCODE_TEXT.get(res.retcode, res.comment), attempts=attempt)
            if res.retcode == 10030 and fi + 1 < len(fillings):
                fi += 1
                continue
            if res.retcode not in RETRYABLE:
                return last
            time.sleep(0.4 * attempt)
        return last or OrderResult(False, message="Échec d'envoi")

    def _verify(self, req: OrderRequest, res, requested: float, spec: SymbolSpec, attempt: int) -> OrderResult:
        """Vérification réelle : la position doit exister dans MT5 avec le volume demandé."""
        mt5 = self.mt5
        pos = None
        for _ in range(10):
            ps = mt5.positions_get(ticket=res.order) or []
            if not ps and res.deal:
                deals = mt5.history_deals_get(ticket=res.deal) or []
                if deals:
                    ps = mt5.positions_get(ticket=deals[0].position_id) or []
            if ps:
                pos = ps[0]
                break
            time.sleep(0.3)
        if pos is None:
            return OrderResult(False, verified=False, ticket=res.order, deal=res.deal, retcode=res.retcode,
                               message="Ordre envoyé mais position introuvable dans MT5", attempts=attempt)
        buy = req.direction == "BUY"
        slip = (pos.price_open - requested) / spec.pip_size * (1 if buy else -1)
        return OrderResult(True, verified=True, ticket=pos.ticket, deal=res.deal, price=pos.price_open,
                           requested_price=requested, volume=pos.volume, sl=pos.sl, tp=pos.tp, slippage_pips=round(slip, 2),
                           retcode=res.retcode, message="Exécuté et vérifié dans MT5", attempts=attempt)

    def modify(self, ticket: int, sl: float | None, tp: float | None) -> OrderResult:
        mt5 = self.mt5
        ps = mt5.positions_get(ticket=ticket) or []
        if not ps:
            return OrderResult(False, ticket=ticket, message="Position introuvable")
        p = ps[0]
        info = mt5.symbol_info(p.symbol)
        req = {"action": mt5.TRADE_ACTION_SLTP, "position": ticket, "symbol": p.symbol,
               "sl": round(sl if sl is not None else p.sl, info.digits), "tp": round(tp if tp is not None else p.tp, info.digits),
               "magic": p.magic}
        res = mt5.order_send(req)
        if res is None or res.retcode != 10009:
            code = res.retcode if res else None
            return OrderResult(False, ticket=ticket, retcode=code, message=RETCODE_TEXT.get(code, "Échec modification"))
        p2 = (mt5.positions_get(ticket=ticket) or [None])[0]
        ok = p2 is not None and abs(p2.sl - req["sl"]) < info.point * 2 and abs(p2.tp - req["tp"]) < info.point * 2
        return OrderResult(ok, verified=ok, ticket=ticket, sl=p2.sl if p2 else 0, tp=p2.tp if p2 else 0,
                           retcode=res.retcode, message="SL/TP modifiés et vérifiés" if ok else "Modification non confirmée")

    def close(self, ticket: int, volume: float | None = None) -> OrderResult:
        mt5 = self.mt5
        ps = mt5.positions_get(ticket=ticket) or []
        if not ps:
            return OrderResult(False, ticket=ticket, message="Position introuvable")
        p = ps[0]
        info = mt5.symbol_info(p.symbol)
        fillings = self._fillings(info)
        res = None
        for f in fillings:
            t = mt5.symbol_info_tick(p.symbol)
            buy = p.type == mt5.POSITION_TYPE_BUY
            req = {"action": mt5.TRADE_ACTION_DEAL, "position": ticket, "symbol": p.symbol, "volume": volume or p.volume,
                   "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY, "price": t.bid if buy else t.ask,
                   "deviation": 20, "magic": p.magic, "comment": "fxagent close", "type_time": mt5.ORDER_TIME_GTC,
                   "type_filling": f}
            res = mt5.order_send(req)
            if res is None or res.retcode != 10030:
                break
        if res is None or res.retcode not in (10009, 10010):
            code = res.retcode if res else None
            return OrderResult(False, ticket=ticket, retcode=code, message=RETCODE_TEXT.get(code, "Échec clôture"))
        still = mt5.positions_get(ticket=ticket) or []
        # serveur d'une firme (vu le 16/12) : la position reste visible un court instant après la clôture exécutée ;
        # sans cette attente la clôture du gardien passait pour une clôture manuelle (pause de 2 h sur l'instrument)
        waited = 0
        while still and volume is None and waited < self.CLOSE_WAIT_STEPS:
            time.sleep(0.2)
            waited += 1
            still = mt5.positions_get(ticket=ticket) or []
        return OrderResult(not still or volume is not None, verified=not still, ticket=ticket, deal=res.deal,
                           price=res.price, volume=res.volume, retcode=res.retcode,
                           message="Position clôturée et vérifiée" if not still else "Clôture partielle")

    def closed_deal(self, ticket: int) -> ClosedDeal | None:
        mt5 = self.mt5
        deals = mt5.history_deals_get(position=ticket) or []
        if not deals:
            return None
        ins = [d for d in deals if d.entry == mt5.DEAL_ENTRY_IN]
        outs = [d for d in deals if d.entry in (mt5.DEAL_ENTRY_OUT, getattr(mt5, "DEAL_ENTRY_OUT_BY", 3))]
        if not ins or not outs:
            return None
        di, do = ins[0], outs[-1]
        reason = {getattr(mt5, "DEAL_REASON_SL", 4): "SL", getattr(mt5, "DEAL_REASON_TP", 5): "TP"}.get(do.reason, "Clôture")
        off = self.server_offset
        return ClosedDeal(ticket=ticket, symbol=self._agent_symbol(di.symbol),
                          direction="BUY" if di.type == mt5.DEAL_TYPE_BUY else "SELL",
                          volume=di.volume, entry_price=di.price, exit_price=do.price,
                          open_time=datetime.fromtimestamp(di.time, timezone.utc) - off,
                          close_time=datetime.fromtimestamp(do.time, timezone.utc) - off,
                          profit=sum(d.profit for d in outs), commission=sum(d.commission for d in deals),
                          swap=sum(d.swap for d in deals), reason=reason,
                          comment=str(getattr(di, "comment", "") or ""), magic=int(getattr(di, "magic", 0) or 0))

    def history(self, since: datetime) -> list[ClosedDeal]:
        mt5 = self.mt5
        deals = mt5.history_deals_get(since + self.server_offset, datetime.now(timezone.utc) + self.server_offset) or []
        ids = sorted({d.position_id for d in deals if d.entry != mt5.DEAL_ENTRY_IN})
        return [c for c in (self.closed_deal(i) for i in ids) if c]
