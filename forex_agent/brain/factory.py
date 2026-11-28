"""Charge la version de modèle à utiliser en production à partir du registre."""
from __future__ import annotations

import json
from pathlib import Path

from ..learning import registry
from ..strategies.library import by_name, default_strategies
from .decision import BrainConfig, DecisionEngine
from .meta_model import MetaModel

ROOT = Path(__file__).resolve().parents[2]


def best_unvalidated(reg: dict) -> dict | None:
    """Sans version validée : la meilleure espérance hors échantillon (>= 30 trades), pas simplement la plus récente."""
    def score(v: dict) -> float:
        # la preuve la plus récente compte : test sur données inédites s'il existe, sinon hors échantillon
        fw = [f["metrics"] for f in v.get("forward_tests") or [] if (f.get("metrics") or {}).get("n_trades")]
        m = fw[-1] if fw else (v.get("oos_metrics") or {})
        return (m.get("expectancy_r") or -9) if (m.get("n_trades") or 0) >= 30 else -10
    vs = [v for v in reg.get("versions", []) if (ROOT / v.get("artifacts", "")).exists()]
    return max(vs, key=score) if vs else None


def load_engine(version: str | None = None, allow_unvalidated: bool = False,
                overrides: dict | None = None) -> tuple[DecisionEngine, dict]:
    """Retourne (moteur, info). Sans version validée, le moteur n'a aucune statistique et ne trade pas."""
    reg = registry.load()
    v = None
    if version:
        v = next((x for x in reg["versions"] if x["version"] == version), None)
    if v is None:
        v = registry.active_version()
    validated = v is not None and v.get("status") == "active"
    if v is None and allow_unvalidated:
        v = best_unvalidated(reg)
    if v is not None and v.get("status") != "active" and not allow_unvalidated:
        v = None  # une version rejetée n'est jamais chargée sans autorisation explicite (démo/paper)
    info = {"version": None, "status": "aucun modèle validé", "validated": False, "warning": ""}
    if v is None:
        eng = DecisionEngine(default_strategies(), {}, None, BrainConfig())
        info["warning"] = "Aucune version validée : l'agent analyse mais ne propose aucun trade."
        return eng, info
    mdir = ROOT / v["artifacts"]
    params = json.loads((mdir / "strategies.json").read_text(encoding="utf-8"))
    strategies = []
    for name, cfg in params.items():
        st = by_name(name)()
        st.params = {**st.params, **cfg["params"]}
        st.enabled = cfg.get("enabled", True)
        if overrides and name in overrides:
            st.enabled = bool(overrides[name])
        strategies.append(st)
    matrix = json.loads((mdir / "perf_matrix.json").read_text(encoding="utf-8"))
    meta = None
    mp = mdir / "meta_model.joblib"
    if v.get("meta_model_active") and mp.exists():
        meta = MetaModel.load(mp)
    cfg = BrainConfig(**{k: val for k, val in v.get("brain_config", {}).items() if k in BrainConfig.__dataclass_fields__})
    eng = DecisionEngine(strategies, matrix, meta, cfg)
    info = {"version": v["version"], "status": v.get("status"), "validated": validated, "entry_tf": v.get("entry_tf"),
            "kind": v.get("kind", "classic"), "scan_tfs": v.get("scan_tfs"), "hunter_config": v.get("hunter_config"),
            "risk_overrides": v.get("risk_overrides"), "exec_params": v.get("exec_params"), "family": v.get("family"),
            "oos_metrics": {k: (v.get("oos_metrics") or {}).get(k) for k in
                            ("n_trades", "return_pct", "profit_factor", "win_rate", "max_drawdown_pct", "expectancy_r")},
            "warning": "" if validated else (
                "Version candidate : critères hors échantillon atteints, mais cette période a servi à la concevoir — "
                "validation par test forward requise ; usage démo/paper uniquement." if v.get("status") == "candidate"
                else f"Version NON validée ({(v.get('gate') or ['critères OOS non atteints'])[0]}) — usage démo/paper uniquement.")}
    return eng, info
