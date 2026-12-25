# Evaluation: what became of the opportunities, and is a filter too strict?

Phase 5 of the Adaptive Signal Intelligence design: the tab **Peluang** on the page Sinyal. It reads what the opportunity
tracker ([OPPORTUNITIES.md](OPPORTUNITIES.md)) and the signal categories ([CATEGORIES.md](CATEGORIES.md)) wrote down. It has no
table, no switch and no process of its own, and it changes nothing: no filter, no limit, no signal.

| Module | Job |
| --- | --- |
| `opportunity/results.py` | Every count, average and conclusion; pure functions without a database |
| `db/opportunity_repo.py` | `for_evaluation`: one query. `sent`: the same rule for "became a signal" in SQL, for the list |
| `api/routes_opportunities.py` | `GET /api/performance/opportunities`, and the list with `signal=true` or `false` |
| `apps/web/src/app/signals/opportunities.tsx`, `lib/opportunities.ts` | The page and its words |

## What counts as a signal

An opportunity **became a signal** when the owner could have acted on it: a PAPER mode took it, engine 1.0 or a strategy that is
switched on made a live signal of it, or its category was told on Telegram. Two things in `refs` do not count:

- the trials without the market filter: they record what that filter holds back;
- a live signal that the Risk Engine held back. It was never sent, so it counts as refused, by the Risk Engine.

Refused opportunities and signals are never added up. They stand in columns or views of their own.

## Is a filter too strict?

An opportunity is often refused by several filters at once. Loosening one of them only lets those through that it **alone** kept
back, so only they count for its judgement. "Alone" is meant per way: when PAPER refused a setup for its market filter only, and
engine 1.0 for its score and its reward/risk, then the market filter kept it back alone, and neither of the engine's two did.

| Conclusion | When |
| --- | --- |
| **Belum cukup data** | Fewer than 100 of them have ended, or in fewer than 12 different weeks |
| **Pertahankan** | Enough have ended, and they did not earn convincingly, or did worse than what the same way let through |
| **Perlu ditinjau** | Enough have ended, they earned after costs with the lower 95% bound of their average above zero, and they did not do worse than what the same way let through |

- The conditions were agreed on 21 December 2026, before there was a result. `VERSION` in `results.py` changes when they do.
- The unit of the 95% bound is the week and not the trade, because coins move together (`decision/records.measure`).
- What the same way let through can only be compared once 30 of them have ended. Until then that condition is shown as not known
  and does not stand in the way.
- "Perlu ditinjau" is a reason to test, not a change. A filter is loosened only after a test on history and the owner's yes.

The market filter of the PAPER modes, for example, is compared with PAPER's own trades. The two filters that stand before or
behind other ways are compared with all they concern: the strategies' own BTC condition with every signal, the Risk Engine with
the live signals.

Reasons that are no filter stand apart, folded away: a coin that is busy, a mode that is switched off, a setup that was noticed
late, a strategy that could not be measured.

### How soon?

The averages appear after 30 finished opportunities, which takes days. A conclusion about a filter takes **at least twelve
weeks**: the tracker started on 25 December 2026, so the first one cannot come before the middle of March 2027. A filter that
rarely stands alone takes longer.

### What it cannot say

- About 30 filters are watched every day. Even if none is too strict, chance alone will sooner or later put one of them on "perlu
  ditinjau". That is why it is a proposal for a test on years that did not choose it.
- The strategies' own BTC condition comes first: without it a setup would still have to pass the other ways, which were not asked.
  The page says so.
- What was refused is followed with the exits and costs of the history test. A real order can be filled worse.
- All of this is one stretch of market. A filter that keeps shorts back in a falling market looks too strict until the market
  turns.

## The figures

| Name on the page | What it is |
| --- | --- |
| Rata-rata hasil | Average result in R, after fees, spread, slippage and funding. 1R is the distance to the stop |
| Menang | Share that ended above zero |
| Profit factor | Total gain divided by total loss |
| Penurunan terdalam | The deepest fall in R when all of them are taken one after the other with the same risk, in the order in which they ended |

All four are left out below 30 finished opportunities; "12 dari 30" stands there instead. Groups: strategy, side and market,
trend, volatility, timeframe, and category. An opportunity from before the categories were switched on has none and is left out
of that last view.

## Size

One query over the tracker's rows, computed in a thread and kept in memory until the tracker or the category step has finished
another cycle, about once an hour. Measured with 73,917 rows, roughly a year of the tracker: 3.4 seconds for the first visit
after a cycle, 0.01 for the next ones, 0.01 for a page of the list.

## Tests

`tests/unit/test_results.py`: every edge of the conclusion (99 and 100 trades, 11 and 12 weeks, an average that is only a little
above zero, worse than what was let through), that a figure never appears below 30, that every reason the tracker and the
categories can give has a name, and that nothing that decides reads the module. `tests/integration/test_opportunities.py` compares
the endpoint with the rows of a real run, `tests/integration/test_categories.py` that the list and the evaluation agree on what
was sent. `apps/web/src/lib/opportunities.test.ts`: the words.

## Rehearsed

On 25 December 2026 with real Binance candles of 10 to 15 August 2025, the whole program running hour by hour as on the server:
387 opportunities, 55 of them signals, 304 ended.

- Every count, average, profit factor and conclusion was calculated a second time by a script of its own from the raw rows, with
  the rule for "became a signal" written again in SQL: no difference, also with the 73,917 rows.
- PAPER trades, states, live signals and messages are those of the run without tracker and categories. The Monday recap has its
  lines about the categories, as in phase 4.
- What the page says about these five days, that the refused ones averaged -0.05R, is a check of the page and no evidence about
  the filters.

## Rollback

There is nothing to undo in the database: this phase has no migration. `migrate.sh --rollback <commit>` back to the commit
before is enough.
