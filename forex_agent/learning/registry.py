"""Registre des versions du modèle : aucune mise à jour n'est activée sans validation hors échantillon."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
MODELS = ROOT / "models"
REGISTRY = MODELS / "registry.json"
# Résultats propres à la machine (tests sur données inédites, activation) : non versionnés, pour que
# « git pull » sur le VPS ne soit jamais bloqué par un conflit sur registry.json.
LOCAL = MODELS / "registry.local.json"


def _read_json(path: Path, default: Any) -> Any:
    """UTF-8 ; repli cp1252 pour un fichier écrit par un Python Windows lancé sans mode UTF-8."""
    if not path.exists():
        return default
    raw = path.read_bytes()
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return json.loads(raw.decode("cp1252"))


def _load_local() -> dict[str, Any]:
    return _read_json(LOCAL, {"active": None, "versions": {}})


def load() -> dict[str, Any]:
    reg = _read_json(REGISTRY, {"active": None, "versions": []})
    loc = _load_local()
    known = {v["version"] for v in reg["versions"]}
    reg["versions"] += [v for v in loc.get("extra", []) if v["version"] not in known]  # versions créées sur le VPS
    for v in reg["versions"]:
        o = loc["versions"].get(v["version"])
        if o:
            v.update({k: o[k] for k in ("status", "gate") if k in o})
            v["forward_tests"] = v.get("forward_tests", []) + o.get("forward_tests", [])
        fw = v.get("forward_tests") or []
        if fw and not fw[-1].get("passed") and v.get("status") == "candidate":  # fichier local écrit avant cette règle
            p = fw[-1].get("period") or ["?", "?"]
            v["status"], v["gate"] = "rejected", [f"échec du test sur données inédites ({str(p[0])[:10]} → {str(p[1])[:10]})"]
    if loc.get("active"):
        reg["active"] = loc["active"]
        for v in reg["versions"]:
            if v["status"] == "active" and v["version"] != loc["active"]:
                v["status"] = "retired"
    return reg


def save(reg: dict[str, Any]) -> None:
    MODELS.mkdir(exist_ok=True)
    REGISTRY.write_text(encoding="utf-8", data=json.dumps(reg, indent=2, ensure_ascii=False, default=str))


def gate(candidate: dict, active: dict | None, max_dd_pct: float = 15.0) -> tuple[bool, list[str]]:
    """Critères de promotion d'une nouvelle version."""
    m = candidate["oos_metrics"]
    reasons = []
    ok = True
    if (m.get("n_trades") or 0) < 30:
        ok = False; reasons.append(f"moins de 30 trades hors échantillon ({m.get('n_trades')})")
    if (m.get("expectancy_r") or -1) <= 0:
        ok = False; reasons.append(f"espérance OOS non positive ({m.get('expectancy_r')})")
    if (m.get("profit_factor") or 0) < 1.1:
        ok = False; reasons.append(f"profit factor OOS < 1.1 ({m.get('profit_factor')})")
    if (m.get("max_drawdown_pct") or 0) > max_dd_pct:
        ok = False; reasons.append(f"drawdown OOS > {max_dd_pct}% ({m.get('max_drawdown_pct')})")
    if active and ok:
        am = active["oos_metrics"]
        if (m.get("expectancy_r") or 0) < (am.get("expectancy_r") or 0) * 0.9:
            ok = False; reasons.append("moins performante que la version active")
    if ok:
        reasons.append("tous les critères OOS sont satisfaits")
    return ok, reasons


def register(candidate: dict) -> dict:
    reg = load()
    active = next((v for v in reg["versions"] if v["version"] == reg.get("active")), None)
    ok, reasons = gate(candidate, active)
    if ok and candidate.get("oos_consulted"):
        # La période OOS a déjà servi à concevoir cette version : elle ne prouve plus rien à elle seule.
        # Candidate = utilisable en démo, activée seulement par un test sur données inédites (record_forward).
        ok = False
        candidate["status"] = "candidate"
        reasons.append("OOS consulté pendant la conception : activation uniquement après test forward sur données inédites")
    else:
        candidate["status"] = "active" if ok else "rejected"
    candidate["gate"] = reasons
    candidate["registered_at"] = datetime.now(timezone.utc).isoformat()
    if ok:
        for v in reg["versions"]:
            if v["status"] == "active":
                v["status"] = "retired"
        reg["active"] = candidate["version"]
    reg["versions"].append(candidate)
    save(reg)
    return candidate


def active_version() -> dict | None:
    reg = load()
    return next((v for v in reg["versions"] if v["version"] == reg.get("active")), None)


def latest_version() -> dict | None:
    reg = load()
    return reg["versions"][-1] if reg["versions"] else None


def add_local_version(candidate: dict) -> None:
    """Version entraînée sur la machine (ex. historique long MT5) : enregistrée hors Git, jamais active d'office."""
    loc = _load_local()
    loc.setdefault("extra", [])
    loc["extra"] = [v for v in loc["extra"] if v["version"] != candidate["version"]] + [candidate]
    MODELS.mkdir(exist_ok=True)
    LOCAL.write_text(encoding="utf-8", data=json.dumps(loc, indent=2, ensure_ascii=False, default=str))


def record_forward(version: str, result: dict) -> dict:
    """Enregistre un test sur données inédites (fichier local) ; une version qui le réussit devient active."""
    if not any(x["version"] == version for x in load()["versions"]):
        raise KeyError(version)
    loc = _load_local()
    o = loc["versions"].setdefault(version, {})
    o.setdefault("forward_tests", []).append({k: result[k] for k in ("run_at", "period", "symbols", "metrics", "passed",
                                                                      "gate", "skipped", "coverage") if k in result}
                                             | {"report": result.get("report")})
    if result["passed"]:
        o["status"] = "active"
        o["gate"] = [f"validée par test sur données inédites ({result['period'][0][:10]} → {result['period'][1][:10]})"]
        loc["active"] = version
    else:
        o["status"] = "rejected"
        m = result.get("metrics") or {}
        o["gate"] = [f"échec du test sur données inédites ({result['period'][0][:10]} → {result['period'][1][:10]}) : "
                     + "; ".join(result.get("gate") or []) + (f" — {m.get('n_trades')} trades, PF {m.get('profit_factor')}"
                                                               if m else "")]
        if loc.get("active") == version:
            loc["active"] = None
    MODELS.mkdir(exist_ok=True)
    LOCAL.write_text(encoding="utf-8", data=json.dumps(loc, indent=2, ensure_ascii=False, default=str))
    return next(x for x in load()["versions"] if x["version"] == version)
