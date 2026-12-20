"""Typed runtime configuration.

Every setting is read from environment variables (or a local ``.env`` file in development).
See ``.env.example`` at the repository root for documentation of each variable.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from valtrixo.core.timeframes import Timeframe

# Stablecoins and fiat-pegged tokens. A <STABLE>USDT pair is a stablecoin-to-stablecoin pair and is
# excluded from the scanning universe. Extend through UNIVERSE_EXCLUDED_BASE_ASSETS.
DEFAULT_EXCLUDED_BASE_ASSETS: tuple[str, ...] = (
    "USDC",
    "FDUSD",
    "TUSD",
    "BUSD",
    "DAI",
    "USDP",
    "PYUSD",
    "USD1",
    "RLUSD",
    "USDE",
    "USDS",
    "EURI",
    "AEUR",
    "EUR",
    "GBP",
    "XUSD",
    "BFUSD",
    "USTC",
    "UST",
    "SUSD",
    "GUSD",
    "LUSD",
    "FRAX",
    "PAX",
    "PAXG",
    "XAUT",
    "BKRW",
    "IDRT",
    "BIDR",
    "TRY",
    "BRL",
    "ARS",
    "ZAR",
    "UAH",
    "PLN",
    "RON",
    "JPY",
    "MXN",
    "COP",
    "CZK",
)

DEFAULT_RETENTION_DAYS: dict[str, int] = {
    "1m": 7,
    "5m": 30,
    "15m": 90,
    "30m": 180,
    "1h": 730,
    "4h": 0,  # 0 = keep forever
    "1d": 0,
    "1w": 0,
}


def _split_csv(value: object) -> object:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- runtime -----------------------------------------------------------------------------
    env: Literal["development", "test", "production"] = Field(default="development", alias="VALTRIXO_ENV")
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    log_format: Literal["json", "text"] = Field(default="json", alias="LOG_FORMAT")

    # --- database ----------------------------------------------------------------------------
    database_url: str = Field(
        default="postgresql+asyncpg://valtrixo:valtrixo@localhost:5432/valtrixo", alias="DATABASE_URL"
    )
    # "session" for a direct connection or Supabase session pooler (port 5432);
    # "transaction" for Supabase transaction pooler (port 6543), which disables prepared statements.
    database_pooler_mode: Literal["session", "transaction"] = Field(
        default="session", alias="DATABASE_POOLER_MODE"
    )
    database_pool_size: int = Field(default=5, ge=1, le=50, alias="DATABASE_POOL_SIZE")

    # --- Binance -----------------------------------------------------------------------------
    binance_rest_base_url: str = Field(
        default="https://data-api.binance.vision", alias="BINANCE_REST_BASE_URL"
    )
    binance_ws_base_url: str = Field(default="wss://data-stream.binance.vision", alias="BINANCE_WS_BASE_URL")
    binance_request_timeout_seconds: float = Field(
        default=10.0, gt=0, alias="BINANCE_REQUEST_TIMEOUT_SECONDS"
    )
    # Fallback per-minute request-weight limit, used until /api/v3/exchangeInfo reports the real one.
    binance_weight_limit_per_minute: int = Field(default=6000, gt=0, alias="BINANCE_WEIGHT_LIMIT_PER_MINUTE")
    # Fraction of the limit this process may use; leaves headroom for other clients on the same IP.
    binance_weight_budget_fraction: float = Field(
        default=0.5, gt=0, le=0.9, alias="BINANCE_WEIGHT_BUDGET_FRACTION"
    )
    binance_max_retries: int = Field(default=5, ge=0, le=10, alias="BINANCE_MAX_RETRIES")

    # --- universe ----------------------------------------------------------------------------
    universe_quote_asset: str = Field(default="USDT", alias="UNIVERSE_QUOTE_ASSET")
    universe_size: int = Field(default=100, ge=1, le=400, alias="UNIVERSE_SIZE")
    universe_min_quote_volume: float = Field(default=5_000_000.0, ge=0, alias="UNIVERSE_MIN_QUOTE_VOLUME")
    universe_max_spread_bps: float = Field(default=20.0, gt=0, alias="UNIVERSE_MAX_SPREAD_BPS")
    universe_min_history_days: int = Field(default=200, ge=1, alias="UNIVERSE_MIN_HISTORY_DAYS")
    universe_refresh_minutes: int = Field(default=60, ge=5, alias="UNIVERSE_REFRESH_MINUTES")
    universe_excluded_base_assets: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_EXCLUDED_BASE_ASSETS), alias="UNIVERSE_EXCLUDED_BASE_ASSETS"
    )
    universe_excluded_symbols: Annotated[list[str], NoDecode] = Field(
        default_factory=list, alias="UNIVERSE_EXCLUDED_SYMBOLS"
    )

    # --- market data -------------------------------------------------------------------------
    timeframes: Annotated[list[Timeframe], NoDecode] = Field(
        default_factory=lambda: list(Timeframe), alias="TIMEFRAMES"
    )
    backfill_candles: int = Field(default=1000, ge=50, le=5000, alias="BACKFILL_CANDLES")
    ws_max_streams_per_connection: int = Field(
        default=200, ge=1, le=1024, alias="WS_MAX_STREAMS_PER_CONNECTION"
    )
    ws_stale_seconds: float = Field(default=30.0, ge=5, alias="WS_STALE_SECONDS")
    ws_rotate_hours: float = Field(default=23.0, gt=0, lt=24, alias="WS_ROTATE_HOURS")
    forming_flush_seconds: float = Field(default=5.0, ge=1, alias="FORMING_FLUSH_SECONDS")
    # Replace every locally aggregated higher-timeframe candle with Binance's native closed kline.
    reconcile_aggregated: bool = Field(default=True, alias="RECONCILE_AGGREGATED")
    reconcile_delay_seconds: float = Field(default=3.0, ge=0, alias="RECONCILE_DELAY_SECONDS")
    rest_concurrency: int = Field(default=4, ge=1, le=16, alias="REST_CONCURRENCY")
    snapshot_retention_days: int = Field(default=1, ge=1, alias="SNAPSHOT_RETENTION_DAYS")
    scanner_run_retention_days: int = Field(default=90, ge=1, alias="SCANNER_RUN_RETENTION_DAYS")
    # A timeframe is "stale" when its newest closed candle is older than interval * factor + grace.
    stale_factor: float = Field(default=2.0, ge=1, alias="DATA_STALE_FACTOR")
    stale_grace_seconds: float = Field(default=90.0, ge=0, alias="DATA_STALE_GRACE_SECONDS")
    # "1m=7,5m=30,..." — days to keep closed candles per timeframe; 0 keeps forever.
    retention_days: Annotated[dict[str, int], NoDecode] = Field(
        default_factory=lambda: dict(DEFAULT_RETENTION_DAYS), alias="RETENTION_DAYS"
    )

    # --- scanner -----------------------------------------------------------------------------
    scanner_control_poll_seconds: float = Field(default=5.0, ge=1, alias="SCANNER_CONTROL_POLL_SECONDS")
    scanner_heartbeat_seconds: float = Field(default=10.0, ge=1, alias="SCANNER_HEARTBEAT_SECONDS")

    # --- API ---------------------------------------------------------------------------------
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")  # noqa: S104 - bound inside a container
    api_port: int = Field(default=8000, alias="PORT")
    api_cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"], alias="API_CORS_ORIGINS"
    )
    api_read_token: str = Field(default="", alias="API_READ_TOKEN")
    api_admin_token: str = Field(default="", alias="API_ADMIN_TOKEN")
    api_ws_ticket_secret: str = Field(default="", alias="API_WS_TICKET_SECRET")
    api_ws_ticket_ttl_seconds: int = Field(default=60, ge=10, le=600, alias="API_WS_TICKET_TTL_SECONDS")
    api_rate_limit_per_minute: int = Field(default=240, ge=1, alias="API_RATE_LIMIT_PER_MINUTE")
    api_ws_poll_seconds: float = Field(default=2.0, ge=0.5, alias="API_WS_POLL_SECONDS")
    api_trust_proxy_headers: bool = Field(default=False, alias="API_TRUST_PROXY_HEADERS")

    @field_validator(
        "universe_excluded_base_assets", "universe_excluded_symbols", "api_cors_origins", mode="before"
    )
    @classmethod
    def _csv(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("universe_excluded_base_assets", "universe_excluded_symbols")
    @classmethod
    def _upper(cls, value: list[str]) -> list[str]:
        return [v.upper() for v in value]

    @field_validator("retention_days", mode="before")
    @classmethod
    def _retention(cls, value: object) -> object:
        if isinstance(value, str):
            merged = dict(DEFAULT_RETENTION_DAYS)
            for part in value.split(","):
                if not part.strip():
                    continue
                key, _, days = part.partition("=")
                key = key.strip()
                if key not in DEFAULT_RETENTION_DAYS:
                    raise ValueError(f"RETENTION_DAYS: unknown timeframe {key!r}")
                merged[key] = int(days)
            return merged
        return value

    @field_validator("retention_days")
    @classmethod
    def _retention_non_negative(cls, value: dict[str, int]) -> dict[str, int]:
        if any(v < 0 for v in value.values()):
            raise ValueError("RETENTION_DAYS values must be >= 0")
        return value

    @field_validator("timeframes", mode="before")
    @classmethod
    def _timeframes(cls, value: object) -> object:
        value = _split_csv(value)
        if isinstance(value, list):
            return [Timeframe(v) if isinstance(v, str) else v for v in value]
        return value

    @field_validator("timeframes")
    @classmethod
    def _timeframes_need_base(cls, value: list[Timeframe]) -> list[Timeframe]:
        if Timeframe.M1 not in value:
            raise ValueError("TIMEFRAMES must include 1m: higher timeframes are built from closed 1m candles")
        return sorted(set(value), key=lambda tf: tf.milliseconds)

    @model_validator(mode="after")
    def _production_requirements(self) -> Settings:
        if self.env == "production":
            missing = [
                name
                for name, val in (
                    ("API_READ_TOKEN", self.api_read_token),
                    ("API_ADMIN_TOKEN", self.api_admin_token),
                    ("API_WS_TICKET_SECRET", self.api_ws_ticket_secret),
                )
                if len(val) < 32
            ]
            if missing:
                raise ValueError(
                    "In production these secrets must be set to at least 32 characters: " + ", ".join(missing)
                )
        return self

    @property
    def weight_budget_per_minute(self) -> int:
        return int(self.binance_weight_limit_per_minute * self.binance_weight_budget_fraction)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
