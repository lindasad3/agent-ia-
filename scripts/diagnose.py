"""Diagnostic de l'agent en direct (à lancer sur le VPS, agent en marche) : pourquoi il passe — ou non — des ordres.

    .venv\\Scripts\\python scripts\\diagnose.py            # 7 derniers jours
    .venv\\Scripts\\python scripts\\diagnose.py --days 14

Lit la base de l'agent, le registre des versions et, si FXA_API_PASSWORD est défini, l'état en direct via l'API
locale. N'affiche aucun secret. Le rapport est aussi écrit dans reports/diagnostic_<date>.txt.
"""
import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

from forex_agent.config import Settings  # noqa: E402
from forex_agent.storage.db import Store  # noqa: E402

OUT: list[str] = []


def p(line: str = "") -> None:
    print(line, flush=True)
    OUT.append(line)


def ts(x) -> datetime | None:
    if x is None:
        return None
    if isinstance(x, datetime):
        return x if x.tzinfo else x.replace(tzinfo=timezone.utc)
    try:
        d = datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def api_state(st: Settings) -> dict:
    """État en direct via l'API locale (nécessite FXA_API_PASSWORD dans .env)."""
    if st.api_password is None:
        return {"error": "FXA_API_PASSWORD absent de .env : état lu dans la base uniquement"}
    import httpx
    base = f"http://127.0.0.1:{st.api_port}"
    try:
        tok = httpx.post(f"{base}/api/auth/login", json={"username": st.api_user, "password": st.api_password.get_secret_value()},
                         timeout=10).json()["token"]
        h = {"Authorization": f"Bearer {tok}"}
        out = {"status": httpx.get(f"{base}/api/status", headers=h, timeout=20).json()}
        r = httpx.get(f"{base}/api/hunter/stats", headers=h, timeout=20)
        out["hunter"] = r.json() if r.status_code == 200 else None
        out["opps"] = httpx.get(f"{base}/api/opportunities", headers=h, timeout=20).json()
        return out
    except Exception as e:  # noqa: BLE001
        return {"error": f"API locale injoignable ({e}) : l'agent tourne-t-il ?"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7)
    a = ap.parse_args()
    st = Settings()
    store = Store(st.db_url)
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=a.days)
    live = api_state(st)
    status = live.get("status") or {}
    rt_kv = store.get("runtime") or {}
    p(f"=== Diagnostic de l'agent — {now:%Y-%m-%d %H:%M} UTC — {a.days} derniers jours ===")
    if live.get("error"):
        p(f"(i) {live['error']}")

    from forex_agent.symbols import fx_market_open, fx_next_open
    market_open = fx_market_open(now)
    if not market_open:
        p(f"🌙 MARCHÉ FOREX FERMÉ (week-end) : aucune nouvelle bougie, donc aucune opportunité ni aucun ordre possible. "
          f"Réouverture : {['lundi', 'mardi', 'mercredi', 'jeudi', 'vendredi', 'samedi', 'dimanche'][fx_next_open(now).weekday()]} "
          f"{fx_next_open(now):%d/%m %H:%M} UTC.")

    # 1 ---------------------------------------------------------------------------------------------------
    p("\n1) L'agent analyse-t-il le marché en direct ?")
    hb = store.get("heartbeat") or {}
    last = ts(hb.get("ts"))
    if last:
        age = (now - last).total_seconds()
        p(f"   Dernier cycle : {last:%Y-%m-%d %H:%M:%S} UTC (il y a {age:.0f} s) → "
          f"{'OUI, boucle active' if age < 180 else 'NON : aucune boucle depuis plus de 3 min (agent arrêté ou bloqué)'}")
    else:
        p("   Aucun cycle enregistré dans la base.")
    if status:
        p(f"   Broker : {status.get('broker', {}).get('name')} connecté = {status.get('broker', {}).get('connected')} · "
          f"cycle toutes les {st.loop_seconds:.0f} s")
    errs = [e for e in store.events(2000) if ts(e["ts"]) and ts(e["ts"]) >= now - timedelta(hours=24)
            and e["level"] in ("warning", "error") and e["category"] in ("analyse", "hunter", "connexion", "erreur")]
    p(f"   Alertes d'analyse/connexion sur 24 h : {len(errs)}" + (f" — dernière : {errs[0]['message'][:120]}" if errs else ""))

    # 2 ---------------------------------------------------------------------------------------------------
    p("\n2) L'Opportunity Hunter est-il chargé ?")
    hun = (status.get("hunter") or {}) if status else {}
    if status:
        p(f"   Hunter activé : {hun.get('enabled')} · unités scannées : {', '.join(hun.get('scan_tfs') or [])} · "
          f"{hun.get('pairs')} paires × {hun.get('strategies')} stratégies actives · dernier scan {hun.get('at')} "
          f"({hun.get('live')} opportunité(s) vivante(s), {hun.get('duration_ms')} ms)")
    else:
        p(f"   (réglage .env) FXA_HUNTER_ENABLED = {st.hunter_enabled} ; unités par défaut {st.scan_timeframes} "
          "(remplacées par celles du modèle s'il en définit)")
    starts = [e for e in store.events(3000, category="system") if "Agent démarré" in e["message"]]
    if starts:
        p(f"   Dernier démarrage : {starts[0]['ts']} — {starts[0]['message']}")

    # 3 ---------------------------------------------------------------------------------------------------
    p("\n3) Quelle version du modèle est utilisée ?")
    model = status.get("model") or {}
    if model:
        p(f"   Version chargée : {model.get('version')} · statut {model.get('status')} · validée = {model.get('validated')}")
        if model.get("warning"):
            p(f"   Avertissement : {model['warning']}")
    from forex_agent.brain.factory import best_unvalidated
    from forex_agent.learning import registry
    reg = registry.load()
    p(f"   .env : FXA_MODEL_VERSION = {st.model_version or '(vide : choix automatique)'} · "
      f"FXA_ALLOW_UNVALIDATED_MODEL = {st.allow_unvalidated_model}")
    bu = best_unvalidated(reg)
    p(f"   Version active du registre : {reg.get('active') or 'aucune'} · choix automatique sans version validée : "
      f"{bu['version'] if bu else 'aucune'}")
    for v in reg["versions"]:
        fw = (v.get("forward_tests") or [])
        fwm = (fw[-1].get("metrics") or {}) if fw else {}
        p(f"     - {v['version']:<12} {v.get('status', '?'):<10} " + (f"forward : PF {fwm.get('profit_factor')} sur {fwm.get('n_trades')} trades"
                                                                       if fw else (v.get('gate') or [''])[0][:90]))

    # 4 ---------------------------------------------------------------------------------------------------
    p("\n4) Le rejet de v8 bloque-t-il les nouvelles opportunités ?")
    if not st.allow_unvalidated_model and not reg.get("active"):
        p("   OUI : aucune version n'est validée et FXA_ALLOW_UNVALIDATED_MODEL=false → l'agent n'a AUCUNE statistique "
          "et ne propose aucun trade.")
    else:
        p("   Non directement : sur compte démo avec FXA_ALLOW_UNVALIDATED_MODEL=true, une version rejetée reste utilisable. "
          "En revanche le Hunter ne trade que les stratégies@unités de temps rentables après coûts dans cette version "
          "(point 5) et seulement si l'espérance nette de l'opportunité ≥ +0,05 R.")
    if model.get("version") and model.get("status") == "rejected":
        p(f"   La version chargée ({model['version']}) est rejetée : elle tourne quand même en démo, avec ses propres règles.")

    # 5 ---------------------------------------------------------------------------------------------------
    p("\n5) Stratégies autorisées à proposer des trades")
    trad = (live.get("hunter") or {}).get("tradable") or hun.get("tradable")
    if trad is not None:
        p(f"   Autorisées : {', '.join(trad) or 'AUCUNE'}")
        p("   Toutes les autres combinaisons stratégie@unité de temps sont scannées et affichées « surveillées », jamais tradées.")
    else:
        p("   (nécessite l'API en direct)")
    cfg = (live.get("opps") or {}).get("config") or {}
    if cfg:
        p(f"   Seuils du Hunter : espérance nette ≥ {cfg.get('min_ev_r')} R · score ≥ {cfg.get('min_score')} · "
          f"{cfg.get('max_new_per_round')} entrée(s) par cycle · timing {'actif' if cfg.get('use_timing') else 'désactivé'}")

    # 6 ---------------------------------------------------------------------------------------------------
    p("\n6) Opportunités par heure (uniques, compteurs du Hunter)")
    hourly = store.get("hunt_hourly") or {}
    keys = sorted(hourly, reverse=True)[:24]
    if keys:
        p("   Heure (UTC)       Détectées Classées Éligibles Acceptées Ignorées  Motif principal")
        for k in keys:
            h = hourly[k]
            top = h["reasons"][0] if h.get("reasons") else ("-", 0)
            p(f"   {k}  {h['detected']:>9} {h['ranked']:>8} {h['eligible']:>9} {h['accepted']:>9} {h['ignored']:>8}  "
              f"{top[0][:60]} ({top[1]}){' [BLOQUÉ]' if h.get('blocked') else ''}")
        tot = {f: sum(hourly[k][f] for k in keys) for f in ("detected", "ranked", "eligible", "accepted", "ignored")}
        p(f"   Total {len(keys)} h : {tot}")
    else:
        p("   Aucun compteur horaire (fonction ajoutée le 29/11 : ils apparaissent après mise à jour et redémarrage).")
    sigs = [s for s in store.signals(5000) if ts(s["created_at"]) and ts(s["created_at"]) >= since]
    by_day: dict[str, Counter] = {}
    for s in sigs:
        by_day.setdefault(f"{ts(s['created_at']):%Y-%m-%d}", Counter())[s["status"]] += 1
    p(f"   Signaux transmis au Risk Engine sur {a.days} j (par jour) :")
    for d in sorted(by_day, reverse=True):
        p(f"     {d} : {dict(by_day[d])}")
    if not by_day:
        p("     aucun")

    # 7 ---------------------------------------------------------------------------------------------------
    p("\n7) Motifs exacts empêchant l'ouverture d'ordres")
    paused = status.get("paused", rt_kv.get("paused"))
    halted = status.get("halted", rt_kv.get("halted"))
    reason = status.get("halt_reason", rt_kv.get("halt_reason"))
    if not market_open:
        p("   ⛔ Motif n°1 : marché fermé (week-end). Rien d'autre à corriger tant qu'il est fermé.")
    p(f"   État : mode {status.get('mode', rt_kv.get('mode'))} · exécution auto {'ON' if status.get('auto_trading', rt_kv.get('auto_trading')) else 'OFF'} · "
      f"pause {paused} · arrêt de sécurité {halted}" + (f" → « {reason} »" if reason else ""))
    if halted and reason and reason.startswith("Drawdown"):
        p("   ⛔ BLOCAGE TOTAL : drawdown maximal atteint. Les entrées restent bloquées jusqu'à la « réinitialisation de "
          "sécurité » (application → Risk Management). C'est voulu : intervention humaine requise.")
    elif paused or halted:
        p("   ⛔ Les nouvelles entrées sont bloquées tant que l'agent est en pause / arrêté (voir motif).")
    rs = store.get("risk_state") or {}
    eq = (status.get("account") or {}).get("equity")
    if rs and eq:
        dd = 100 * (rs.get("peak_equity", eq) - eq) / rs.get("peak_equity", eq)
        wk = 100 * (rs.get("week_start_equity", eq) - eq) / rs.get("week_start_equity", eq)
        dy = 100 * (rs.get("day_start_equity", eq) - eq) / rs.get("day_start_equity", eq)
        rc = store.get("risk_config") or {}
        p(f"   Pertes mesurées : jour {dy:.2f} % (max {rc.get('max_daily_loss_pct', 3.0)}) · semaine {wk:.2f} % "
          f"(max {rc.get('max_weekly_loss_pct', 6.0)}) · depuis le plus haut {dd:.2f} % (max {rc.get('max_drawdown_pct', 10.0)})"
          f" — plus haut retenu {rs.get('peak_equity')}")
    agg: Counter = Counter()
    for k in keys:
        for r, n in hourly[k].get("reasons") or []:
            agg[r] += n
    if agg:
        p("   Motifs du Hunter (24 dernières heures, opportunités uniques) :")
        for r, n in agg.most_common(10):
            p(f"     {n:>5} × {r}")
    fails: Counter = Counter()
    for s in sigs:
        if s["status"] == "blocked":
            for c in s.get("risk_checks") or []:
                if not c.get("ok"):
                    fails[c.get("name")] += 1
    if fails:
        p(f"   Refus du Risk Engine sur {a.days} j (contrôle en échec) :")
        for r, n in fails.most_common(10):
            p(f"     {n:>5} × {r}")
    sec = [e for e in store.events(3000) if e["category"] in ("sécurité", "risque", "contrôle") and ts(e["ts"]) and ts(e["ts"]) >= since]
    if sec:
        p("   Derniers événements sécurité / risque / contrôle :")
        for e in sec[:10]:
            p(f"     {e['ts']} [{e['category']}] {e['message'][:140]}")

    # 8 ---------------------------------------------------------------------------------------------------
    p("\n8) Validation humaine (mode manuel)")
    tg = status.get("telegram") or {}
    p(f"   Telegram : configuré = {st.telegram_token is not None} · connecté = {tg.get('connected')} · "
      f"{len(st.telegram_chat_ids)} chat(s) autorisé(s)" + (f" · erreur : {tg.get('error')}" if tg.get("error") else ""))
    st_counts = Counter(s["status"] for s in sigs)
    p(f"   Signaux sur {a.days} j : {dict(st_counts)}")
    deciders = Counter((s.get("decided_by") or "?").split(":")[0] for s in sigs if s["status"] in ("approved", "executed", "rejected", "expired"))
    if deciders:
        p(f"   Décidés par : {dict(deciders)}")
    restarted = sum(1 for s in sigs if (s.get("decided_by") or "").startswith("redémarrage"))
    if restarted:
        p(f"   ⚠ {restarted} signal(s) perdu(s) car l'agent a redémarré pendant l'attente de validation.")
    p("   En mode manuel, chaque signal expire 30 min après son émission s'il n'est pas validé (✅ Telegram ou application) ; "
      "le risque est recontrôlé au prix du moment de la validation.")

    # 9 ---------------------------------------------------------------------------------------------------
    p("\n9) Taille des ordres (lots)")
    acct = status.get("account") or {}
    rc = store.get("risk_config") or {}
    risk_pct = rc.get("risk_per_trade_pct", 1.0)
    if acct.get("equity") is not None:
        p(f"   Compte : solde {acct.get('balance')} {acct.get('currency')} · equity {acct.get('equity')} · risque par trade {risk_pct} % "
          f"= {acct['equity'] * risk_pct / 100:.2f} {acct.get('currency')} par trade")
    p("   Règle : lot = (equity × risque %) ÷ (distance au stop × valeur d'un point par lot), arrondi AU-DESSOUS au pas du broker. "
      "L'agent ne fixe jamais 0,1 lot : un stop deux fois plus large donne un lot deux fois plus petit, pour le même risque.")
    trades = [t for t in store.trades(limit=200) if ts(t["open_time"]) and ts(t["open_time"]) >= since]
    if trades:
        p("   Ouverture (UTC)   Origine  Paire   Sens  Lot    Stop(pips)  Risque     Risque %  Détail du Risk Engine")
        from forex_agent.symbols import get_spec
        for t in trades[:20]:
            spec = get_spec(t["symbol"])
            sl_pips = spec.pips(abs((t.get("entry_price") or 0) - (t.get("sl_initial") or t.get("sl") or 0))) if t.get("sl_initial") or t.get("sl") else None
            detail = ""
            if t.get("signal_id"):
                sg = store.signal(t["signal_id"])
                c = next((c for c in (sg or {}).get("risk_checks") or [] if c.get("name") == "Volume calculable"), None)
                detail = c.get("detail", "") if c else ""
            src = t.get("source") or "agent"
            origin = ((t.get("analysis") or {}).get("origin") or "") if src != "agent" else ""
            is_test = src != "agent" and ("test" in origin or (not origin and float(t.get("volume") or 0) == 0.01))
            p(f"   {ts(t['open_time']):%m-%d %H:%M}       {src:<8} {t['symbol']:<7} {t['direction']:<5} {t['volume']:<6} "
              f"{(f'{sl_pips:.1f}' if sl_pips else '-'):>10}  {str(round(t.get('risk_amount') or 0, 2)):>9}  "
              f"{str(round(t.get('risk_pct') or 0, 2)):>7}  {detail}"
              + (f"  ← {origin}" if origin else "  ← ordre de TEST probable (mt5_check : lot minimum 0,01, fermé aussitôt)"
                 if is_test else "  ← ordre hors agent" if src != "agent" else ""))
        n_agent = sum(1 for t in trades if (t.get("source") or "agent") == "agent")
        p(f"   Ordres passés par l'agent lui-même sur la période : {n_agent}")
    else:
        p("   Aucun ordre sur la période.")

    out = ROOT / "reports" / f"diagnostic_{now:%Y%m%d-%H%M}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(OUT), encoding="utf-8")
    print(f"\nRapport enregistré : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
