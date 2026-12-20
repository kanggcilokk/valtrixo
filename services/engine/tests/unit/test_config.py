import pytest
from pydantic import ValidationError

from valtrixo.core.config import Settings
from valtrixo.core.timeframes import Timeframe


def test_short_term_defaults() -> None:
    s = Settings()
    assert s.timeframes == [Timeframe.M1, Timeframe.M15, Timeframe.H1, Timeframe.H4, Timeframe.D1]
    assert s.retention_days["15m"] == 60
    assert s.universe_size == 30 and s.universe_quote_asset == "USDT"
    assert s.retention_days["1m"] == 2 and s.retention_days["1h"] == 730
    assert s.scanner_interval_minutes == 5 and s.scan_stale_after_seconds == 660
    assert s.binance_rest_base_url == "https://data-api.binance.vision"
    assert s.weight_budget_per_minute == 3000  # 50% of 6000


def test_csv_and_retention_parsing() -> None:
    s = Settings(
        TIMEFRAMES="15m,1m,5m", RETENTION_DAYS="1m=3,1h=0", UNIVERSE_EXCLUDED_SYMBOLS="abcusdt, xyzusdt"
    )
    assert s.timeframes == [Timeframe.M1, Timeframe.M5, Timeframe.M15]
    assert s.retention_days["1m"] == 3 and s.retention_days["1h"] == 0 and s.retention_days["5m"] == 30
    assert s.universe_excluded_symbols == ["ABCUSDT", "XYZUSDT"]


def test_invalid_values_are_rejected() -> None:
    with pytest.raises(ValidationError, match="must divide 60"):
        Settings(SCANNER_INTERVAL_MINUTES=7)
    with pytest.raises(ValidationError, match="must include 1m"):
        Settings(TIMEFRAMES="5m,15m")
    with pytest.raises(ValidationError, match="unknown timeframe"):
        Settings(RETENTION_DAYS="2m=4")


def test_production_requires_strong_secrets() -> None:
    with pytest.raises(ValidationError, match="API_READ_TOKEN"):
        Settings(VALTRIXO_ENV="production")
    strong = "x" * 32
    s = Settings(
        VALTRIXO_ENV="production",
        API_READ_TOKEN=strong,
        API_ADMIN_TOKEN=strong + "y",
        API_WS_TICKET_SECRET=strong + "z",
    )
    assert s.env == "production"
