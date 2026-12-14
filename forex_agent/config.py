"""Configuration (variables d'environnement préfixées FXA_ ou fichier .env). Aucun secret dans le code."""
from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]

# Les instruments de l'agent, tous au même niveau d'importance. Plus d'instruments = plus de positions dans la journée,
# chacune sur un marché différent (choix de l'utilisateur, 8/12/2026) : or et argent, NASDAQ (NAS100, ou QQQM quand le
# broker ferme NAS100 au trading — jamais les deux à la fois) et 8 paires de devises.
INSTRUMENTS = ["XAUUSD", "XAGUSD", "NAS100", "QQQM", "EURUSD", "EURJPY", "USDCHF", "GBPUSD", "USDJPY", "AUDUSD",
               "USDCAD"]


class Settings(BaseSettings):
    # .env du projet, quel que soit le dossier d'où un script est lancé (ex. PowerShell ouvert dans system32)
    model_config = SettingsConfigDict(env_prefix="FXA_", env_file=str(ROOT / ".env"), env_file_encoding="utf-8",
                                      extra="ignore")

    # Exécution
    broker: str = "paper"  # paper | mt5
    mt5_login: int | None = None
    mt5_password: SecretStr | None = None
    mt5_server: str | None = None
    mt5_path: str | None = None
    mt5_symbol_suffix: str = "auto"  # "auto" = détection (EURUSDm, EURUSD.a...), "" = aucun suffixe
    mt5_symbol_map: dict[str, str] = Field(default_factory=dict)  # exceptions, ex. {"XAUUSD": "GOLD"}
    mt5_server_utc_offset: float | None = None  # heures ; None = détection automatique sur les ticks
    allow_live_account: bool = False  # garde-fou : refuse un compte réel par défaut
    magic: int = 770077

    # Marchés
    symbols: list[str] = Field(default_factory=lambda: list(INSTRUMENTS))
    priority_symbols: list[str] = Field(default_factory=lambda: ["XAUUSD", "NAS100"])
    scan_timeframes: list[str] = Field(default_factory=lambda: ["M15", "H1", "H4"])
    loop_seconds: float = 20.0

    # Exécution automatique (modifiable à chaud : /auto on|off)
    auto_trading: bool = True
    # Mode actif (essai sur le démo, brain/active.py) : jamais deux fois le même instrument, ~0,3 % par trade,
    # arrêt de la journée à +3 R / -2 R ; retour automatique aux réglages normaux si l'essai est négatif
    active_mode: bool = True

    # Compte d'une société de financement (prop firm, risk/prop.py). Vide / 0 = désactivé : le démo ne change pas.
    firm_day_start: str = ""             # ex. "17:00 America/New_York" : journée de trading comptée à leur heure
    firm_initial_balance: float = 0.0    # capital de départ du compte de la firme
    firm_cut_day_pct: float = 0.0        # coupe-circuit : tout fermer à cette perte sur leur journée (% du départ)
    firm_cut_total_pct: float = 0.0      # coupe-circuit : tout fermer à cet écart sous le plus haut solde (% du départ)
    firm_risk: dict[str, float] = Field(default_factory=dict)  # réglages du Risk Engine imposés à chaque démarrage,
    # ex. {"max_drawdown_pct": 2, "max_total_risk_pct": 2.3}

    # Telegram
    telegram_token: SecretStr | None = None
    telegram_chat_ids: list[int] = Field(default_factory=list)
    telegram_pin: SecretStr | None = None

    # API / Web
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    api_user: str = "admin"
    api_password: SecretStr | None = None
    jwt_secret: SecretStr | None = None
    db_url: str = "sqlite:///data/agent.db"

    # Quantower (order flow CME, optionnel)
    quantower_token: SecretStr | None = None
    quantower_symbol_map: dict[str, str] = Field(default_factory=lambda: {
        "EURUSD": "6E", "USDCHF": "6S", "XAUUSD": "GC", "NAS100": "NQ"})

    # Calendrier économique
    calendar_enabled: bool = True
    calendar_url: str = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    news_block_minutes: int = 30

    # Paper / replay
    paper_start: str = "2025-03-03T07:00:00Z"
    paper_sim_minutes_per_cycle: int = 60
    paper_balance: float = 10_000.0

    # Sauvegarde
    backup_dir: str = "backups"
    backup_every_hours: float = 24.0

    @field_validator("backup_dir")
    @classmethod
    def _backup_relative_to_project(cls, v: str) -> str:
        """Dossier des sauvegardes relatif au projet, pas au dossier courant."""
        return v if Path(v).is_absolute() else str(ROOT / v)

    @field_validator("db_url")
    @classmethod
    def _sqlite_relative_to_project(cls, v: str) -> str:
        """sqlite:///data/agent.db est relatif au projet, pas au dossier courant (sinon une base vide est créée ailleurs)."""
        prefix = "sqlite:///"
        if v.startswith(prefix) and not v.startswith(prefix + "/") and ":" not in v[len(prefix):len(prefix) + 3]:
            return prefix + (ROOT / v[len(prefix):]).as_posix()
        return v
