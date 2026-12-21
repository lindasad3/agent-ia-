"""API REST de l'agent épuré + service de l'application Web (PWA).

Endpoints volontairement réduits : état, positions, historique, journal des décisions, risque, contrôle.
"""
from __future__ import annotations

import time
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from ..agent.runtime import AgentRuntime
from ..analysis.orderflow import OrderFlowSnapshot
from ..risk.engine import RiskConfig
from .auth import Auth

ROOT = Path(__file__).resolve().parents[2]
WEB = Path(__file__).resolve().parents[1] / "web"


def _clean(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if (np.isnan(o) or np.isinf(o)) else float(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (pd.Timestamp, datetime)):
        return o.isoformat()
    return o


def create_app(rt: AgentRuntime, auth: Auth, quantower_token: str | None = None) -> FastAPI:
    app = FastAPI(title="Agent IA Forex", version="2.0", docs_url="/api/docs", openapi_url="/api/openapi.json")
    app.add_middleware(GZipMiddleware, minimum_size=1000)
    user = auth.dependency()
    J = lambda o: JSONResponse(_clean(o))  # noqa: E731

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        resp = await call_next(request)
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        return resp

    @app.get("/api/health")
    def health():
        return {"ok": True, "running": rt.running, "last_cycle": rt.last_cycle.isoformat() if rt.last_cycle else None,
                "broker_connected": rt.broker.is_connected()}

    @app.post("/api/auth/login")
    def login(request: Request, body: dict = Body(...)):
        ip = request.client.host if request.client else "-"
        u = str(body.get("username", ""))[:40]
        try:
            tok = auth.login(u, str(body.get("password", "")), ip)
        except HTTPException as e:
            if e.status_code == 429:
                rt._event("sécurité", f"Adresse {ip} bloquée 15 min après plusieurs mots de passe erronés", "warning",
                          notify=True)
            else:
                rt.store.log("sécurité", f"Échec de connexion à l'application ({u}) depuis {ip}", "warning")
            raise
        rt.store.log("sécurité", f"Connexion à l'application ({u}) depuis {ip}")
        return {"token": tok}

    # ---------- Quantower (order flow CME, optionnel) ----------
    @app.get("/api/quantower/status")
    def quantower_status(x_bridge_token: str | None = Header(default=None)):
        if not quantower_token or x_bridge_token != quantower_token:
            raise HTTPException(401, "Jeton du bridge Quantower invalide")
        now = time.time()
        return {"connected": rt.orderflow.connected, "feeds": {
            k: {"age_s": round(now - v.ts, 1), "source": v.source, "last": v.last, "delta": v.delta,
                "cum_delta": v.cum_delta, "dom_bid": v.dom_bid, "dom_ask": v.dom_ask,
                "dom_imbalance": round(v.dom_imbalance, 3), "poc": v.poc, "absorption": v.absorption,
                "imbalances": len(v.imbalances)} for k, v in rt.orderflow.all().items()}}

    @app.post("/api/quantower/ingest")
    def quantower_ingest(payload: dict = Body(...), x_bridge_token: str | None = Header(default=None)):
        if not quantower_token or x_bridge_token != quantower_token:
            raise HTTPException(401, "Jeton du bridge Quantower invalide")
        items = payload.get("items") or [payload]
        rev = {v: k for k, v in getattr(rt, "quantower_map", {}).items()}
        for it in items:
            sym = str(it.get("symbol", "")).upper()
            sym = rev.get(sym, rev.get(sym[:2], sym))
            rt.orderflow.update(OrderFlowSnapshot(
                symbol=sym, ts=time.time(), source="quantower", last=float(it.get("last", 0)),
                delta=float(it.get("delta", 0)), cum_delta=float(it.get("cum_delta", 0)),
                buy_volume=float(it.get("buy_volume", 0)), sell_volume=float(it.get("sell_volume", 0)),
                poc=it.get("poc"), vah=it.get("vah"), val=it.get("val"), dom_bid=float(it.get("dom_bid", 0)),
                dom_ask=float(it.get("dom_ask", 0)), imbalances=it.get("imbalances", []), absorption=it.get("absorption")))
        return {"ok": True, "received": len(items)}

    # ---------- état ----------
    @app.get("/api/status")
    def status(u: str = Depends(user)):
        return J(rt.status())

    @app.get("/api/dashboard")
    def dashboard(u: str = Depends(user)):
        perf = rt.performance()
        src = {t["ticket"]: t for t in rt.store.trades(status="open", limit=500)}
        positions = []
        seen = rt.guardian.snapshot()
        for p in rt.broker.positions(None):
            t = src.get(p.ticket, {})
            an = t.get("analysis") or {}
            evs = t.get("events") or []
            positions.append({**vars(p), "source": t.get("source") or ("agent" if p.magic == rt.magic else "externe"),
                              "family": an.get("family") if isinstance(an, dict) else None,
                              "sl_initial": t.get("sl_initial"), "risk_amount": t.get("risk_amount"),
                              "events": evs, "guardian": seen.get(str(p.ticket)),
                              "guardian_last": evs[-1]["event"] if evs and isinstance(evs[-1], dict) else None})
        return J({"status": rt.status(), "positions": positions,
                  "recent_trades": rt.store.trades(limit=12),
                  "watch": rt.opportunity_board(15),
                  "decisions": rt.store.events(15, category="décision"),
                  "events": [e for e in rt.store.events(60) if e["category"] != "décision"][:12],
                  "performance": {k: v for k, v in perf.items() if k != "equity_curve"},
                  "equity": rt.store.equity_curve(500)})

    @app.get("/api/positions")
    def positions(u: str = Depends(user)):
        out = []
        trades = {t["ticket"]: t for t in rt.store.trades(status="open")}
        for p in rt.broker.positions(None):
            d = vars(p).copy()
            t = trades.get(p.ticket, {})
            an = t.get("analysis") or {}
            d.update(strategy=t.get("strategy"), sl_initial=t.get("sl_initial"), risk_amount=t.get("risk_amount"),
                     events=t.get("events"), trail=t.get("trail"),
                     family=an.get("family") if isinstance(an, dict) else None,
                     source=t.get("source") or ("agent" if p.magic == rt.magic else "externe"))
            out.append(d)
        return J({"positions": out, "orders": rt.broker.pending_orders()})

    @app.get("/api/trades")
    def trades(status: str | None = None, symbol: str | None = None, strategy: str | None = None, limit: int = 300,
               source: str | None = None, u: str = Depends(user)):
        return J(rt.store.trades(status, limit, symbol, strategy, source))

    @app.get("/api/performance")
    def performance(u: str = Depends(user)):
        return J(rt.performance())

    @app.get("/api/events")
    def events(limit: int = 100, category: str | None = None, u: str = Depends(user)):
        return J(rt.store.events(min(limit, 1000), category))

    @app.get("/api/decisions")
    def decisions(limit: int = 100, u: str = Depends(user)):
        """Journal lisible : chaque idée détectée et ce que l'agent en a fait, plus la surveillance en cours."""
        return J({"decisions": rt.store.events(min(limit, 500), category="décision"),
                  "watch": rt.opportunity_board(30), "macro": rt.status().get("macro"),
                  "discipline": rt.discipline.summary(), "active_mode": rt.active.summary()})

    @app.get("/api/calendar")
    def calendar(u: str = Depends(user)):
        return J({"events": rt.calendar.upcoming(72), "error": rt.calendar.error})

    # ---------- risque ----------
    @app.get("/api/risk")
    def risk(u: str = Depends(user)):
        rs = rt.store.get("risk_state") or {}
        acct = rt.broker.account()
        pos = rt.broker.positions(rt.magic)
        exposure: dict[str, float] = {}
        total = 0.0
        for p in pos:
            r = rt.risk.position_risk(p, rt.broker.value_per_price_unit)
            pct = 100 * r / acct.equity if acct.equity else 0
            total += pct
            sgn = 1 if p.direction == "BUY" else -1
            exposure[p.symbol[:3]] = exposure.get(p.symbol[:3], 0) + sgn * pct
            exposure[p.symbol[3:6]] = exposure.get(p.symbol[3:6], 0) - sgn * pct
        cfg = rt.risk.cfg
        day = 100 * (rs.get("day_start_equity", acct.equity) - acct.equity) / rs.get("day_start_equity", acct.equity)
        week = 100 * (rs.get("week_start_equity", acct.equity) - acct.equity) / rs.get("week_start_equity", acct.equity)
        dd = 100 * (rs.get("peak_equity", acct.equity) - acct.equity) / rs.get("peak_equity", acct.equity)
        blocked = [s for s in rt.store.signals(40) if s["status"] == "blocked"][:10]
        return J({"config": cfg.to_dict(), "usage": {"daily_loss_pct": day, "weekly_loss_pct": week, "drawdown_pct": dd,
                                                     "open_positions": len(pos), "open_risk_pct": total, "exposure": exposure},
                  "halted": rt.halted, "halt_reason": rt.halt_reason, "recent_rejections": blocked})

    @app.put("/api/risk")
    def update_risk(body: dict = Body(...), u: str = Depends(user)):
        cur = rt.risk.cfg.to_dict()
        allowed = {k for k in cur if k not in ("max_spread_pips", "max_sl_pips", "max_per_symbol")}
        bounds = {"risk_per_trade_pct": (0.05, 2.0), "max_daily_loss_pct": (0.5, 10), "max_weekly_loss_pct": (1, 20),
                  "max_drawdown_pct": (2, 30), "max_open_positions": (1, 11), "max_total_risk_pct": (0.1, 10),
                  "max_currency_exposure_pct": (0.1, 10), "min_rr": (0.5, 5.0),
                  "max_margin_frac": (0.05, 1.0)}
        for k, v in body.items():
            if k in allowed:
                lo, hi = bounds.get(k, (-1e9, 1e9))
                v = type(cur[k])(v)
                if not lo <= v <= hi:
                    raise HTTPException(400, f"{k} hors bornes [{lo}, {hi}]")
                cur[k] = v
        rt.risk.cfg = RiskConfig.from_dict(cur)
        rt.store.set("risk_config", cur)
        rt.store.log("contrôle", f"Paramètres de risque modifiés par {u}", data=body)
        return J({"ok": True, "config": cur})

    # ---------- contrôle ----------
    @app.post("/api/control/{action}")
    def control(action: str, body: dict = Body(default={}), u: str = Depends(user)):
        by = f"app:{u}"
        acts = {"auto_on": lambda: rt.set_auto(True, by), "auto_off": lambda: rt.set_auto(False, by),
                "pause": lambda: rt.pause(by), "resume": lambda: rt.resume(by),
                "evening_on": lambda: rt.set_evening(True, by), "evening_off": lambda: rt.set_evening(False, by),
                "reopen_on": lambda: rt.set_reopen(True, by), "reopen_off": lambda: rt.set_reopen(False, by),
                "force_best": lambda: rt.force_best(by),
                "emergency_stop": lambda: rt.emergency_stop(bool(body.get("close_all", True)), by),
                "reset_safety": lambda: rt.reset_safety(by),
                "close": lambda: rt.close_position(int(body["ticket"]), by),
                "telegram_test": lambda: (rt.telegram.send("✅ Test de notification depuis l'application") or
                                          ("Message envoyé" if rt.telegram.enabled else "Telegram non configuré")),
                "analyze_now": lambda: (rt.cycle() or "Cycle d'analyse exécuté")}
        if action not in acts:
            raise HTTPException(404, "Action inconnue")
        return {"ok": True, "message": acts[action](), "status": _clean(rt.status())}

    # ---------- application Web ----------
    if WEB.exists():
        app.mount("/static", StaticFiles(directory=WEB), name="static")

        @app.get("/manifest.webmanifest")
        def manifest():
            return FileResponse(WEB / "manifest.webmanifest", media_type="application/manifest+json")

        @app.get("/sw.js")
        def sw():
            return FileResponse(WEB / "sw.js", media_type="application/javascript", headers={"Cache-Control": "no-cache"})

        @app.get("/")
        def index():
            return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache"})

    return app
