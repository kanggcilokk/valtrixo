# Forecasts

Valtrixo forecasts the price of every watched coin over five horizons and later checks each forecast against
what happened. Two simple baselines are the yardstick (step 3a). Trained models (step 3b) are used only where they
beat that yardstick on data they have not seen, and lose the job when they stop doing so.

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

## The trained models

LightGBM quantile regression (10%, 50%, 90%), one model per market and horizon, learning from all coins together
(`forecast/model.py`). It predicts the return divided by the coin's current volatility, so without a pattern in the
data it says about the same as the random walk. The range is then stretched or shrunk by one factor, measured on
months the trees have not seen, until it holds 80% of outcomes (conformal calibration, factor limited to 0.5–2).

**Inputs** (`forecast/features.py`), from closed candles only: returns over 1 hour to 30 days, volatility at several
speeds, how lively the coming hours of the day usually are, distance to averages (20, 50 and 200 on 4H and daily),
RSI, place in the 1, 7 and 30 day range, volume against normal, BTC's own movement and volatility, strength against
BTC, hour and weekday; for futures also the funding paid over the last day and week. Basis and open interest are not
used: Binance's history of them does not reach back far enough to train on. Averages are plain moving averages, not
EMAs, because their window ends: the worker's 1000 hourly candles then give exactly the value training computed from
years of data.

**History** (`forecast/history.py`): three years (`FORECAST_TRAIN_DAYS`). At the start of every month the 50 most
liquid coins *of that time* are chosen, from every pair Binance had then, with the same volume and age limits as the
live universe. Delisted coins are included for the months they were popular; their candles come from Binance's public
archive. Using today's list instead would keep only the survivors and flatter every result. If the archive's list
cannot be read, training goes on without them and the dashboard says that the results may be too good.

**Validation**: six test periods of 90 days, the latest 540 days. For each, the model learns only from outcomes known
one horizon before the calibration months start, with one more horizon left out (purge and embargo), is calibrated on
the 90 days before the test period, and is then scored on it. The settings are fixed in the code and are not tuned on
these results. The model that goes live is built in exactly the same way, with today as the end.

### When a model is used

| Question | Condition |
| --- | --- |
| Is the forecast better? | Pinball loss at least 0.5% below the random walk's, lower 95% bound above 0, at least 300 forecasts at 30 distinct times, range holds 74–86% of outcomes |
| Is the direction better? | The median beats "no change" (lower 95% bound above 0), and at least 300 forecasts at 30 distinct times that name a direction are right more often than always naming the commoner one |
| Is it still good? | Once the model has 30 distinct times of live, scored forecasts in the last 60 days, those must beat the random walk too |

The bound comes from resampling whole weeks (longer blocks for 7D), because coins move together. This is stricter
than the agreed "skill above 0 on 300 forecasts", which 50 coins reach within hours.

The two answers are separate, and the usual result is yes to the first and no to the second: volatility can be
forecast, direction hardly. Then the page shows the model's range ("model teruji"), the median stays at "no change"
and the direction reads "belum ada edge". A direction appears only when its own test is passed, together with the
model's reasons (which groups of inputs moved the median).

A model that passes becomes `active` in the registry; one that fails becomes `candidate`: its forecasts are recorded
and scored for comparison on Riset › Performa, but the random walk stays in charge. Either way the previous version is
retired, so the newest verdict always decides. Results of all versions count as one record. The worker does not use a
model older than 30 days, or one whose file is missing or was changed; the page then says so and shows the baseline.

### Results on real prices

Before release the walk-forward was run on real hourly Binance candles of ten large Spot coins (BTC, ETH, BNB, SOL,
XRP, ADA, DOGE, AVAX, LINK, DOT). The code was fixed on test periods up to June 2025; July 2025 to 21 December 2026
was then looked at once:

| Horizon | Better than the random walk (lower bound) | Range holds | Direction |
| --- | --- | --- | --- |
| 1H | +2.5% (+2.0%) | 80.2% (random walk 85.3%) | not proven |
| 4H | +1.3% (+0.8%) | 79.7% (84.3%) | not proven |
| 24H | −1.3% (−2.5%) | 80.0% (82.1%) | not proven, worse than "no change" |
| 3D | −4.5% (−6.5%) | 79.0% (83.5%) | not proven, worse than "no change" |
| 7D | −7.9% (−12.9%) | 74.6% (81.4%) | not proven, worse than "no change" |

So a better range for the next hours, and no direction at any horizon. The server's own training uses about 50 coins
a month per market and includes futures and delisted coins, so its numbers will differ; they are shown under Riset ›
Performa. None of this says that trading on it makes money.

### Higher or lower

The quantile model names a direction only when its median beats "no change" and pays for a round trip, which it never
did. "Does the price end higher or lower than now?" is a smaller question, and it has its own model per market and
horizon (`forecast/side.py`): the average of a ridge logistic regression and 80 small boosted trees, on the same inputs,
coins and test periods. It answers with a chance, for example 54% higher.

An answer is shown for every horizon, proven or not, on Pasar › Analisis koin, Pasar › Forecast and Riset › Performa.
Next to it stands how often answers of the same strength (50–52%, 52–55%, 55–60%, above 60%) were right in the test
periods, and "terbukti" or "belum ada edge". On the chart the edge of the range on the likelier side is coloured, paler
while it is not proven, and neither side when the chance is below 52%.

"Terbukti" needs all of:

- at least 300 answers at 30 distinct times;
- right more often than half the time, with the lower 95% bound (blocks of a week, 14 days for 7D) above 50%;
- right more often than always naming the side that turned out commoner;
- chances that are better than a flat 50% (squared error, lower bound above 0);
- right more often than not in both halves of the test;
- and once there are 30 distinct times of live answers in the last 60 days, the same first and third condition there.

The settings were chosen on real prices of ten large Spot coins up to June 2025. The latest 540 days were then
looked at once:

| Horizon | Right, January 2024 to June 2025 (lower bound) | Right, July 2025 to December 2026 (lower bound) | Answers of 55–60% there | Result |
| --- | --- | --- | --- | --- |
| 1H | 52.8% (51.8%) | 52.0% (50.9%) | 56% | close: only the chances were not better by enough |
| 4H | 52.6% (51.6%) | 51.1% (50.1%) | 56% | close, for the same reason |
| 24H | 52.5% (50.9%) | 51.7% (49.8%) | 50% | not proven |
| 3D | 52.5% (49.2%) | 51.0% (47.5%) | 44% | not proven |
| 7D | 52.8% (48.6%) | 49.1% (45.1%) | 49% | not proven |

So there is probably something small in the next hours and nothing visible beyond a day. The server's training has five
times as many coins and also judges futures; its verdicts are the ones that count.

**It is not a trading signal.** Following every 1H or 4H answer would have earned about 0.01% per trade before costs,
and buying and selling costs 0.30% on Spot. The decision engine, the trading modes and the PAPER trades do not read these
answers. Taking the general rise or fall of the market out of the answers, or correcting the chances on the last 90 days,
made them no better on later data.

Each answer is a row of its own in `forecasts` with the chance in `chance_up`; the range columns repeat the random
walk's, and the results leave them out. In the registry the model has the key `side` and is always `candidate`, because
the one active place per horizon belongs to the range.

### Training

`FORECAST_MODEL_ENABLED=true` in the backend `.env` (with `FORECAST_ENABLED=true`) switches both training and use on.
`valtrixo-train.timer` runs it every Sunday 19:00 UTC (Monday 02:00 WIB) as its own process at the lowest priority.
Progress and the outcome are on Riset › Performa and in `journalctl -u valtrixo-train`. By hand:

```bash
systemctl start --no-block valtrixo-train      # now, in the background
cd /opt/valtrixo/services/engine && runuser -u valtrixo -- .venv/bin/python -m valtrixo.forecast.train --dry-run
                                               # prints the results, changes nothing
```

In a rehearsal with 305 pairs over both markets the computing took about 8 minutes on two cores and 0.6 GB of memory
at its peak; the models for higher or lower add a few minutes. The first run also downloads three years, at a pace that
leaves most of Binance's request limits to the scanner: about an hour by calculation. Later runs fetch only the new week.
Disk: about 0.2 GB of history and 1 MB of models a week.

If a run fails (Binance unreachable, more than 10% of the coins missing), nothing changes: the models in use stay
until they are 30 days old.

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

A trained model is replaced every week, and its versions are measured as one.

Forecast results are kept apart from trading results, which are on Trading › Sinyal and Jurnal.

## Switch, load and size

`FORECAST_ENABLED=true` in the backend `.env` starts issuing and scoring; restart the worker and the API. It is off
by default. Turning it off again stops both; the record stays.

Coins are handled eight at a time per pass of the worker's loop (about a second per market in a sandbox with two
cores), so signals are not held up. A row takes about 520 bytes with indexes. With 50 Spot and 50 futures coins that
is roughly 11,400 rows a day, or about 2 GB a year; with the trained models recorded as well, 23,000 rows and about
4.5 GB. Nothing is pruned. The daily backup includes them, so 14 backups grow along.

## Rollback

`FORECAST_MODEL_ENABLED=false` and a restart of the worker put the baselines back in charge at the next full hour;
training then does nothing. `FORECAST_ENABLED=false` stops forecasts altogether. Going back to the release before the
trained models (`migrate.sh --rollback <commit>`) needs no database change: the older version ignores `lightgbm` rows
except that a horizon with an `active` model would show no new forecasts, so first run
`sudo -u postgres psql valtrixo -c "UPDATE forecast_models SET status = 'retired' WHERE key = 'lightgbm'"`. Going back
before the baselines drops both tables with their data after a backup. Going back to before the answers "higher or lower"
(migration `0017`) drops the column with the chances; the older version keeps scoring the open rows and does not show them.
