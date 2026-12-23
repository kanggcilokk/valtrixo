# Forecasts

Valtrixo forecasts the price of every watched coin over five horizons and later checks each forecast against
what happened. Step 3a delivers the yardstick: two simple baselines, the schedule, the scoring and the record.
Trained models (step 3b) have to beat these numbers before any of them is shown as a prediction.

A forecast is not a signal. It is one input to the decision engine (step 4).

## What a forecast contains

A distribution of the log return from the reference price to the end of the horizon, stored as its 10%, 50% and
90% quantiles, plus: reference price and time (the close of the last candle used), target time, when it was
issued, until when it is the current one, direction, uncertainty, market regime and the facts leaning up or down.

| Horizon | New forecast every (UTC) | Volatility half-life | Issued at most this long after the reference time |
| --- | --- | --- | --- |
| 1H | 1 hour | 24 h | 15 minutes |
| 4H | 1 hour | 36 h | 45 minutes |
| 24H | 4 hours | 72 h | 60 minutes |
| 3D | 12 hours | 7 days | 60 minutes |
| 7D | 1 day (00:00) | 14 days | 60 minutes |

Rules (`valtrixo/forecast/service.py`):

- Only candles that had closed at the reference time are read, and every timeframe (1h, 4h, 1d) must be up to
  date. A coin whose data is late waits; if it is still late when the time is up, it gets no forecast.
- A worker that was down leaves a hole. Forecasts are never written after the fact.
- Spot forecasts use Spot candles for the scanning universe and held coins. Futures forecasts use futures candles
  for the futures universe. One never stands in for the other.
- At least two weeks of hourly returns with at most 5% of the hours missing, otherwise no forecast.

## The baselines

| Model | Median | 80% range |
| --- | --- | --- |
| `random_walk` | no change | ±1.28 σ, where σ is the exponentially weighted volatility of hourly returns × √hours |
| `momentum` | 0.5 σ × tanh(return of the last horizon-long window / σ) | same width around that median |

Direction is BULLISH or BEARISH only when the median is larger than both a round trip's cost (0.30% Spot, 0.20%
futures) and a quarter of σ; otherwise NEUTRAL. The random walk is therefore always NEUTRAL.

Uncertainty compares the coin's current volatility with its own average over the last 1000 hours (≤ 0.8 low,
≥ 1.25 high). It says how unsettled the coin is now, not how risky it is compared with others.

Regime comes from the daily chart (EMA20, EMA50) or is `volatile` when volatility is 1.5 times normal. The facts
leaning up or down (daily EMA200, 4H EMA20/EMA50, 4H RSI extremes, BTC's daily EMA200, crowded futures funding)
describe the market. They do not move the quantiles and have not been shown to predict anything.

## No edge yet

No horizon has a model with a proven edge, so the page shows the random walk's range and "belum ada edge", without
a direction. The momentum baseline is recorded and scored for comparison and appears only on Riset › Performa.
A model takes over a horizon only when its registry row (`forecast_models`) is set to `active`, which step 3b does
after out-of-sample validation. At most one model can be active per market and horizon.

## Scoring

When a horizon ends, the outcome is the close of the hourly candle ending at the target time. A coin that has left
the universe is still scored: its price is fetched from Binance, so coins that collapse and drop out do not vanish
from the results. If Binance has no candle within two days the forecast is closed as `no_data`, and counted.

A trigger refuses to change a stored prediction, to change a scored row, and to delete.

| Measure | Meaning |
| --- | --- |
| Range coverage | Share of outcomes inside the 80% range. Far below 80%: too narrow. Far above: too wide. |
| MAE, RMSE | Size of the miss between the median and the outcome. |
| Pinball loss | Average over the three quantiles; the lowest score goes to an honest range. |
| Skill | How much lower the pinball loss is than the random walk's on exactly the same forecasts. Above 0 is better. |
| Direction accuracy | Non-NEUTRAL forecasts only, next to what always guessing the commoner direction would have scored. |

Coins move together, so 50 coins in one hour are not 50 independent results. Percentages are withheld until there
are at least **30 distinct reference times** ("sampel belum cukup"). That takes a bit over a day for 1H and 4H, about
six days for 24H, 18 days for 3D and 37 days for 7D. Even then, overlapping windows (24H forecasts every 4 hours)
share most of their hours, so treat early numbers as an indication.

Forecast results are kept apart from trading results, which are on Trading › Sinyal and Jurnal.

## Switch, load and size

`FORECAST_ENABLED=true` in the backend `.env` starts issuing and scoring; restart the worker and the API. It is off
by default. Turning it off again stops both; the record stays.

Coins are handled eight at a time per pass of the worker's loop (about a second per market in a sandbox with two
cores), so signals are not held up. A row takes about 520 bytes with indexes. With 50 Spot and 50 futures coins that
is roughly 11,400 rows a day, or about 2 GB a year. Nothing is pruned.

## Rollback

`FORECAST_ENABLED=false`, or `migrate.sh --rollback <commit before this step>`, which drops both tables with their
data after a backup.
