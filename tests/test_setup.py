"""Assistant de configuration : écriture du .env et configuration Telegram (API Telegram simulée)."""
import importlib.util
import json
from pathlib import Path

import httpx

SPEC = importlib.util.spec_from_file_location("fxa_setup", Path(__file__).resolve().parents[1] / "scripts" / "setup.py")
setup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(setup)


def test_env_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "ENV", tmp_path / ".env")
    (tmp_path / ".env").write_text("# commentaire\nFXA_BROKER=paper   # mode\nFXA_MT5_PASSWORD=change-me\n")
    setup.write_env({"FXA_BROKER": "mt5", "FXA_MT5_PASSWORD": "p@ss#'x\"y", "FXA_SYMBOLS": json.dumps(["EURUSD"])})
    env = setup.read_env()
    assert env["FXA_BROKER"] == "mt5" and env["FXA_MT5_PASSWORD"] == "p@ss#'x\"y"
    assert json.loads(env["FXA_SYMBOLS"]) == ["EURUSD"]
    assert (tmp_path / ".env").read_text().startswith("# commentaire")


def test_secrets_generated(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(setup, "ENV", tmp_path / ".env")
    (tmp_path / ".env").write_text("FXA_API_PASSWORD=change-me-long-password\nFXA_QUANTOWER_TOKEN=change-me\n")
    setup.setup_secrets()
    env = setup.read_env()
    assert len(env["FXA_API_PASSWORD"]) >= 12 and not env["FXA_API_PASSWORD"].startswith("change-me")
    assert len(env["FXA_JWT_SECRET"]) == 48 and len(env["FXA_QUANTOWER_TOKEN"]) == 48


def test_telegram_setup_detects_chat(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "ENV", tmp_path / ".env")
    (tmp_path / ".env").write_text("")
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        m = req.url.path.rsplit("/", 1)[-1]
        if m == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "mon_agent_bot"}})
        if m == "getUpdates":
            return httpx.Response(200, json={"ok": True, "result": [
                {"update_id": 7, "message": {"chat": {"id": 555, "type": "private", "first_name": "Youcef"}, "text": "/start"}}]})
        if m == "sendMessage":
            sent.append(json.loads(req.content))
        return httpx.Response(200, json={"ok": True, "result": True})

    real = httpx.Client
    monkeypatch.setattr(setup.httpx if hasattr(setup, "httpx") else httpx, "Client",
                        lambda **kw: real(transport=httpx.MockTransport(handler)))
    tok = "1234567890:AAFakeTokenForTestsOnly_abcdefghijklmno"
    # 1er essai : Ctrl+V reçu comme caractère de contrôle ; 2e : token collé avec espaces et préfixe "bot"
    answers = iter(["\x16", f"  bot{tok}\u200b ", "", "o", "1234"])
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    assert setup.setup_telegram()
    env = setup.read_env()
    assert env["FXA_TELEGRAM_TOKEN"] == tok and json.loads(env["FXA_TELEGRAM_CHAT_IDS"]) == [555]
    assert env["FXA_TELEGRAM_PIN"] == "1234" and sent and sent[0]["chat_id"] == 555


def test_secret_prompt_rejects_ctrl_v(monkeypatch, capsys):
    vals = iter(["\x16", "MonMotDePasse"])
    monkeypatch.setattr(setup.getpass, "getpass", lambda *a: next(vals))
    assert setup.ask("Mot de passe", secret=True) == "MonMotDePasse"
    assert "clic droit" in capsys.readouterr().out.lower()


def test_settings_do_not_depend_on_current_folder(tmp_path, monkeypatch):
    """Cas réel : script lancé depuis une fenêtre PowerShell ouverte dans C:\\Windows\\system32."""
    from forex_agent.config import ROOT, Settings
    monkeypatch.chdir(tmp_path)
    st = Settings()
    assert st.model_config["env_file"] == str(ROOT / ".env")
    assert st.db_url == "sqlite:///" + (ROOT / "data" / "agent.db").as_posix() or not st.db_url.startswith("sqlite:///data")
    assert Settings(db_url="sqlite:///C:/AgentIAForex/data/agent.db").db_url == "sqlite:///C:/AgentIAForex/data/agent.db"


def test_fx_market_hours():
    from datetime import datetime, timezone
    from forex_agent.symbols import fx_market_open, fx_next_open
    u = lambda *a: datetime(*a, tzinfo=timezone.utc)  # noqa: E731
    assert not fx_market_open(u(2026, 11, 29, 14, 46))       # dimanche après-midi : fermé
    assert fx_market_open(u(2026, 11, 29, 22, 30))           # dimanche 22:30 : ouvert
    assert fx_market_open(u(2026, 11, 27, 12, 0))            # vendredi midi : ouvert
    assert not fx_market_open(u(2026, 11, 27, 22, 30))       # vendredi soir : fermé
    assert not fx_market_open(u(2026, 11, 28, 12, 0))        # samedi : fermé
    assert fx_next_open(u(2026, 11, 28, 12, 0)) == u(2026, 11, 29, 22, 0)


class _FakeBroker:
    """Terminal MT5 factice : le compte de la firme est classé « RÉEL » par MT5."""
    def __init__(self, login, password, server, path, allow_live=False, symbols=None):
        from datetime import timedelta
        self.allow_live, self.last_error = allow_live, ""
        self.symbol_map, self.missing_symbols = {"XAUUSD": "XAUUSD"}, []
        self.server_offset, self.offset_source = timedelta(hours=2), "non détecté (marché fermé ?)"

    def connect(self):
        if not self.allow_live:
            self.last_error = "Compte RÉEL détecté : exécution refusée (FXA_ALLOW_LIVE_ACCOUNT=false)"
        return self.allow_live

    def verify_credentials(self):
        return True, "ok"

    def diagnostics(self):
        return {"terminal": {"algo_trading_enabled": True}}

    def account(self):
        from types import SimpleNamespace
        return SimpleNamespace(login=357340, server="FirmServer", is_demo=False, balance=25_000.0, currency="USD",
                               leverage=100)

    def disconnect(self):
        pass


def test_prop_firm_account_needs_consent_then_gets_its_protections(tmp_path, monkeypatch):
    import forex_agent.execution.mt5_broker as mb
    from dotenv import dotenv_values
    env = tmp_path / ".env"
    env.write_text("FXA_MT5_LOGIN=116984955\nFXA_MT5_SERVER=MetaQuotes-Demo\nFXA_MT5_SERVER_UTC_OFFSET=2.0\n"
                   "FXA_ALLOW_LIVE_ACCOUNT=false\n", encoding="utf-8")
    db = tmp_path / "agent.db"
    db.write_text("ancienne base", encoding="utf-8")
    monkeypatch.setattr(setup, "ENV", env)
    monkeypatch.setenv("FXA_DB_URL", f"sqlite:///{db.as_posix()}")
    monkeypatch.setattr(mb, "MT5Broker", _FakeBroker)
    answers = iter(["", "357340", "FirmServer", "o", "", "", ""])   # chemin, login, serveur, oui x3, capital proposé
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    monkeypatch.setattr(setup.getpass, "getpass", lambda *a: "secret")
    setup.setup_mt5()
    v = dotenv_values(env)
    assert v["FXA_ALLOW_LIVE_ACCOUNT"] == "true" and v["FXA_MT5_LOGIN"] == "357340"
    assert v["FXA_FIRM_DAY_START"] == "17:00 America/New_York" and v["FXA_FIRM_INITIAL_BALANCE"] == "25000"
    assert v["FXA_FIRM_CUT_DAY_PCT"] == "2.5" and v["FXA_FIRM_CUT_TOTAL_PCT"] == "4.5"
    assert json.loads(v["FXA_FIRM_RISK"]) == {"max_drawdown_pct": 2, "max_total_risk_pct": 2.3}
    assert "FXA_MT5_SERVER_UTC_OFFSET" not in v, "le décalage de l'ancien serveur ne doit pas rester"
    assert not db.exists() and len(list(tmp_path.glob("agent-avant-*.db"))) == 1
    from forex_agent.config import Settings
    from forex_agent.main import build_firm
    from forex_agent.storage.db import Store
    st = Settings(_env_file=env)   # le .env écrit est bien lu par l'agent
    firm, clock = build_firm(st, Store(f"sqlite:///{(tmp_path / 'neuve.db').as_posix()}"))
    assert firm is not None and clock.custom and st.allow_live_account


def test_real_account_refused_without_consent(tmp_path, monkeypatch):
    import forex_agent.execution.mt5_broker as mb
    from dotenv import dotenv_values
    env = tmp_path / ".env"
    monkeypatch.setattr(setup, "ENV", env)
    monkeypatch.setattr(mb, "MT5Broker", _FakeBroker)
    answers = iter(["", "357340", "FirmServer", ""])   # pas de réponse = non
    monkeypatch.setattr("builtins.input", lambda *a: next(answers))
    monkeypatch.setattr(setup.getpass, "getpass", lambda *a: "secret")
    assert setup.setup_mt5() is False
    assert dotenv_values(env).get("FXA_ALLOW_LIVE_ACCOUNT") != "true"
