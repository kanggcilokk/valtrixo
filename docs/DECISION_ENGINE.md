# Decision engine

**Status:** implemented, off until `DECISION_ENGINE_ENABLED=true`. Every signal is **PAPER**: recorded and
followed without money. The engine has not been proven profitable (see Results).

It answers two questions, on closed candles only:

- **New positions** (every full hour): which Spot pairs are BUY and which futures contracts are LONG or SHORT.
  Everything else is WAIT, with the reason.
- **What you hold** (every 15 minutes): HOLD, PARTIAL_SELL or FULL_SELL for coins in the Spot portfolio; HOLD or
  CLOSE for futures positions that are open in the journal.

It never sends an order, never changes the portfolio and never closes a journal trade. Spot decisions read Spot
candles and futures decisions read the contract's own candles. Selling Spot and going short are unrelated.

## From setup to signal

1. **Setup.** The strategies in SIGNAL_ENGINE.md are the only source. The engine uses the short-term ones that
   decide on 1H, 4H or 1D candles (`rules.SOURCES`). Long-term strategies hold for months, and `pullback` and
   `breakout` decide on 15m candles, which the history used for records does not have; these five keep working as
   before when you switch them on yourself, but give no engine signals.
2. **Record.** A strategy may only give signals when its own two-year record is not a loss (below).
3. **Score.** 0 to 100; at least `DECISION_MIN_SCORE` (65).
4. **Checks.** Fresh data, spread at most 20 bps, reward/risk at least your minimum (average over all targets,
   after costs), your limits from Pengaturan › Modal & risiko (daily loss, exposure, open positions), and for
   futures: liquidation farther away than the stop, and funding below 0.1% per settlement against the position.
   One failure is enough for WAIT.
5. **Room.** At most `max_open_positions` engine signals per market, one per pair, the highest score first.
6. **Risk Engine**, when it is switched on ([RISK_MANAGEMENT.md](RISK_MANAGEMENT.md)). A signal that does not fit the
   limits is made and followed as usual, but it is not sent, and the pair shows WAIT with the reason.

Nothing forces a number of signals per day. Days without any are normal.

### Score

| Part | Points | From |
| --- | --- | --- |
| Setup quality | 30 | the strategy's record 15, volume 5, not extended from EMA20 5, other strategies agreeing in the last 24 hours 5 |
| Forecast | 25 | only a horizon (24H, 3D, 7D) whose **direction** was proven counts; otherwise 12.5 for everyone |
| Trend | 15 | 1D, 4H and 1H with the trade, 5 each |
| Reward/risk | 10 | 1:1 gives 0, 1:3 gives 10 |
| BTC | 10 | BTC with the trade on 4H and 1D, 5 each |
| Liquidity | 10 | 24h volume and spread |

The score compares setups. It is **not a probability of winning**. Today no forecast direction is proven, so that
part is neutral for every pair.

### Entry, stop and targets

- **Zone:** from half an ATR on the better side of the signal price to a quarter ATR (at most 1%) on the worse side.
- **Waiting** (`PENDING_ENTRY`): the paper entry is the first 15m open inside the zone, within 16 candles
  (4 hours). If the stop is touched first the signal is `INVALIDATED`; if time runs out it is `EXPIRED`.
- **Trend strategies** use a stop of 2 ATR, TP1 at 2R (30%), TP2 at 4R (20%), a 3 ATR trailing stop for the rest, the
  stop at the entry after TP1, and a week at most. Other strategies keep their own preset.
- After the entry a signal is followed by the same code as every paper trade (SIGNAL_ENGINE.md).
- BUY, LONG or SHORT is shown only while the entry is still open. Afterwards the pair is WAIT: chasing the price is
  another trade.

## Records and the engine's own test

`python -m valtrixo.decision.evaluate` runs every week after the forecast training (`valtrixo-evaluate.service`) and
stores its results in `setup_records`.

- **Data:** the training's cached history: the most liquid 50 pairs of every month over three years, coins that were
  delisted later included. Futures use futures candles and real funding.
- **Record:** every setup of the last two years as its own trade with the engine's zone, exits, fees, slippage and
  funding. History is hourly; an hour that touches both the stop and a target counts as a stop.

  | Status | Meaning | Signals |
  | --- | --- | --- |
  | `proven` (lolos) | the lower 95% bound of the average result is above zero | yes, 15 record points |
  | `trial` (percobaan) | the average is above zero, which may be luck | yes, 5 to 10 points, with a warning |
  | `losing` (rugi) | the average is below zero | no |
  | `unmeasured` | fewer than 30 trades or 12 weeks | no |

  The unit for the bound is the week, because coins move together: 40 trades in one week are not 40 pieces of
  evidence.
- **The engine's test** walks through the last 18 months. In each month the engine knows only trades that had
  closed before it, decides with the live rules, and trades one account with your risk per trade and position limit.
  The page shows it next to taking every setup, holding BTC and holding all coins. All positions together stay within
  your exposure limit (times the maximum leverage on futures); before 23 December 2026 the test ignored that limit and
  overstated losses at high risk settings. The average per trade was not affected.

Without records of the current `ENGINE_VERSION`, or with records older than 30 days, there are no new signals.

1R is what a stopped trade loses, costs included, in the test and live alike.

## Results so far

On real Binance **Spot** prices of ten large coins that still exist today, July 2022 to 22 December 2026 (the build
environment cannot reach Binance; the evaluation on the server covers about 50 coins a month including delisted
ones and replaces these figures). Score at least 65, reward/risk at least 2, 1% risk per trade, three positions:

| Test | Trades | Average (lower bound) | Return | Deepest fall |
| --- | --- | --- | --- | --- |
| Spot, Jul 2023 to Dec 2024 (rules were designed on this period) | 148 | +0.28R (+0.02R) | +47% | 12% |
| Spot, Jan 2025 to Dec 2026 (not used for design) | 141 | +0.17R (**−0.13R**) | +22% | 22% |
| Futures rules on Spot prices without funding, Jan 2025 to Dec 2026 | 301 | +0.04R (**−0.15R**) | +6% | 34% |
| BTC held, Jan 2025 to Dec 2026 | | | −52% | 65% |
| Every setup taken, Spot, Jan 2025 to Dec 2026 | 2,932 | −0.27R | −100% | 100% |

On the server, with 241 Spot and 350 futures pairs including delisted ones (July 2025 to December 2026): **−0.08R per
trade on Spot (103 trades) and 0.00R on futures (407 trades). The engine has no edge there.** The next attempt is
tested first: TRADING_MODES.md.

What this says:

- **Not proven.** The lower bound is below zero, so the gain may be luck, and the ten coins are survivors.
- **The record rule does most of the work.** Only the trend breakouts (4H and 1D) have a positive record; the 1H
  pullback, mean reversion and candle strategies lose after costs in every period.
- **The score does not find winners.** It separates bad setups from less bad ones. Within the trend strategies it
  showed no difference.
- Expect about one trade a week per market, fewer than half of them winners, and long losing streaks.

## Coins you hold

This is the advice for coins held for the short term, and for coins without a purpose yet. For "jangka panjang" and "simpan" see
[LONG_TERM.md](LONG_TERM.md).

The line below which a coin is sold (`holdings.py`) is your own invalidation price if you filled it in, otherwise
the higher of the last buy minus 2.5 daily ATR and the highest daily close since then minus 4 daily ATR.

| Decision | When |
| --- | --- |
| FULL_SELL | the 15m close is below the line, or the daily uptrend broke (daily close below EMA50 with 4H in a downtrend, after having been above it since the buy) |
| PARTIAL_SELL (30%) | once each for: the price reached twice the first risk above your average cost; momentum faded on 4H while in profit; a proven forecast turned down |
| HOLD | otherwise |

Advice stays until you record a SELL; a reason you acted on does not come back until it disappears and returns.
After FULL_SELL the price has to close half a 4H ATR above the line before it is HOLD again, so it does not flicker.

Test on the same ten coins, 510 holdings started monthly from July 2022, against simply holding 90 days: the worst 5%
lost 21% instead of 40%, the average gain was 4% instead of 11%. **The rule limits losses; it also sells winners
early.** That is the trade-off, not an edge.

## Futures positions

Read from the journal: open, not paper, market futures. CLOSE when the price reaches the journal's stop or target,
comes within a quarter of the way to the approximate liquidation price, when both the daily and the 4H trend turned
against a position that had them on its side, or when funding is extreme and a proven forecast points the other way.
A stop or target that was reached stays reached when the price comes back, because on the exchange the order has
filled; closing the trade in the journal, or entering another stop, ends the advice. A position without a stop is
judged with 2.5 × the 4H ATR at its entry, and says so. Contracts with an open position keep their candles
even outside the universe.

## Positions that follow a signal

The two sections above know nothing of signals: their line is wider and never ends, so a trade of one week would be
HOLD long after the signal's own rules had sold it. Since step 4j a purchase in the portfolio and a futures trade in
the journal can name the PAPER signal they follow, and are then judged with the exits of the history test
(TRADING_MODES.md), starting from the owner's own entry (`decision/linked.py`, `paper.follow_own`):

- Stop, targets and the time limit come from the recorded price and time and the signal's ATR. The candle in which the
  purchase was made is left out, because its low may be from before it.
- Short term: PARTIAL_SELL for each target reached, until a SELL of that part is recorded; FULL_SELL (futures: CLOSE) at
  the stop, the trailing stop or after seven days. Long term: FULL_SELL at the stop, when the trend breaks at a daily
  close, or when BTC falls below its 200-day average.
- An invalidation price, and the stop, target and liquidation of a journal trade, count as well.
- Futures positions are closed in one go in the journal, so a target is told but the advice stays HOLD.
- If no stop fits the entry (it is too far from the signal), only the owner's own limits and the time limit are left.

One message when the position is first seen, with the orders to place, one per target and one at the end. The PAPER
follow-up messages of that signal are not sent as long as something of it is held, so an event is told once, about the
owner's own position. `asset_decisions.ref_id` is the signal's id for a part of a coin and 0 for the rest.

Nothing is bought, sold or recorded by this. Results of real trades stay in the portfolio and the journal and never
count for the PAPER results.

## Messages

Written to `notification_log` in the same transaction as the change, then sent. Each has a unique fingerprint, so a
restart or a repeated run cannot send it twice (only a crash in the second between Telegram's answer and saving it
can). A failed send is retried up to six times over half an hour; a new signal older than an hour is not sent.

| Message | Switch |
| --- | --- |
| New signal, labelled PAPER, with zone, validity, stop, targets, size, score, record and risks | Sinyal baru |
| Entry, targets, exit, signal cancelled or expired | Entry, target tercapai, exit dan sinyal batal |
| SELL or CLOSE advice, at most once a day per decision (HOLD is sent only when it replaces such advice); a proven forecast turning on an open signal, at most every four hours; one health warning when most pairs had no new data for two hours, repeated after six hours at the earliest | Aset dan posisimu |
| A position that follows a signal: recorded, target reached, sell or close | Aset dan posisimu |
| The long-term rule changed sides: for coins that were sold, and as information while the rule has not passed its test | Aset dan posisimu |
| The weekly recap | Rekap mingguan |
| The trial without the BTC filter: start, trades and how they ended | Uji tanpa filter BTC |
| Signal categories ([CATEGORIES.md](CATEGORIES.md)), once they are switched on | HIGH CONVICTION, OPPORTUNITY, WATCHLIST |

Every message is built from the same parts (`alerts/layout.py`): a first line that says on its own what happened,
because that is all a phone's notification shows; prices under each other in a box narrow enough for a phone; short
blocks with an empty line between them. One sign has one meaning everywhere: 🟢 buy or long, 🔴 short, 🔔 something for
you to do, ✅ and ❌ how it ended, ⚪ nothing came of it, 📈 and 📉 the market, 📌 noted, 🧪 the PAPER test, 📊 the recap,
⚠️ and 🚨 trouble. A message too long for Telegram is cut between its tags, and one that Telegram cannot read is sent
again without markup.

Since step 4h the first two rows, and the forecast that turns on an open signal, are written to the log but not sent:
the history test of engine v1.0 lost money, and next to the signals of the trading modes
([TRADING_MODES.md](TRADING_MODES.md)) they only confused. The signals themselves go on, for the paper report.
`OLD_ENGINE_MESSAGES_ENABLED=true` in the backend `.env` and a restart of the worker sends them again. Advice on held
coins and futures positions, health warnings and the modes' messages are not affected.

### The weekly recap

`decision/weekly.py`, on Monday at 07:30 WIB, half an hour after the week's last daily close. When the server was off it
still comes until Tuesday 19:00 WIB. It says what is left to do, what BTC did, the PAPER trades of the week, every mode
since its start next to what real money asks for (the same figures as on Ringkasan and Sinyal), what the Spot
portfolio is worth and earned, and the journal's closed trades.

The portfolio is valued twice, at the daily closes of both Mondays, from the ledger as it stood then. Deposits and
withdrawals are taken out, so what remains is what prices and trades did. Without a stored price for a held coin it says
so instead of a figure; with a USDT balance below zero (a deposit that was not recorded) it shows the coins only and no
percentage. An error in the recap is logged, undoes nothing else and is tried again with the next candle.
Pengaturan › Telegram sends one at any time, for the seven days up to the last daily close.

There are no quiet hours. A worker that stopped cannot report itself; the guard does
(DEPLOYMENT_GUIDE.md, "The guard").

## Paper trading

It starts when the engine is on and the first records exist, and lasts 14 days with the rules frozen: a change in
`rules.py`, `holdings.py` or `records.py` needs a new `ENGINE_VERSION`, whose results are counted separately. Riset ›
Performa › Sinyal shows the results; win rate and averages stay hidden below 30 finished trades. Two weeks prove that
the machine works as designed, not that it makes money.

## Switch, load and size

- `DECISION_ENGINE_ENABLED=true` in the backend `.env`, restart worker and API, then
  `systemctl start --no-block valtrixo-evaluate`.
- Strategies you switched on under Riset › Strategi keep giving their own signals and messages.
- The hourly check took about 1.5 seconds for 10 Spot and 10 futures pairs in the rehearsal, so expect several seconds
  for 50 and 50. The weekly evaluation: a few minutes and 0.57 GB at its peak, once the history is downloaded.

## Rollback

1. **Switch off:** `DECISION_ENGINE_ENABLED=false`, restart worker and API. New signals and advice stop; open paper
   signals are still followed to their end.
2. **Previous release:** `migrate.sh --rollback <commit>` undoes migration `0010`: the tables `setup_records`,
   `asset_decisions`, `decision_events` and `notification_log` are dropped with their data, engine signals become
   ordinary signals, and those waiting or cancelled before an entry become EXPIRED. Nothing from earlier steps is
   touched. A backup is taken first. Undoing only `0012` removes the links to signals; those positions get the general
   advice again.
