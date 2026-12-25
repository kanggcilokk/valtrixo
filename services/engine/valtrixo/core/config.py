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

# Short-term defaults (trades held up to about two days): 1D context, 4H trend, 1H setup, 15m entry. 1m is the
# base stream every higher timeframe is built from, so it is always collected but kept only briefly.
DEFAULT_TIMEFRAMES: tuple[Timeframe, ...] = (
    Timeframe.M1,
    Timeframe.M15,
    Timeframe.H1,
    Timeframe.H4,
    Timeframe.D1,
)

DEFAULT_RETENTION_DAYS: dict[str, int] = {
    "1m": 2,
    "5m": 30,
    "15m": 60,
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
    # Public historical archive (monthly/daily zip files) used by the backtester, and where files are cached.
    binance_futures_base_url: str = Field(
        default="https://fapi.binance.com", alias="BINANCE_FUTURES_BASE_URL"
    )
    binance_archive_base_url: str = Field(
        default="https://data.binance.vision", alias="BINANCE_ARCHIVE_BASE_URL"
    )
    # The archive's bucket, which lists its contents (names of delisted pairs come from here).
    binance_archive_listing_url: str = Field(
        default="https://s3-ap-northeast-1.amazonaws.com/data.binance.vision",
        alias="BINANCE_ARCHIVE_LISTING_URL",
    )
    data_dir: str = Field(default="data", alias="VALTRIXO_DATA_DIR")
    # Called by the guard after every check (valtrixo/ops/guard.py): a service outside this server, such as
    # healthchecks.io, warns when the calls stop because the server itself is down. Empty: off
    heartbeat_url: str = Field(default="", alias="HEARTBEAT_URL")

    # --- AI analyst (the user's own OpenAI / Anthropic keys) -----------------------------------
    # Secret used to encrypt stored API keys. Without it, AI keys cannot be saved.
    ai_key_encryption_secret: str = Field(default="", alias="AI_KEY_ENCRYPTION_SECRET")
    openai_base_url: str = Field(default="https://api.openai.com/v1", alias="OPENAI_BASE_URL")
    anthropic_base_url: str = Field(default="https://api.anthropic.com/v1", alias="ANTHROPIC_BASE_URL")
    anthropic_api_version: str = Field(default="2023-06-01", alias="ANTHROPIC_API_VERSION")
    ai_request_timeout_seconds: float = Field(default=120.0, gt=0, le=600, alias="AI_REQUEST_TIMEOUT_SECONDS")
    # Fallback per-minute request-weight limit, used until /api/v3/exchangeInfo reports the real one.
    binance_weight_limit_per_minute: int = Field(default=6000, gt=0, alias="BINANCE_WEIGHT_LIMIT_PER_MINUTE")
    # Fraction of the limit this process may use; leaves headroom for other clients on the same IP.
    binance_weight_budget_fraction: float = Field(
        default=0.5, gt=0, le=0.9, alias="BINANCE_WEIGHT_BUDGET_FRACTION"
    )
    binance_max_retries: int = Field(default=5, ge=0, le=10, alias="BINANCE_MAX_RETRIES")

    # --- universe ----------------------------------------------------------------------------
    universe_quote_asset: str = Field(default="USDT", alias="UNIVERSE_QUOTE_ASSET")
    universe_size: int = Field(default=50, ge=1, le=400, alias="UNIVERSE_SIZE")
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

    # --- USDT-M futures market data: its own universe, candles and metrics (public endpoints only) --
    futures_enabled: bool = Field(default=True, alias="FUTURES_ENABLED")
    futures_universe_size: int = Field(default=50, ge=1, le=200, alias="FUTURES_UNIVERSE_SIZE")
    futures_min_quote_volume: float = Field(default=20_000_000.0, ge=0, alias="FUTURES_MIN_QUOTE_VOLUME")
    futures_max_spread_bps: float = Field(default=10.0, gt=0, alias="FUTURES_MAX_SPREAD_BPS")
    futures_min_history_days: int = Field(default=30, ge=0, alias="FUTURES_MIN_HISTORY_DAYS")
    futures_universe_refresh_minutes: int = Field(default=60, ge=5, alias="FUTURES_UNIVERSE_REFRESH_MINUTES")
    futures_metrics_interval_seconds: int = Field(
        default=300, ge=60, le=3600, alias="FUTURES_METRICS_INTERVAL_SECONDS"
    )
    futures_backfill_candles: int = Field(default=1000, ge=300, le=1000, alias="FUTURES_BACKFILL_CANDLES")
    # Binance allows 2400 request weight per minute per IP on futures endpoints; this process uses at most
    # this much of it.
    futures_weight_budget_per_minute: int = Field(
        default=1200, ge=100, le=2000, alias="FUTURES_WEIGHT_BUDGET_PER_MINUTE"
    )

    # --- forecasts: 1H to 7D return ranges, issued and scored by the worker. Off until switched on --------
    forecast_enabled: bool = Field(default=False, alias="FORECAST_ENABLED")
    # Trained models on top of the baselines: weekly training (deploy/vps/valtrixo-train.timer) and use by
    # the worker. Off until switched on.
    forecast_model_enabled: bool = Field(default=False, alias="FORECAST_MODEL_ENABLED")
    forecast_train_days: int = Field(default=1095, ge=800, le=2200, alias="FORECAST_TRAIN_DAYS")

    # --- decision engine: scored signals (paper), HOLD/SELL for held coins, HOLD/CLOSE for futures positions
    # in the journal, and their Telegram messages. Off until switched on ------------------------------------
    decision_engine_enabled: bool = Field(default=False, alias="DECISION_ENGINE_ENABLED")
    # PAPER trades of the trading modes that passed their history test; needs the decision engine -----------
    modes_paper_enabled: bool = Field(default=True, alias="MODES_PAPER_ENABLED")
    # The buys that the modes' market filter holds back, followed apart from them to judge the filter --------
    trial_modes_enabled: bool = Field(default=True, alias="TRIAL_MODES_ENABLED")
    # Fundamentals from the Coin Metrics community API (free, no key), for coins held for the long term ------
    onchain_enabled: bool = Field(default=True, alias="ONCHAIN_ENABLED")
    coinmetrics_base_url: str = Field(
        default="https://community-api.coinmetrics.io/v4", alias="COINMETRICS_BASE_URL"
    )
    # Telegram messages about the signals of engine v1.0, whose history test lost money. They are still made,
    # followed and logged ------------------------------------------------------------------------------------
    old_engine_messages_enabled: bool = Field(default=False, alias="OLD_ENGINE_MESSAGES_ENABLED")
    decision_min_score: float = Field(default=65.0, ge=0, le=100, alias="DECISION_MIN_SCORE")
    # Opportunity tracking (valtrixo/opportunity): every setup the strategies find and the market regime,
    # written by a process of its own to its own tables. No signals, no messages. Off until switched on
    opportunities_enabled: bool = Field(default=False, alias="OPPORTUNITIES_ENABLED")
    # Signal categories (valtrixo/categories): judge what the opportunity tracker recorded by the regime tests
    # and the Risk Engine's rules, and tell OPPORTUNITY and HIGH CONVICTION on Telegram. A step in the
    # tracker's process; needs OPPORTUNITIES_ENABLED. Off until switched on
    categories_enabled: bool = Field(default=False, alias="CATEGORIES_ENABLED")
    # Regime tests (valtrixo/decision/regimes): which strategy earned in which kind of market, measured once a
    # week by a run of its own. Only the signal categories read it. Off until switched on
    regime_tests_enabled: bool = Field(default=False, alias="REGIME_TESTS_ENABLED")
    # Risk Engine (valtrixo/risk): live signals that no longer fit the owner's limits are held back, written
    # down and followed. Never PAPER. Off until switched on -------------------------------------------------
    risk_engine_enabled: bool = Field(default=False, alias="RISK_ENGINE_ENABLED")
    # what all positions in one direction together may lose, in percent of the trading capital
    risk_direction_limit_pct: float = Field(default=3.0, gt=0, le=100, alias="RISK_DIRECTION_LIMIT_PCT")

    # --- market data -------------------------------------------------------------------------
    timeframes: Annotated[list[Timeframe], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_TIMEFRAMES), alias="TIMEFRAMES"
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
    # Market snapshot cadence for the dashboard (prices, spreads, data health). Must divide 60.
    scanner_interval_minutes: int = Field(default=5, ge=1, le=60, alias="SCANNER_INTERVAL_MINUTES")
    scanner_control_poll_seconds: float = Field(default=5.0, ge=1, alias="SCANNER_CONTROL_POLL_SECONDS")
    scanner_heartbeat_seconds: float = Field(default=10.0, ge=1, alias="SCANNER_HEARTBEAT_SECONDS")

    # --- API ---------------------------------------------------------------------------------
    api_host: str = Field(default="0.0.0.0", alias="API_HOST")  # noqa: S104 - bound inside a container
    api_port: int = Field(default=8000, alias="PORT")
    api_cors_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"], alias="API_CORS_ORIGINS"
    )
    api_read_token: str = Field(default="", alias="API_READ_TOKEN")
    api_write_token: str = Field(default="", alias="API_WRITE_TOKEN")  # journal + risk settings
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

    @field_validator("scanner_interval_minutes")
    @classmethod
    def _interval_divides_hour(cls, value: int) -> int:
        if 60 % value:
            raise ValueError(
                "SCANNER_INTERVAL_MINUTES must divide 60 (1, 2, 3, 4, 5, 6, 10, 12, 15, 20, 30, 60)"
            )
        return value

    @property
    def scan_stale_after_seconds(self) -> float:
        """A scan older than two intervals plus a minute means the scanner has stopped producing."""
        return 2 * self.scanner_interval_minutes * 60 + 60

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
            if self.api_write_token and len(self.api_write_token) < 32:
                missing.append("API_WRITE_TOKEN")
            if self.ai_key_encryption_secret and len(self.ai_key_encryption_secret) < 32:
                missing.append("AI_KEY_ENCRYPTION_SECRET")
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
