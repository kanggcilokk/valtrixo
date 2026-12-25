# Opportunity tracking and market regimes

**Status:** phase 1 of the Adaptive Signal Intelligence design. Built, and **off** until it is switched on
(`OPPORTUNITIES_ENABLED`, default `false`). It records. It gives no signals, sends no messages, and changes no strategy,
filter, risk setting, PAPER decision or Telegram message.

Why: signals are rare, and until now nobody could say what the filters throw away. The database kept the signals that went
out, and the reason a pair is on WAIT only until the next hour. This writes down **every** setup the existing strategies
find, whether it became a signal or was refused, with every reason, and follows each one to its end by the same rules. The
purpose is accurate data about the opportunities in the market, not more trades.

## How it works

```
 main worker (unchanged)                          opportunity tracker (a process of its own)
 ───────────────────────                          ──────────────────────────────────────────
 candles ─► engine 1.0, strategies, PAPER modes   every hour, five minutes after the close:
    │              │                              1. market regime of days that have ended
    ▼              ▼                              2. follow what runs, on the newest candles
 PostgreSQL: candles, signals, mode_trades  ───►  3. look at every new close of every pair for setups
             (read-only for the tracker)          4. why did it become a signal, or not?
                                                       │
                                                       ▼
                        opportunities, opportunity_events, market_regimes, opportunity_state
                        (its own four tables, the only ones it writes)
```

| File | What it does |
| --- | --- |
| `opportunity/regime.py` | the regime of a day; pure |
| `opportunity/detect.py` | which setups there are on one candle close; pure, with the strategies of `signals/strategies.py` |
| `opportunity/gates.py` | which way each became a signal, or every condition that refused it |
| `opportunity/follow.py` | entry, exit and result after costs; pure, with the rules of the history test |
| `opportunity/source.py` | the little it asks Binance: settled funding, candles of coins that left the universe |
| `opportunity/service.py` | one cycle |
| `opportunity/worker.py` | the process: the switch, retries, a clean stop |
| `opportunity/verify.py` | checks what was written against the candles |
| `db/opportunity_repo.py`, `api/routes_opportunities.py` | queries, and four read-only endpoints |

### What is found

The strategies as they are, on closed candles only, with as many candles as the live engine reads:

- every short-term strategy of the engine and the strategy lab, on Spot and futures (the 15m ones too);
- the strategies of the PAPER modes: the hourly 1D breakout, the short of a bounce, and their daily versions;
- three detectors that are only recorded: out of a narrow range, off the floor of a range, and the short at a lost support
  ([DETECTORS.md](DETECTORS.md));
- the long-term Spot rule (`weeks`) and the BTC and ETH futures rule (`trend_btc_eth`), at the daily close.

A setup of which only the strategy's own BTC condition fails is written down too, with `complete = false`, always as
refused. No other condition is dropped: without it there is no setup.

One opportunity runs at a time per strategy, pair and side, as in the history test. A new setup meanwhile only raises
`repeats`. One that became a signal always gets a row of its own.

Left out: the long-term strategies of the strategy lab, which hold for up to a year, and morning orders that were not hit
(those are in `mode_trades`). A breakout that an order bought is linked to that order.

### Why it was refused

`reasons` holds every condition that failed, not only the first: `{by, code, text}`.

| `by` | `code` |
| --- | --- |
| `strategy` | `btc_against`: its own BTC 4H condition |
| `engine` (1.0) | `record_losing`, `record_unknown`, `score`, `reward_risk`, `spread`, `forecast_against`, `liquidation`, `funding`, `exposure`, `positions_full`, `daily_loss`, `order_size`, `stop_distance`, `pair_busy`, `other_setup`, `not_measured` (15m strategies), `off` |
| `paper` (the modes) | `test_failed`, `spare` (another version is used), `market_filter` (BTC against its 200-day average), `not_liquid` (not among the most traded), `pair_busy`, `no_room`, `late_trend`, `held_back`, `off` |
| `user` | `pair_busy`: a strategy you switched on |
| any | `not_issued`: it passed everything, but the worker was late |

An engine that decides later than the tracker looked (BTC's daily candle can be late) is no problem: the opportunity becomes
an issued one in the next cycle, with a stage `linked`.

A live signal that the Risk Engine held back ([RISK_MANAGEMENT.md](RISK_MANAGEMENT.md)) is an issued one too: the signal
exists and is followed, it was only not sent. Its reference then has `held` with the codes.

The engine's conditions come from its own function (`DecisionService._judge`), so they cannot drift from it. Whether a
signal exists is read from `signals` and `mode_trades`, never assumed.

### How it ends

The same for all of them, refused or not, or their results could not be compared:

- **Entry**: within four hours, at the open of a 15m candle inside the entry zone. Outside it, or when the stop is touched
  first, it is `missed` and has no result.
- **Exit**: the plan the engine uses for that strategy (stop, targets, break-even, trail, a holding time of a week at
  most). `weeks` and `trend_btc_eth` use the exits of their modes.
- **Costs**: your fee and slippage settings as they were when it was found (kept in `costs`), 2 bps of spread, and for
  futures the funding that was really settled between entry and exit.
- `result` is a share of the position, `result_r` the same in units of what a stop loses, costs included.

It is worked out again from the candles in every cycle, like the PAPER trades, so a restart cannot make it drift. What has
ended is never changed. When candles or funding are not there yet, it stays open and says so in `waits_for`.

### What it believes of Binance

Candles come from the database. Binance is asked only for settled funding, which nobody stores, and for the candles of a
coin that left the universe. An empty or shortened answer looks exactly like a coin that did not trade, and a result
worked out from it would be wrong for good. So an answer counts only when it can be believed:

- **Candles** are asked for from one that is known already. The answer has to begin with that one, at the same price, and
  hold every other one that is known. Only a candle that is missing *between* others of such an answer counts as never
  traded; the end of an answer never does.
- **Funding** has to hold the settlement at the last 00, 08 or 16 UTC before the entry and every one that was held
  through: every contract settles then.
- A coin has **stopped trading** (`exit_reason = 'gone'`, at its last price) when two cycles in a row get a believable
  answer without a trade for three days.
- Anything else (empty, HTTP 400, a page instead of data, impossible prices) is no answer. The opportunity waits, and the
  next cycle asks again.
- After 336 cycles without an answer (two weeks) it ends as `missed` with `exit_reason = 'no_data'` and **without a
  result**: any result would be made up. `waiting_for_data` in the `worker` row of `opportunity_state` counts them.

### The market regime

One row per market and day, from BTC's daily candles of that market, written after the day has ended and never changed:

- `trend`: `bullish` (close above the 50-day EMA, and the 20-day EMA above it), `bearish` (both the other way),
  `sideways` (the rest);
- `volatility`: the 14-day volatility against its own median over 180 days: `high` from 1.3 times, `low` up to 0.75 times.
  `unstable` marks days at twice the median or more.

Every opportunity carries the regime known at its candle. No signal depends on it. Whether a strategy does better in one of
them is measured every week on years of history, with the same function ([REGIMES.md](REGIMES.md)).

## Why PAPER cannot notice it

- It is another process with another service. It cannot raise, hang or restart inside the worker.
- No file of `decision/`, `paper/`, `signals/`, `risk/` or `alerts/` was changed for it, and nothing in them that decides
  imports it. Only the weekly regime test ([REGIMES.md](REGIMES.md)), a run of its own, uses its function for the regime of a
  day.
- Everything it reads is read in transactions that PostgreSQL itself keeps read-only. It writes to its own four tables,
  which have no foreign key to or from another table.
- Its transactions are short, one pair each, with a limit on how long they may run or wait for a lock.
- It runs behind the worker: low priority for CPU and disk, 600 MB of memory at most, first to go when memory is short.
- It asks Binance for at most 40 things per cycle, usually a handful, because the worker shares the address. After a rate
  limit or a ban it asks for nothing until that is over, an hour at least, also after a restart (`binance_rests_until` in
  the `worker` row, and a line in `status`). No request takes longer than 90 seconds, whatever keeps it.
- While it waits for Binance it has no transaction open, and none lasts for a whole cycle. An open one would keep
  PostgreSQL from cleaning up dead rows in every table, those of PAPER and the daily retention included.
- Two trackers at once do no harm: a pair is written only when it is still as it was read.
- It holds no Telegram client.

One pair that fails is skipped and looked at again in the next cycle; the others go on.

## Switching it on and off

It needs migration `0019`. `update.sh` stops for it, and `migrate.sh` shows the SQL, takes a backup and asks before it runs
(DEPLOYMENT_GUIDE.md). After that the tracker is still off.

```bash
bash /root/valtrixo/deploy/vps/opportunities.sh on        # sets OPPORTUNITIES_ENABLED=true and starts it
bash /root/valtrixo/deploy/vps/opportunities.sh status    # running? when was the last cycle, how many so far
bash /root/valtrixo/deploy/vps/opportunities.sh off       # stops it; what was written stays
journalctl -u valtrixo-opportunities -f                   # what it is doing
```

None of these restarts the worker, the API or the dashboard. It starts at the next hourly close; nothing is made up for the
time before, except the regimes, which only need daily candles. After a pause it catches up to four days. Candles that do
not come within six hours are skipped and counted (`skipped` in `opportunity_state`).

On another setup (Render, local): `OPPORTUNITIES_ENABLED=true python -m valtrixo.opportunity.worker`.

## Rollback

From light to heavy; the first is enough for almost everything:

1. `opportunities.sh off`. PAPER never depended on it, so nothing else has to be done.
2. Back to the version before: `migrate.sh --rollback <commit>`. It takes a backup, asks, stops the tracker, drops the four
   tables **with what they hold**, and installs that version.
3. The database itself from the backup that `migrate.sh` made before `0019`: the command is printed with the backup's name.

Migration `0019` only adds. It can run twice, and its downgrade leaves the schema exactly as `0018` had it.

## Checking the results

```bash
bash /root/valtrixo/deploy/vps/opportunities.sh verify             # the last 7 days
bash /root/valtrixo/deploy/vps/opportunities.sh verify --days 30
```

It reads only, and works everything out a second time: the regimes, that every opportunity is a setup with that price and
ATR, that no setup is missing (300 random hours), that entry, exit and result come out the same (what still runs, as far as
it has come), that the funding is complete, that every signal and PAPER trade is among the issued ones with the same result,
and that nothing hangs.

It uses the stored candles. Funding, and the candles of coins that left the universe, are not stored: it asks Binance for
them again, by the same rules, so an answer that was wrong the first time is found.

| Line | Means | Exit code |
| --- | --- | --- |
| `OK` | everything that was looked at adds up | 0 |
| `BELUM` | nothing wrong, but a part could not be checked: Binance did not answer. Run it again later | 2 |
| `BEDA` | something does not add up; the lines below name it | 1 |

By hand, in `sudo -u postgres psql valtrixo`:

```sql
-- how many, and what became of them
SELECT market, strategy, side, verdict, count(*) found, count(*) FILTER (WHERE state = 'closed') ended,
       round(avg(result_r) FILTER (WHERE state = 'closed')::numeric, 2) mean_r
FROM opportunities WHERE complete GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4;

-- what each filter refused, and how that would have ended
SELECT r->>'by' "by", r->>'code' code, count(*) refused, count(*) FILTER (WHERE state = 'closed') ended,
       round(avg(result_r) FILTER (WHERE state = 'closed')::numeric, 2) mean_r
FROM opportunities, jsonb_array_elements(reasons) r WHERE verdict = 'rejected' GROUP BY 1, 2 ORDER BY 3 DESC;

-- one from beginning to end
SELECT stage, occurred_at, price, details FROM opportunity_events WHERE opportunity_id = 1 ORDER BY occurred_at, id;
```

The API has the same: `GET /api/opportunities`, `/api/opportunities/{id}`, `/api/opportunities/summary` and `/api/regime`.

**Reading them honestly.** A mean over fewer than 30 ended opportunities says nothing (`enough` is false there). Coins move
together, so a hundred opportunities of one week are closer to one observation than to a hundred. A filter whose refused
opportunities did well for some weeks is a question for phase 3's test on years of history, not a reason to open it.

## Known differences

- Futures: the price of an opportunity is the contract's 15m close. The engine takes the mark price of the second it
  decides, which nobody stores. Signals of the engine 1.0 can therefore enter one candle earlier or later than their
  opportunity. PAPER trades of the modes use the close too, and match.
- An opportunity bought by a morning order is followed as an hourly breakout, so its entry differs from the order's.
- A setup that waits for its entry zone keeps the next one of that strategy away for up to four hours. The history test,
  which looks back, knows that it will be missed and does not wait.
- When an opportunity is found more than 90 minutes late (`late`), the spread, forecast and portfolio of that moment are
  gone, and those conditions are not judged.

## Size

Measured on five days of real candles: about 430 opportunities a day for 100 pairs, some 160,000 a year, or 400 MB with
their stages. They are part of the daily backup. A cycle took two to three seconds for 18 pairs, so 10 to 20 for 100.

## Rehearsed

**Next to the engine.** The whole worker (engine 1.0, three strategies switched on, the PAPER modes, Telegram through a
stand-in) ran over real Binance candles of 9 coins on both markets, 10 to 15 August 2025, 480 steps: once alone, once with
the tracker running at the same time, once with a tracker that was made to fail 545 times. All 38 older tables and all 112
messages came out the same, 41,084 rows, apart from wall-clock times and one thing: with the tracker, two WAIT entries that
the engine writes in the same instant can swap their numbers, because that query has no order. The tracker found the same
387 opportunities every time.

**As a service.** On a separate machine with systemd, PostgreSQL 16, the real installer and 100 pairs of real candles, with
a stand-in for Binance: start, stop, restart, a killed process, a restarted or missing database, missing tables, a reboot,
`migrate.sh` forward and back. Two days of catching up, killed twice and with a restart of PostgreSQL in between, wrote the
same 625 opportunities and 1,713 stages as one undisturbed run.

**When Binance misbehaves.**

| | Before | Now |
| --- | --- | --- |
| HTTP 418 with `Retry-After` of three days | the next cycle never ended, and no dead row could be cleaned up meanwhile | every cycle ends as usual, one request in all, everything can be cleaned up |
| One empty answer or HTTP 400 for candles of 10 pairs that had left | 3 wrong opportunities, called right by `verify` | 0; `verify` names those 3 |
| One empty answer for funding | 26 wrong results, called right by `verify` | 0 |

Not run yet: against live Binance.

## What comes later

Decided, but **not** part of this phase and not in the code:

- **Phase 2, risk engine**: positions in the same direction together risk at most **3% of the equity**.
- **Phase 3**, built: every strategy tested per regime on years of history ([REGIMES.md](REGIMES.md)). A short of breakdowns
  in a weak market was tested there too. The short failed and is not installed.
- **Phase 4, signal categories**, built: a category OPPORTUNITY goes straight to Telegram, labelled "belum terbukti"
  ([CATEGORIES.md](CATEGORIES.md)).
- **Phase 5**, built: the tab Peluang on the page Sinyal, with a conclusion per filter ([EVALUATION.md](EVALUATION.md)).
- **Phase 6**, built: detectors for levels and for a sideways market, recorded only ([DETECTORS.md](DETECTORS.md)).

Still open: open interest and funding are deleted after 30 days (`METRICS_RETENTION_DAYS`). The values at the moment of each
futures opportunity are kept in its `facts`; a permanent daily summary was left out of phase 1.
