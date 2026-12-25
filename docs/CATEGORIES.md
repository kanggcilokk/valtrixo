# Signal categories: HIGH CONVICTION, OPPORTUNITY, WATCHLIST

Phase 4 of the Adaptive Signal Intelligence design. Off by default (`CATEGORIES_ENABLED`). Everything stays manual: a category
is a message, never an order.

```
opportunity tracker, every hour          category step, in the same process, after the cycle is stored
  finds and follows every setup    ──►   1. a category for every new setup, with its reasons
  (OPPORTUNITIES.md)                     2. OPPORTUNITY and HIGH CONVICTION: size, Risk Engine, message
weekly regime test (REGIMES.md)    ──►   3. what became of those that were told
Risk Engine's rules                ──►   4. at 07:00 and 19:00 WIB the watchlist
                                                 │
                         opportunity_categories, watchlist_items, category_state, notification_log ──► Telegram (worker)
```

| Module | Job |
| --- | --- |
| `categories/rules.py` | Which category the evidence allows; pure |
| `categories/watch.py` | Which setup lacks only the price; pure |
| `categories/messages.py` | The words on Telegram |
| `categories/service.py` | The step: reads, judges, sizes, queues |
| `categories/recap.py` | The lines in the Monday recap |
| `categories/status.py` | What it would send now and what it did, for the API and the terminal |
| `db/category_repo.py` | Its database access |

## The rules

A category comes from evidence, not from a score. The evidence is the weekly regime test: how the strategy did in the trend and
in the volatility that BTC has now, two cells of `strategy_permits`. Written down on 25 December 2026, before anything was
judged by them.

| Category | Condition |
| --- | --- |
| **OPPORTUNITY** | In at least one of the two cells the strategy earned (`candidate` or `passed`), and in the other its average trade did not lose. While volatility is high, that cell has to be one it earned in |
| **HIGH CONVICTION** | Both cells `passed` all six conditions, **and** the PAPER mode that took the setup meets every condition for real money (`decision/ready.py`: 60 days, 30 trades, an average like in the test, no deeper fall) |
| **Rejected** | Everything else. Written down with its reasons and followed to its end, never sent |

A strategy is judged under its own name and as part of the PAPER mode that uses it, if the setup meets that mode's own
conditions (its BTC filter, its coins). The best evidence counts. A regime test older than 15 days gives no category in
that market at all.

Both categories also need, in this order:

1. The setup is at most 90 minutes old, and not over already.
2. A known spread of at most 20 bps, and no funding of 0.1% or more per settlement against it.
3. A size for the owner's settings: capital, risk per trade, open positions, exposure, the exchange's minimums, a liquidation
   further away than the stop.
4. The Risk Engine's rules ([RISK_MANAGEMENT.md](RISK_MANAGEMENT.md)): 3% of the capital per direction, the daily loss, positions
   without a stop. **They hold here whatever the Risk Engine's own switch says**, because a category is defined by them. What was
   told and still runs counts as taken, with what its stop would lose now. A limit that cannot be checked holds the setup back.

A detector ([DETECTORS.md](DETECTORS.md)) needs one thing more: a kind of market only speaks for it when it also earned there in
2020 to 2023 (rules version 2; nothing changed for the strategies).

There is no minimum reward/risk: the levels are those of the strategy that was tested, and a filter on top of them was not.

### Is it any good? Tested on years it did not see

The rule was applied to every trade of the history test, with the cells of one period choosing and another period being
measured. Real Binance Spot prices, delisted coins included; for futures they are a stand-in, without funding. Averages after
costs, a week counts as one observation:

| Chosen on | Measured on | OPPORTUNITY | Lower 95% bound | Rejected | Random entries |
| --- | --- | --- | --- | --- | --- |
| 2020–2023 | 2023–2026 | **+0.06R**, 717 trades | −0.09R | −0.17R | −0.06R |
| first half of 2023–2026 | second half | **+0.11R**, 40 trades | −0.18R | −0.19R | +0.06R |
| 2023–2026 | 2020–2023 | **+0.20R**, 530 trades | +0.07R | −0.12R | +0.09R |

So the category separates: what it lets through did better than what it rejects, every time. But the profit is small, and in the
two tests that go forward in time it cannot be told from zero. That is why an OPPORTUNITY says "belum terbukti" and not to use
real money. On its own evidence of 25 December 2026, nothing can be HIGH CONVICTION yet.

## On Telegram

| Event | Message |
| --- | --- |
| A new OPPORTUNITY or HIGH CONVICTION | At once: entry zone and until when, stop, targets, what to close where, size and what a stop costs, how the strategy did in this kind of market and what it has not passed, the Risk Engine's word, the latest end |
| More than three OPPORTUNITIES in one direction at once | One message, with the loss if all of them hit their stop |
| Targets, end, cancelled, and an entry that had to be waited for | Once each. The tracker looks every hour, so up to an hour after it happened |
| The market or the weekly test changes and the strategy is not allowed any more | Once, with the reason. Stop and targets stay as they were |
| WATCHLIST | 07:00 and 19:00 WIB, one line per coin. Only when a coin is on it that was not on the last one |
| Rejected | Nothing. The number is in the Monday recap |

**No second message about the same thing.** A setup that went out as a PAPER or live signal is not told again
(`quiet = paper` or `signal`), and while something runs on a coin in one direction, another setup there is only written down
(`quiet = coin`). The one exception: a PAPER signal that is HIGH CONVICTION gets one message that says so. PAPER messages
themselves are not changed in any way.

Every message has a fingerprint that can exist once in `notification_log`, written in the same transaction as the category.
`told_twice` in the status counts coins that were told twice while the first was still running; it has to be 0.

Each category has a switch in Pengaturan › Telegram (`notify_high`, `notify_chance`, `notify_watch`). The kinds in
`notification_log` are `high`, `chance` and `watch`. The first message of a setup is not sent when it is more than an hour late,
and what the owner never heard of gets no sequel.

The watchlist holds setups whose conditions all hold but one, when that one is the price passing a level at most 1.5 ATR away: a
20-day or 30-candle high or low, a Bollinger band, or the bounce of 5% that a fallen coin still lacks. Only strategies that would
get a category in the market of now, and no coin that already has a signal or a morning order.

"45 dari 100 untung" is what happened in the test, not a chance of winning. No probability is shown anywhere.

## Why PAPER and live signals cannot notice it

- It runs in the opportunity tracker's process, after the cycle is stored. An error is logged and tried again later; the tracker
  goes on. The main worker is another process.
- It writes three tables of its own and rows in the message queue. No code that decides on a signal, a PAPER trade or a risk
  reads them (`test_nothing_that_decides_reads_the_categories`).
- The main worker only learned to send three more kinds of messages, and to add three lines to the Monday recap. If counting for
  those lines fails, the recap goes out without them.

Rehearsed on five days of real candles with the live engine, PAPER, the tracker and the categories running together, against the
code before it: all 41,084 rows and 112 messages are the same, except for the new lines in the recap, the migration number and
the switches. With the categories off, the recap is the same too.

Six more days, in May 2026 when the market was calm: 189 setups on ten coins, 9 told as OPPORTUNITY, 3 held back by the 3% limit,
23 messages, none twice. The busiest day had 4 new ones. Most of the time there is nothing: over 2023 to 2026 the evidence of the
years before allowed four or five short-term setups a week on all coins, half of them Spot modes that PAPER tells anyway.

## Running it

```bash
bash /root/valtrixo/deploy/vps/categories.sh preview 14   # what would have come; reads only, sends nothing
bash /root/valtrixo/deploy/vps/categories.sh on
bash /root/valtrixo/deploy/vps/categories.sh status
bash /root/valtrixo/deploy/vps/categories.sh off
```

`on` needs a running tracker, a regime test of the last 15 days, and 14 days of tracker records: the condition of phase 1. It
restarts the tracker and the API, not the worker. Setups from before are not judged.

The API: `GET /api/opportunities/categories`, `category` in `/api/opportunities`, and the evidence and reasons in
`/api/opportunities/{id}`.

## Rollback

1. `categories.sh off`. Nothing is judged or sent any more; PAPER, signals and the tracker go on. What was written stays.
2. The release before: `migrate.sh --rollback <commit>`. The downgrade of `0021` drops the three tables and the three switches and
   files the messages that were sent under `decision`. Opportunities, signals and PAPER trades stay.
3. The database from the backup that `migrate.sh` made before `0021`.

Migration `0021` only adds and can run twice.

## Tests

`tests/unit/test_categories.py` (rules, watchlist, wording, what may read or write what) and
`tests/integration/test_categories.py` (every message once, limits, changes of the market, a failing step, the switch, the API,
the migration up and down).

Not run yet: on the server.
