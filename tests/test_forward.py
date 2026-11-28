"""Forward test : pipeline complet sur données fournies par un chargeur (MT5 en production)."""
import json
from datetime import timedelta

import pandas as pd

from forex_agent.analysis.features import resample
from forex_agent.learning import registry
from forex_agent.learning.forward import run_forward
from tests.conftest import make_m1


def test_forward_pipeline_without_registering(monkeypatch, tmp_path):
    m1 = make_m1(days=560, seed=11)
    start = m1.index[0] + timedelta(days=500)
    calls = []

    def loader(sym, tf, a, b):
        calls.append((sym, tf))
        return resample(m1[(m1.index >= pd.Timestamp(a)) & (m1.index < pd.Timestamp(b))], tf)
    monkeypatch.setattr("forex_agent.learning.forward.ROOT", tmp_path)
    r = run_forward("v3", loader, start.to_pydatetime(), m1.index[-1].to_pydatetime(), symbols=["EURUSD"],
                    register=False, log=lambda *_: None)
    assert ("EURUSD", "M5") in calls and ("EURUSD", "D1") in calls and r["symbols"] == ["EURUSD"]
    assert r["coverage"]["EURUSD"] > 0.95
    assert "n_trades" in r["metrics"] and isinstance(r["passed"], bool) and r["gate"]
    assert (tmp_path / r["report"] / "REPORT.md").exists()


def test_record_forward_activates_on_pass(monkeypatch, tmp_path):
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    registry.save({"active": None, "versions": [{"version": "vX", "status": "rejected"}]})
    res = {"run_at": "now", "period": ["2026-03-01", "2026-11-27"], "symbols": ["EURUSD"], "metrics": {"n_trades": 40},
           "passed": True, "gate": ["ok"], "skipped": {}}
    v = registry.record_forward("vX", res)
    assert v["status"] == "active" and registry.load()["active"] == "vX"
    registry.record_forward("vX", {**res, "passed": False})
    assert len(registry.load()["versions"][0]["forward_tests"]) == 2
    # le fichier versionné n'est jamais modifié par un test sur le VPS
    assert json.loads((tmp_path / "registry.json").read_text())["versions"][0]["status"] == "rejected"


def test_coverage_detects_gaps():
    from forex_agent.learning.forward import coverage
    m1 = make_m1(days=60, seed=2)
    start, end = m1.index[0] + timedelta(days=10), m1.index[-1]
    assert coverage(m1, start, end) > 0.95
    holes = m1[(m1.index < start + timedelta(days=15)) | (m1.index > start + timedelta(days=35))]
    assert coverage(holes, start, end) < 0.7


def test_short_history_is_excluded_not_judged(monkeypatch, tmp_path):
    """Cas réel MT5 : seules les 100 000 dernières bougies existent -> paire exclue, pas de verdict trompeur."""
    m1 = make_m1(days=200, seed=4)
    start = m1.index[0] + timedelta(days=60)
    late = m1[m1.index > m1.index[0] + timedelta(days=150)]  # l'historique ne commence qu'après le début du test

    def loader(sym, tf, a, b):
        return resample(late[(late.index >= pd.Timestamp(a)) & (late.index < pd.Timestamp(b))], tf)
    monkeypatch.setattr("forex_agent.learning.forward.ROOT", tmp_path)
    import pytest
    with pytest.raises(RuntimeError, match="incomplet|insuffisant"):
        run_forward("v3", loader, start.to_pydatetime(), m1.index[-1].to_pydatetime(), symbols=["EURUSD"],
                    register=False, log=lambda *_: None)


def test_registry_reads_cp1252_local_file(monkeypatch, tmp_path):
    """Cas réel VPS : registry.local.json écrit en cp1252 par un Python Windows sans mode UTF-8."""
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    registry.save({"active": None, "versions": [{"version": "v3", "status": "rejected", "gate": ["critères"]}]})
    loc = {"active": None, "versions": {}, "extra": [{"version": "v5-long", "status": "rejected",
                                                       "gate": ["critères NON atteints", "activation : forward test requis"]}]}
    (tmp_path / "registry.local.json").write_bytes(json.dumps(loc, ensure_ascii=False).encode("cp1252"))
    reg = registry.load()
    assert [v["version"] for v in reg["versions"]] == ["v3", "v5-long"]
    assert reg["versions"][1]["gate"][0] == "critères NON atteints"
    registry.add_local_version({"version": "v6", "status": "rejected", "gate": ["é"]})  # réécrit en UTF-8
    assert (tmp_path / "registry.local.json").read_bytes().decode("utf-8")


def test_forward_hunter_version_scans_all_timeframes(monkeypatch, tmp_path):
    """Version « hunter » : bougies du broker pour chaque unité de temps scannée (M5/M15/H1) + rejeu du Hunter."""
    m1 = make_m1(days=470, seed=12)
    start = m1.index[0] + timedelta(days=440)
    calls = []

    def loader(sym, tf, a, b):
        calls.append(tf)
        return resample(m1[(m1.index >= pd.Timestamp(a)) & (m1.index < pd.Timestamp(b))], tf)
    monkeypatch.setattr("forex_agent.learning.forward.ROOT", tmp_path)
    r = run_forward("v6-hunter", loader, start.to_pydatetime(), m1.index[-1].to_pydatetime(), symbols=["EURUSD"],
                    register=False, log=lambda *_: None)
    assert {"M5", "M15", "H1", "M30", "H4", "D1"} <= set(calls)
    assert r["kind"] == "hunter" and r["scan_tfs"] == ["M5", "M15", "H1"] and "n_trades" in r["metrics"]


def test_version_designed_with_oos_stays_candidate_until_forward(monkeypatch, tmp_path):
    """Une version qui passe les critères OOS mais dont l'OOS a servi à la concevoir n'est pas activée :
    elle reste « candidate » (démo seulement) jusqu'à un test sur données inédites réussi."""
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    registry.save({"active": None, "versions": []})
    good = {"n_trades": 200, "expectancy_r": 0.13, "profit_factor": 1.3, "max_drawdown_pct": 7.0}
    v = registry.register({"version": "vH", "oos_metrics": good, "oos_consulted": True})
    assert v["status"] == "candidate" and registry.load()["active"] is None and "forward" in v["gate"][-1]
    res = {"run_at": "now", "period": ["2026-03-01", "2026-11-27"], "symbols": ["EURUSD"], "metrics": {"n_trades": 40},
           "passed": True, "gate": ["ok"], "skipped": {}}
    assert registry.record_forward("vH", res)["status"] == "active"


def test_failed_forward_rejects_candidate_and_latest_evidence_ranks_versions(monkeypatch, tmp_path):
    from forex_agent.brain.factory import best_unvalidated
    monkeypatch.setattr(registry, "REGISTRY", tmp_path / "registry.json")
    monkeypatch.setattr(registry, "LOCAL", tmp_path / "registry.local.json")
    monkeypatch.setattr(registry, "MODELS", tmp_path)
    monkeypatch.setattr("forex_agent.brain.factory.ROOT", tmp_path)
    good = {"n_trades": 200, "expectancy_r": 0.13, "profit_factor": 1.3, "max_drawdown_pct": 7.0}
    registry.save({"active": None, "versions": [
        {"version": "vA", "status": "rejected", "oos_metrics": {"n_trades": 180, "expectancy_r": 0.02}, "artifacts": "."}]})
    registry.register({"version": "vH", "oos_metrics": good, "oos_consulted": True, "artifacts": "."})
    assert best_unvalidated(registry.load())["version"] == "vH"
    res = {"run_at": "now", "period": ["2026-03-01", "2026-11-28"], "symbols": ["EURUSD"], "passed": False,
           "metrics": {"n_trades": 50, "expectancy_r": -0.035, "profit_factor": 0.94}, "gate": ["PF < 1.1"], "skipped": {}}
    v = registry.record_forward("vH", res)
    assert v["status"] == "rejected" and "échec du test sur données inédites" in v["gate"][0]
    assert best_unvalidated(registry.load())["version"] == "vA"  # la preuve sur données inédites prime sur l'OOS
