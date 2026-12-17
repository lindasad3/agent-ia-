"""Diagnostic de l'agent en direct (à lancer sur le VPS, agent en marche) : pourquoi il passe — ou non — des ordres.

    .venv\\Scripts\\python scripts\\diagnose.py            # 7 derniers jours
    .venv\\Scripts\\python scripts\\diagnose.py --days 14

Lit la base de l'agent (heartbeat, décisions, refus, trades, état de risque). N'affiche aucun secret.
Le rapport est aussi écrit dans reports/diagnostic_<date>.txt.
"""
import argparse
import shutil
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

from forex_agent.brain.active import ActiveMode  # noqa: E402
from forex_agent.config import Settings  # noqa: E402
from forex_agent.storage.db import Store  # noqa: E402
from forex_agent.version import code_version  # noqa: E402

OUT: list[str] = []


def p(line: str = "") -> None:
    print(line, flush=True)
    OUT.append(line)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=float, default=7)
    a = ap.parse_args()
    st = Settings()
    store = Store(st.db_url)
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=a.days)
    p(f"=== Diagnostic agent épuré — {now:%Y-%m-%d %H:%M} UTC (base : {st.db_url.split('/')[-1]}) ===")

    hb = store.get("heartbeat") or {}
    ts = hb.get("ts")
    if ts:
        age = (now - datetime.fromisoformat(ts)).total_seconds()
        p(f"\n1) L'agent tourne-t-il ? Dernier cycle il y a {age:.0f} s "
          + ("✅" if age < 120 else "⚠ PLUS DE 2 MIN : agent arrêté ou bloqué"))
    else:
        p("\n1) L'agent tourne-t-il ? ⚠ aucun heartbeat : l'agent n'a jamais tourné sur cette base")
    disk, running = code_version(), hb.get("version")
    p(f"   version installée : {disk} · version qui tourne : {running or 'inconnue (agent pas encore redémarré)'}"
      + ("" if not running or running == disk else "  ⚠ DIFFÉRENTES : redémarre l'agent (update.ps1)"))
    rt = store.get("runtime") or {}
    p(f"   auto {'ON' if rt.get('auto_trading', True) else 'OFF'} · pause {rt.get('paused', False)} · "
      f"blocage {rt.get('halted', False)} {rt.get('halt_reason', '')}")
    if rt.get("metals_only"):
        p("   🥇 or et argent seulement (/metaux on) : aucune nouvelle position sur les autres instruments")
    rs = store.get("risk_state") or {}
    p(f"   équité début de jour {rs.get('day_start_equity')} · semaine {rs.get('week_start_equity')} · "
      f"plus haut {rs.get('peak_equity')}")
    am = ActiveMode(st.active_mode, store.get("active_mode"))
    if not am.state:
        p(f"   mode actif : {'pas encore lancé (redémarre l’agent)' if st.active_mode else 'désactivé (FXA_ACTIVE_MODE=false)'}")
    else:
        m = am.measure(store.trades(status="closed", limit=2000, source="agent"), now)
        c = am.cfg
        p(f"   mode actif : {am.state.get('status')} depuis le {am.state.get('since', '')[:10]} · "
          f"{m['n']}{f'/{c.trial_trades}' if c.trial_trades else ''} trades · jour {m['days']:.0f}/{c.trial_days:.0f} "
          f"(jugé {c.judged()}) · "
          + (f"moyenne {m['mean_r']:+.2f} R par trade · " if m["mean_r"] is not None else "")
          + f"net {m['net']:+.2f}" + ("" if st.active_mode else "  (désactivé par FXA_ACTIVE_MODE=false)"))
        if am.state.get("verdict"):
            p(f"   verdict de l'essai : {am.state['verdict']}")

    evs = [e for e in store.events(2000) if e["ts"] and datetime.fromisoformat(e["ts"]) >= since]
    p(f"\n2) Journal des décisions ({a.days:.0f} j) :")
    # lues par catégorie : un flot d'avertissements (ex. sauvegarde toutes les 20 s) ne doit pas les masquer
    dec = [e for e in store.events(5000, category="décision") if datetime.fromisoformat(e["ts"]) >= since]
    ideas, kinds, reasons = set(), Counter(), Counter()
    for e in dec:
        m = e["message"]
        ideas.add((e.get("data") or {}).get("id") or m.split(" — ")[0])
        sym = m.split(" ", 1)[0]
        if "✅ ordre exécuté" in m:
            kinds["ordres exécutés"] += 1
        for sep, k in (("écartée : ", "écartées"), ("en attente : ", "mises en attente")):
            if sep in m:
                kinds[k] += 1
                reasons[f"{sym} · {m.split(sep, 1)[1][:80]}"] += 1
    p(f"   idées vues : {len(ideas)}" + "".join(f" · {k} : {v}" for k, v in kinds.items()))
    if reasons:
        p("   motifs les plus fréquents (instrument · motif) :")
        for r, n in reasons.most_common(12):
            p(f"     {n:>3} × {r}")
    # par instrument : un marché qui ne trade jamais (ex. l'argent chez un nouveau broker) se voit ici, même noyé
    by_sym: dict[str, Counter] = {}
    seen_sym: dict[str, set] = {}
    for e in dec:
        m = e["message"]
        sym = m.split(" ", 1)[0]
        seen_sym.setdefault(sym, set()).add((e.get("data") or {}).get("id") or m.split(" — ")[0])
        for sep in ("écartée : ", "en attente : "):
            if sep in m:
                by_sym.setdefault(sym, Counter())[m.split(sep, 1)[1][:70]] += 1
        if "✅ ordre exécuté" in m:
            by_sym.setdefault(sym, Counter())["✅ ordre exécuté"] += 1
    from forex_agent.config import INSTRUMENTS
    p("   par instrument (idées vues · motif principal) :")
    for sym in list(dict.fromkeys([*INSTRUMENTS, *sorted(seen_sym)])):
        top = by_sym.get(sym, Counter()).most_common(1)
        n = len(seen_sym.get(sym, ()))
        p(f"     {sym:<7} {n:>3} idées · " + (f"{top[0][0]} ({top[0][1]})" if top else "aucune idée sur la période" if not n else "-"))

    warn = [e for e in evs if e["level"] in ("warning", "error")
            and e["category"] in ("analyse", "connexion", "erreur", "gestion", "exécution", "system")]
    p(f"\n3) Avertissements/erreurs ({len(warn)}) :")
    for e in warn[:10]:
        p(f"   {e['ts'][:16]} [{e['category']}] {e['message'][:110]}")

    trades = [t for t in store.trades(limit=1000, source="agent") if t.get("open_time")
              and datetime.fromisoformat(str(t["open_time"])).replace(tzinfo=timezone.utc) >= since.replace(tzinfo=timezone.utc)]
    closed = [t for t in trades if t.get("status") == "closed" and t.get("pnl") is not None]

    def fam(t):
        a = t.get("analysis")
        return a.get("family") if isinstance(a, dict) else None

    new_ = [t for t in closed if fam(t)]
    old_ = [t for t in closed if not fam(t)]
    p(f"\n4) Trades de l'agent ({a.days:.0f} j) : {len(trades)} ouverts dans la période, {len(closed)} clôturés")
    p(f"   agent épuré (nouveau) : {len(new_)} trades, net {sum(t['pnl'] for t in new_):+.2f}")
    if old_:
        p(f"   ancienne version (avant l'agent épuré) : {len(old_)} trades, net {sum(t['pnl'] for t in old_):+.2f}"
          "  ← ne juge pas le nouvel agent sur ceux-là")
    by = {}
    for t in new_:
        by.setdefault((fam(t), t["strategy"], t["symbol"]), []).append(t["pnl"])
    for (f_, strat, sym), v in sorted(by.items()):
        p(f"     {f_:<6} {strat:<17} {sym:<7} {len(v):>3} trades · gagnants {sum(x > 0 for x in v)} · net {sum(v):+.2f}")
    guard = sum(1 for t in new_ if t["analysis"].get("closed_by") == "gardien")
    p(f"   clôturés par le gardien : {guard}")
    gev = [e for e in store.events(2000, category="gestion") if datetime.fromisoformat(e["ts"]) >= since]
    p(f"   actions du gardien (journal) : {len(gev)}")
    for e in gev[:8]:
        p(f"     {e['ts'][:16]} {e['message'][:110]}")

    sigs = [x for x in store.signals(1000, status="blocked")
            if x.get("created_at") and datetime.fromisoformat(x["created_at"]) >= since]
    old_sigs = [x for x in sigs if not (x.get("analysis") or {}).get("family")]
    sigs = [x for x in sigs if (x.get("analysis") or {}).get("family")]
    p(f"\n5) Refus du Risk Engine ({a.days:.0f} j) : {len(sigs)} pour l'agent épuré"
      + (f" (+ {len(old_sigs)} de l'ancienne version, ignorés)" if old_sigs else ""))
    rc = Counter()
    for x in sigs:
        for c in (x.get("risk_checks") or []):
            if not c.get("ok"):
                rc[f"{x.get('symbol')} · {c['name']}"] += 1
    for k, v in rc.most_common(8):
        p(f"   {v:>3} × {k}")

    p("\n6) Sauvegarde et disque :")
    try:
        free = shutil.disk_usage(ROOT).free / 1e9
        p(f"   disque libre : {free:.1f} Go" + ("  ⚠ PRESQUE PLEIN" if free < 2 else ""))
    except OSError as e:
        p(f"   disque : illisible ({e})")
    bdir = Path(st.backup_dir)
    olds = sorted(bdir.glob("agent-*.db")) if bdir.exists() else []
    p(f"   dossier : {bdir} · {len(olds)} sauvegarde(s)" + (f", dernière : {olds[-1].name}" if olds else ""))
    nb = sum(1 for e in evs if e["category"] == "sauvegarde")
    if nb:
        p(f"   échecs de sauvegarde au journal ({a.days:.0f} j) : {nb}")
    test = bdir / "test-diagnostic.db"
    try:
        store.backup(test, keep=0)
        p("   test d'écriture d'une sauvegarde : ✅ OK")
    except Exception as e:  # noqa: BLE001
        p(f"   test d'écriture d'une sauvegarde : ❌ {type(e).__name__} : {e}")
    finally:
        try:
            test.unlink(missing_ok=True)
        except OSError:
            pass

    out = ROOT / "reports" / f"diagnostic_{now:%Y%m%d-%H%M}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(OUT), encoding="utf-8")
    print(f"\nRapport enregistré : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
