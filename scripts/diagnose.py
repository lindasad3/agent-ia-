"""Diagnostic de l'agent en direct (à lancer sur le VPS, agent en marche) : pourquoi il passe — ou non — des ordres.

    .venv\\Scripts\\python scripts\\diagnose.py            # 7 derniers jours
    .venv\\Scripts\\python scripts\\diagnose.py --days 14

Lit la base de l'agent (heartbeat, décisions, refus, trades, état de risque). N'affiche aucun secret.
Le rapport est aussi écrit dans reports/diagnostic_<date>.txt.
"""
import argparse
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
    rs = store.get("risk_state") or {}
    p(f"   équité début de jour {rs.get('day_start_equity')} · semaine {rs.get('week_start_equity')} · "
      f"plus haut {rs.get('peak_equity')}")

    evs = [e for e in store.events(2000) if e["ts"] and datetime.fromisoformat(e["ts"]) >= since]
    p(f"\n2) Journal des décisions ({a.days:.0f} j) :")
    dec = [e for e in evs if e["category"] == "décision"]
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

    warn = [e for e in evs if e["level"] in ("warning", "error") and e["category"] in ("analyse", "connexion", "erreur", "gestion")]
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
    gev = [e for e in evs if e["category"] == "gestion"]
    p(f"   actions du gardien (journal) : {len(gev)}")
    for e in gev[:8]:
        p(f"     {e['ts'][:16]} {e['message'][:110]}")

    sigs = [x for x in store.signals(1000, status="blocked")
            if x.get("created_at") and datetime.fromisoformat(x["created_at"]) >= since]
    p(f"\n5) Refus du Risk Engine ({a.days:.0f} j) : {len(sigs)}")
    rc = Counter()
    for x in sigs:
        for c in (x.get("risk_checks") or []):
            if not c.get("ok"):
                rc[f"{x.get('symbol')} · {c['name']}"] += 1
    for k, v in rc.most_common(8):
        p(f"   {v:>3} × {k}")

    out = ROOT / "reports" / f"diagnostic_{now:%Y%m%d-%H%M}.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("\n".join(OUT), encoding="utf-8")
    print(f"\nRapport enregistré : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
