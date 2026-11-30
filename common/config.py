"""Configuration model.

Two layers:

* ``Settings``  - deployment/secrets, read from environment variables (``SIP_*``) or ``.env``.
* ``AppConfig`` - analytics/alert/schedule tuning, read from ``config/default.yaml`` and
  optionally overridden at runtime by the ``system_settings`` table (dashboard "Settings" page).

Design note: secrets live ONLY in the environment; tunables live in YAML/DB so they can be
changed from the dashboard without touching secrets.
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_SECRETS = {"", "change-me", "changeme", "CHANGE_ME", "replace-me"}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="SIP_", env_file=".env", extra="ignore")

    env: str = "production"  # production | development | test
    log_level: str = "INFO"

    # --- database -------------------------------------------------------------------------
    database_url: str = "postgresql+psycopg://sip_app:change-me@postgres:5432/stockintel"
    migration_database_url: str | None = None  # owner role; used by alembic only

    # --- storage --------------------------------------------------------------------------
    data_root: Path = Path("/data")  # container view of /mnt/stockdata
    require_storage_marker: bool = True  # refuse to run if the HDD marker file is missing
    storage_marker_name: str = ".stockdata_marker"
    min_free_gb: float = 5.0
    min_free_inode_pct: float = 5.0

    # --- application ----------------------------------------------------------------------
    config_dir: Path = Path("config")
    api_secret: SecretStr = SecretStr("")  # HMAC key for API-token hashing
    api_base_url: str = "http://backend:8000"  # used by the dashboard / tower worker
    api_bind_host: str = "0.0.0.0"  # noqa: S104 - container bind; host publishes on LAN IP only
    dashboard_url: str = "http://raspberrypi.local:8501"
    session_timeout_minutes: int = 480
    login_max_failures: int = 5
    login_lockout_minutes: int = 10
    admin_user: str = "admin"
    admin_password: SecretStr = SecretStr("")  # bootstraps the first admin if no user exists
    cors_origins: str = ""  # comma separated; empty = same-origin only

    # --- providers ------------------------------------------------------------------------
    provider: str = "demo"  # demo | kite | csv_eod | upstox | angel_one | nse_bhavcopy
    kite_api_key: SecretStr = SecretStr("")
    kite_access_token: SecretStr = SecretStr("")
    csv_eod_dir: Path | None = None
    provider_requests_per_second: float = 3.0
    provider_timeout_seconds: float = 20.0
    provider_max_retries: int = 4

    # Upstox
    upstox_api_key: SecretStr = SecretStr("")
    upstox_access_token: SecretStr = SecretStr("")

    # Angel One SmartAPI
    angel_api_key: SecretStr = SecretStr("")
    angel_client_id: str = ""
    angel_password: SecretStr = SecretStr("")
    angel_totp_secret: SecretStr = SecretStr("")

    # Screener.in CSV exports
    screener_dir: Path | None = None

    # Screener.in Excel exports (one .xlsx per company)
    screener_excel_dir: Path | None = None

    # --- multi-source settings ------------------------------------------------------------
    # When True, ALL available free providers are combined into a MultiSourceProvider.
    # Set False to use only the single provider named in SIP_PROVIDER (legacy mode).
    use_multi_source: bool = True
    # Use yfinance as an additional EOD fallback (requires: pip install yfinance)
    yfinance_enabled: bool = True
    # Use NSE official public endpoints (bhavcopy, delivery, index constituents)
    nse_official_enabled: bool = True
    # Use BSE official public endpoints (bhavcopy, corporate actions)
    bse_official_enabled: bool = True

    # --- news feeds -----------------------------------------------------------------------
    news_enabled: bool = True
    news_sources: str = "nse_announcements,bse_announcements,et_markets,moneycontrol"
    news_lookback_days: int = 7

    # --- notifications --------------------------------------------------------------------
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""
    ntfy_url: str = ""  # e.g. https://ntfy.sh/my-private-topic

    # --- workers --------------------------------------------------------------------------
    worker_concurrency: int = 2
    lease_seconds: int = 120
    poll_interval_seconds: float = 3.0
    worker_api_token: SecretStr = SecretStr("")  # tower worker -> Pi API (Phase 3)

    # --- tests ----------------------------------------------------------------------------
    local_access: bool = False  # skip auth for personal/home use (set SIP_LOCAL_ACCESS=true)
    allow_live_tests: bool = False

    @field_validator("provider")
    @classmethod
    def _provider_known(cls, v: str) -> str:
        v = v.lower().strip()
        known = {
            "demo", "kite", "csv_eod", "upstox", "angel_one",
            "nse_bhavcopy", "nse_official", "bse_official", "yfinance",
        }
        if v not in known:
            raise ValueError(f"SIP_PROVIDER must be one of: {', '.join(sorted(known))}")
        return v

    @model_validator(mode="after")
    def _require_provider_credentials(self) -> Settings:
        # Missing credentials => DEMO mode (never silently pretend to be live).
        if self.provider == "kite" and not (
            self.kite_api_key.get_secret_value() and self.kite_access_token.get_secret_value()
        ):
            object.__setattr__(self, "provider", "demo")
        if self.provider == "csv_eod" and not self.csv_eod_dir:
            object.__setattr__(self, "provider", "demo")
        if self.provider == "upstox" and not (
            self.upstox_api_key.get_secret_value() and self.upstox_access_token.get_secret_value()
        ):
            object.__setattr__(self, "provider", "demo")
        if self.provider == "angel_one" and not (
            self.angel_api_key.get_secret_value() and self.angel_client_id
        ):
            object.__setattr__(self, "provider", "demo")
        return self

    @property
    def demo_mode(self) -> bool:
        return self.provider == "demo"

    @property
    def marker_path(self) -> Path:
        return self.data_root / self.storage_marker_name

    def assert_production_safe(self) -> None:
        """Called at backend start-up. Fails loudly instead of running with default secrets."""
        if self.env != "production":
            return
        if self.api_secret.get_secret_value() in INSECURE_SECRETS or len(self.api_secret.get_secret_value()) < 32:
            raise RuntimeError("SIP_API_SECRET must be set to a random value of at least 32 characters")
        if "change-me" in self.database_url:
            raise RuntimeError("SIP_DATABASE_URL still contains the placeholder password")


# --------------------------------------------------------------------------------------------
# Tunables (YAML + DB overrides)
# --------------------------------------------------------------------------------------------
class IndicatorConfig(BaseModel):
    sma_periods: list[int] = [20, 50, 100, 200]
    ema_periods: list[int] = [9, 20, 50]
    rsi_period: int = 14
    macd: tuple[int, int, int] = (12, 26, 9)
    atr_period: int = 14
    bollinger_period: int = 20
    bollinger_std: float = 2.0
    volume_avg_period: int = 20
    high_low_window: int = 252
    gap_threshold_pct: float = 1.0
    momentum_periods: list[int] = [5, 20, 60]
    relative_strength_period: int = 63
    benchmark_symbol: str = "NIFTY 50"


class SupportConfig(BaseModel):
    pivot_left: int = 5
    pivot_right: int = 5  # a pivot is only "known" pivot_right bars after it printed (no look-ahead)
    lookback_days: int = 500
    cluster_tolerance_pct: float = Field(1.0, ge=0.5, le=1.5)
    atr_adjusted_tolerance: bool = True
    min_touch_separation_bars: int = 5
    reaction_window_bars: int = 10
    break_buffer_pct: float = 0.5
    max_zones_per_side: int = 4
    fib_lookback_days: int = 252
    volume_profile_bins: int = 40
    volume_node_quantile: float = 0.85
    use_gap_boundaries: bool = True
    min_zone_width_pct: float = 0.3


class AlertConfig(BaseModel):
    min_strength: float = 65.0
    approach_pct: float = 1.0
    approach_atr_mult: float = 0.5
    reset_distance_mult: float = 2.5
    cooldown_hours: dict[str, float] = {
        "APPROACHING_SUPPORT": 24,
        "ENTERING_SUPPORT": 12,
        "REVERSAL_CONFIRMATION": 12,
        "SUPPORT_BROKEN": 24,
        "SUPPORT_RECLAIMED": 24,
        "APPROACHING_RESISTANCE": 24,
        "RESISTANCE_BREAKOUT": 24,
    }
    max_alerts_per_run: int = 25
    stale_minutes_market_hours: int = 30
    enabled_types: list[str] = [
        "APPROACHING_SUPPORT",
        "ENTERING_SUPPORT",
        "REVERSAL_CONFIRMATION",
        "SUPPORT_BROKEN",
        "SUPPORT_RECLAIMED",
        "APPROACHING_RESISTANCE",
        "RESISTANCE_BREAKOUT",
    ]


class ScheduleConfig(BaseModel):
    watchlist_refresh_minutes: int = Field(5, ge=1, le=60)
    liquid_refresh_minutes: int = Field(15, ge=5, le=120)
    eod_run_after_ist: str = "16:15"
    announcements_minutes: int = 30
    data_quality_scan_ist: str = "02:30"
    history_years: int = 10
    history_years_demo: int = 3
    ingest_batch_size: int = 500
    liquid_priority_max: int = 4  # priorities 1..4 (watchlist..Nifty 200) = "liquid universe"


class RetentionConfig(BaseModel):
    daily_backups: int = 7
    weekly_backups: int = 5
    job_history_days: int = 30
    audit_log_days: int = 365
    provider_audit_days: int = 30
    intraday_days: int = 90


class AppConfig(BaseModel):
    indicators: IndicatorConfig = IndicatorConfig()
    support: SupportConfig = SupportConfig()
    alerts: AlertConfig = AlertConfig()
    schedule: ScheduleConfig = ScheduleConfig()
    retention: RetentionConfig = RetentionConfig()
    algo_version: str = "sr-1.0.0"
    ind_version: str = "ind-1.0.0"

    def merged(self, overrides: dict[str, Any]) -> AppConfig:
        """Deep-merge ``overrides`` (e.g. from the DB) over this config and re-validate."""
        data = self.model_dump()
        _deep_update(data, overrides)
        return AppConfig.model_validate(data)


def _deep_update(base: dict[str, Any], extra: dict[str, Any]) -> None:
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            _deep_update(base[k], v)
        else:
            base[k] = v


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def load_app_config(config_dir: Path | None = None) -> AppConfig:
    cfg_dir = Path(config_dir or os.environ.get("SIP_CONFIG_DIR", "config"))
    path = cfg_dir / "default.yaml"
    if not path.exists():
        return AppConfig()
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return AppConfig.model_validate(data)
