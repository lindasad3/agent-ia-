"""Version du code qui tourne : le commit git (7 caractères), pour vérifier qu'une mise à jour est bien installée."""
from __future__ import annotations

import subprocess
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@lru_cache(maxsize=1)
def code_version() -> str:
    try:
        out = subprocess.run(["git", "log", "-1", "--format=%h %cs"], cwd=ROOT, capture_output=True, text=True,
                             timeout=5, check=True)
        return out.stdout.strip() or "inconnue"
    except Exception:  # noqa: BLE001 - pas de git : version inconnue, l'agent tourne quand même
        return "inconnue"
