# Backtesting methodology (Phase 4 design)

**Status: designed, not implemented.** No backtest has been run and no performance figure exists. The platform
will never show a profitability claim that is not backed by a stored `backtest_runs` row.

## Data

- Closed native candles only. For long histories, Binance's public bulk kline archives are preferable to REST
  paging; each run stores a `data_fingerprint` (hash of the candles used) so results can be reproduced.
- Universe per day comes from `scanner_runs.universe` once enough history has accumulated. For earlier periods
  the run must use symbols' listing and delisting dates, and the report states that survivorship bias may remain.

## Simulation rules

- **Event order:** at each closed candle of the entry timeframe, the strategy sees only candles whose close time is
  ≤ that moment, on every timeframe. Higher-timeframe values come from the last *closed* higher candle, never the
  forming one.
- **Fills:** an order decided at the close of candle t fills at the open of candle t+1, plus slippage and half the
  spread. Limit entries fill only if price trades through the level, not just touches it.
- **Stops and targets:** checked on 1m candles inside each entry-timeframe candle; if one candle hits both, the
  stop wins.
- **Costs:** fee per side, slippage per fill, spread, applied to every fill, and reported separately.
- **Sizing:** the Phase 3 risk engine, including step size, minimum notional and exposure caps.
- **Duplicates:** one open position per asset and setup; re-entry only after the previous trade is closed.

## Validation modes

1. **Historical:** one pass over the period.
2. **Chronological validation:** the period split into consecutive folds, reported separately to show stability.
3. **Walk-forward:** parameters chosen on a training window, applied unchanged to the next window, then rolled.
4. **Out-of-sample:** a final period held back and evaluated once.
5. **Paper trading (Phase 5):** the same engine on live closed candles with virtual capital; no exchange orders.

Overfitting guards: parameters are never chosen on the period they are judged on; the number of parameter
combinations tried is recorded with the result.

## Reported metrics

Total trades, win rate, gross profit, gross loss, net P/L, profit factor (gross profit ÷ |gross loss|), maximum
drawdown (peak-to-trough on the equity curve), average R, expectancy (mean P/L per trade in R and in USDT), Sharpe
ratio (daily returns, annualised with √365, risk-free rate 0 unless configured), average holding time, and the
total cost of fees and slippage. Each formula gets a unit test on a hand-built trade list.
