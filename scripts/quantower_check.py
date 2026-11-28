"""Vérifie la réception du flux Quantower par l'agent (à lancer sur le VPS, agent démarré).

    python scripts/quantower_check.py            # flux reçus : âge, delta, DOM, POC, absorption
    python scripts/quantower_check.py --selftest # + envoie un paquet de test (symbole QTTEST, sans effet sur le trading)
"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

import httpx  # noqa: E402

from forex_agent.config import Settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--url", default=None)
    a = ap.parse_args()
    st = Settings()
    url = a.url or f"http://127.0.0.1:{st.api_port}"
    tok = st.quantower_token.get_secret_value() if st.quantower_token else ""
    if not tok or tok.startswith("change-me"):
        print("✖ FXA_QUANTOWER_TOKEN absent : lancez  .venv\\Scripts\\python.exe scripts\\setup.py secrets")
        return 1
    h = {"X-Bridge-Token": tok}
    try:
        if a.selftest:
            r = httpx.post(f"{url}/api/quantower/ingest", headers=h, timeout=10, json={"items": [
                {"symbol": "QTTEST", "last": 1.0, "delta": 42, "cum_delta": 420, "buy_volume": 100, "sell_volume": 58,
                 "poc": 1.0, "vah": 1.01, "val": 0.99, "dom_bid": 300, "dom_ask": 200, "absorption": None, "imbalances": []}]})
            print(("✔" if r.status_code == 200 else "✖") + f" auto-test d'envoi : HTTP {r.status_code} {r.text[:80]}")
            time.sleep(0.5)
        s = httpx.get(f"{url}/api/quantower/status", headers=h, timeout=10)
    except httpx.HTTPError as e:
        print(f"✖ Agent injoignable sur {url} : {e} (agent démarré ?)")
        return 1
    if s.status_code != 200:
        print(f"✖ HTTP {s.status_code} : {s.text[:120]}")
        return 1
    d = s.json()
    real = {k: v for k, v in d["feeds"].items() if k != "QTTEST"}
    print(f"{'✔' if real else '⚪'} Flux Quantower réels : {len(real)}")
    for k, v in sorted(d["feeds"].items()):
        fresh = v["age_s"] <= 30
        print(f"  {'✔' if fresh else '⚠'} {k:8} il y a {v['age_s']:>6} s · dernier {v['last']} · delta {v['delta']:+} · cumul "
              f"{v['cum_delta']:+} · DOM {v['dom_bid']}/{v['dom_ask']} ({v['dom_imbalance']:+}) · POC {v['poc']} · "
              f"absorption {v['absorption']} · déséquilibres {v['imbalances']}")
    if not real:
        print("  Aucun flux réel : dans Quantower, lancez la stratégie « Agent IA Forex — Bridge order flow » (voir le guide).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
