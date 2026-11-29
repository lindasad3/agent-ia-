"""Configuration (variables d'environnement préfixées FXA_ ou fichier .env). Aucun secret dans le code."""
from __future__ import annotations

from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .data.hf_dataset import DEFAULT_PAIRS

ROOT = Path(__file__).resolve().parents[1]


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
    symbols: list[str] = Field(default_factory=lambda: list(DEFAULT_PAIRS))
    # Instruments prioritaires : toujours scannés (ajoutés à FXA_SYMBOLS s'ils n'y sont pas), classés en premier,
    # exploités ET testés par le cerveau adaptatif. Les autres (devises) : seulement les opportunités claires.
    priority_symbols: list[str] = Field(default_factory=lambda: ["XAUUSD", "NAS100"])
    entry_tf: str = "H1"
    hunter_enabled: bool = True                      # Opportunity Hunter : classement global + timing
    scan_timeframes: list[str] = Field(default_factory=lambda: ["M5", "M15", "H1", "H4"])
    loop_seconds: float = 20.0

    # Modes (valeurs initiales ; modifiables à chaud depuis l'app / Telegram)
    mode: str = "manual"  # manual | auto
    auto_trading: bool = False

    # Modèle
    model_version: str | None = None
    allow_unvalidated_model: bool = False  # démo/paper uniquement : utilise la dernière version même rejetée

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

    # Quantower
    quantower_token: SecretStr | None = None
    quantower_symbol_map: dict[str, str] = Field(default_factory=lambda: {
        "EURUSD": "6E", "GBPUSD": "6B", "USDJPY": "6J", "AUDUSD": "6A", "USDCAD": "6C", "USDCHF": "6S", "XAUUSD": "GC"})

    # Calendrier économique
    calendar_enabled: bool = True
    calendar_url: str = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
    news_block_minutes: int = 30

    # Gestion de position
    be_trigger_r: float = 1.0
    be_lock_r: float = 0.1

    # Paper / replay
    paper_start: str = "2025-03-03T07:00:00Z"
    paper_sim_minutes_per_cycle: int = 60
    paper_balance: float = 10_000.0

    # Sauvegarde
    backup_dir: str = "backups"
    backup_every_hours: float = 24.0

    @field_validator("db_url")
    @classmethod
    def _sqlite_relative_to_project(cls, v: str) -> str:
        """sqlite:///data/agent.db est relatif au projet, pas au dossier courant (sinon une base vide est créée ailleurs)."""
        prefix = "sqlite:///"
        if v.startswith(prefix) and not v.startswith(prefix + "/") and ":" not in v[len(prefix):len(prefix) + 3]:
            return prefix + (ROOT / v[len(prefix):]).as_posix()
        return v
