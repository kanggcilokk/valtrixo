# Risk management and journal

**Status: implemented (phase 2; futures sizing with leverage since the futures update).** Code:
`services/engine/valtrixo/risk/sizing.py` (Spot), `risk/futures.py` (USDT-M futures) and `risk/journal.py`
(pure Decimal functions), endpoints in `api/routes_trading.py`, pages at `/risk` and `/journal`.
Every formula below has unit tests with hand-worked expected values (`tests/unit/test_risk_sizing.py`,
`tests/unit/test_risk_journal.py`).

Limits are yours: the server stores exactly what you save and never changes them. A trade that breaks a limit
is reported as **blocked** with the reasons; it is never resized past a limit without saying so.

## Settings

Stored in `risk_settings` (one active profile), edited under Pengaturan › Modal & risiko or with
`PUT /api/settings/risk`.

| Setting | Default | Notes |
| --- | --- | --- |
| Trading capital | 0 | Must be set before the calculator works |
| Risk per trade | 1% | |
| Maximum open positions | 3 | Counts open live journal trades |
| Daily loss limit | 3% | Realised loss since 00:00 UTC, live trades only |
| Minimum risk/reward | 2 (1:2) | Checked against TP1, after costs |
| Maximum portfolio exposure | 50% | Entry value of open live trades ÷ capital |
| Consecutive-loss warning | 3 | Warning only |
| Fee per side | 0.1% | Set it to your Binance fee tier |
| Slippage per fill | 5 bps | An assumption; adjust once you have real fills |
| Futures: maximum leverage | 3x | The leverage recommendation never goes above it |
| Futures taker fee | 0.05% | Binance regular user, market orders and stops |
| Futures maker fee | 0.02% | Binance regular user, take-profit limit orders |
| Futures maintenance margin | 1% | Used for the approximate liquidation price; raise it for small coins |

## Position sizing (long spot only)

```
c              = fee + slippage + half the spread            (per fill, as fractions)
risk budget    = capital × risk %
loss per unit  = entry × (1 + c) − stop × (1 − c)
quantity       = risk budget ÷ loss per unit, rounded DOWN to LOT_SIZE.stepSize
reward per unit = target × (1 − c) − entry × (1 + c)
R:R            = reward per unit ÷ loss per unit
```
The spread comes from the latest scan for that symbol unless you pass `spread_bps`.

Then, in order:
1. **Exposure cap:** if `quantity × entry` exceeds `capital × max exposure − open exposure`, the quantity is
   reduced to fit and the plan says so (`caps_applied`, plus a warning that the trade now risks less than
   planned). With no room left, the plan is blocked.
2. **Blocked when:** open positions ≥ maximum; today's realised loss ≥ the daily limit; the quantity rounds to
   zero; the quantity is below `minQty`; the order value is below `minNotional`; R:R to TP1 is below the minimum.
3. **Warnings:** the trade's loss would push today past the daily limit; no take-profit given; a price is not
   a multiple of the tick size; the losing streak has reached the warning threshold.

Validation errors (HTTP 400): capital not set, stop at or above entry, a target at or below entry, targets not
in ascending order.

### Worked example (unit and integration tested)

Capital 10,000 USDT, risk 1%, entry 100, stop 95, TP1 115, fee 0.1%, slippage 5 bps, no spread, step 0.01.

| Step | Value |
| --- | --- |
| c | 0.001 + 0.0005 = 0.0015 |
| Loss per unit | 100 × 1.0015 − 95 × 0.9985 = 100.15 − 94.8575 = **5.2925** |
| Quantity | 100 ÷ 5.2925 = 18.8946… → **18.89** |
| Loss if stopped | 18.89 × 5.2925 = **99.98 USDT** (1.00% of capital) |
| Reward per unit at TP1 | 115 × 0.9985 − 100.15 = 14.6775 |
| R:R to TP1 | 14.6775 ÷ 5.2925 = **2.77** |

Without costs the same trade would be 20 units at 1:3.00. With a 2 bps spread, c = 0.0016 and the size drops to
18.82. The gap between nominal and after-cost R:R is the reason costs are always included: in the dashboard test,
entry 540 / stop 525 / TP1 575 looks like 1:2.33 but is 1:1.98 after costs and was correctly blocked.

## Futures sizing and the leverage recommendation (`risk/futures.py`)

Futures positions can be long or short. The loss at the stop is set by the risk per trade exactly as in Spot;
leverage only decides how much margin the (isolated) position locks.

```
s               = +1 long, -1 short;  c = taker fee + slippage + half the spread
loss per unit   = |entry − stop| + c × (entry + stop)
quantity        = risk budget ÷ loss per unit, rounded DOWN to the contract's step size
margin budget   = capital ÷ maximum open positions, never more than the margin still free
leverage        = smallest whole number with quantity × entry ≤ margin budget × leverage
safe leverage   = floor(1 ÷ (2 × stop distance + maintenance margin))
liquidation ≈   entry × (1 − s × (1 ÷ leverage − maintenance margin))
reward per unit = s × (target − entry) − c × entry − maker fee × target
```
The recommendation is capped by your maximum and by the safe leverage, so the estimated liquidation price is at
least twice as far from the entry as the stop. When the position needs more than the cap, its size is reduced
and the plan says the trade now risks less than planned. Example: capital 1,000 USDT, 1% risk, long at 100 with
the stop at 98: 4.508 units (451 USDT), margin budget 333 USDT, **2x**, margin 225 USDT, liquidation ≈ 51. The
liquidation estimate ignores Binance's margin tiers and fees; the stop always comes first by design. Funding
at the current rate is shown per 8 hours, with a warning when it is large compared with the risk.

## Journal

`trading_journal` rows are your own trades, entered on the Trading journal page (or prefilled from the
calculator). Live and paper trades are kept apart; paper trades never affect live risk numbers.

```
realized P/L  = s × (exit − entry) × quantity − fees − funding      (s = +1 long, −1 short)
initial risk  = |entry − stop| × quantity          (only when the stop is on the losing side of the entry)
R multiple    = realized P/L ÷ initial risk
win rate      = winning trades ÷ closed trades
profit factor = gross profit ÷ |gross loss|          (none when there are no losses)
expectancy    = net P/L ÷ closed trades; average R over trades that have a stop
loss streak   = consecutive losing trades counted back from the most recent close
```
Database checks enforce: positive price and quantity, stop below the entry for a long and above it for a
short, shorts only on futures, leverage only on futures (1–125), exit price and time recorded together, exit not
before entry, fees not negative. Exposure for the limits counts the entry value of Spot trades and the margin
(entry value ÷ leverage) of futures trades.

## Risk status and alerts (`GET /api/risk/status`)

Open positions, exposure, today's realised P/L (UTC), share of the daily loss limit used, losing streak, and
alerts for: capital not set; daily loss limit reached (danger) or at least 50% used; maximum positions reached;
exposure at or above the limit; losing streak at the warning threshold; open trades with no stop recorded.

## Risk Engine (`risk/limits.py`, `risk/engine.py`)

Stands between a **live** signal and its Telegram message (`RISK_ENGINE_ENABLED`, default `false`). A signal that no
longer fits the limits is held back: it is made, written down, followed to its end and measured exactly as without the
Risk Engine, but the owner is not told to enter. It places no orders, changes no strategy, and never looks at PAPER.

Live signals are the rows of `signals`: those of the strategies switched on under Riset › Strategi, and those of decision
engine 1.0. The PAPER trades of the modes (`mode_trades`) and their messages do not pass through it.

### What it counts

| Rule (`code`) | Definition |
| --- | --- |
| Risk of a position | What it loses when it is closed at its stop, after costs: quantity × (distance to the stop + fees and slippage of both fills). When the price is already past the stop, the loss at that price. Never below zero |
| 3% per direction (`direction_limit`) | All LONG together, Spot included, may lose at most `RISK_DIRECTION_LIMIT_PCT` (3%) of the trading capital, and all SHORT together the same. The two are counted **apart**: a LONG takes nothing of what SHORT may lose, and neither cancels the other out. Both full means 6% at worst. The signal's own risk is added first; exactly 3% still passes |
| Journal | Open live trades, with the stop in the journal |
| No stop (`stop_missing`) | An open journal trade without a stop: signals in its direction are held back until the stop is filled in |
| Portfolio, short term | A coin with the purpose "jangka pendek" counts as LONG: quantity × (average price − **invalidation price**) and the cost of the sale. Without an invalidation price it gives a **warning** and is not counted in the 3%. A coin without a purpose is treated as short term, with a warning |
| Portfolio, long term | "Jangka panjang" and "simpan" are written down as exposure and shown apart. They take nothing of any limit. What was bought for a short-term signal and is still held counts as short term, also in such a coin |
| Daily loss (`daily_loss`) | The realized P/L of live journal trades **closed since 00:00 UTC (07:00 WIB)**, after fees and funding: the same figure as on the journal page. At the daily loss limit from the settings every live signal is held back until the next 00:00 UTC. Trades that are closed at a profit the same day make up for losses |
| Open positions and unrealized P/L | **Not** part of the daily loss. When closing the losing positions now would reach the limit, that is a warning. Portfolio sales are not journal trades and do not count |
| Exposure (`exposure`) | Margin of futures and entry value of Spot in the journal, plus the current value of short-term coins. At the maximum from the settings nothing new passes. Below it, a suggested size that no longer fits is a warning with the room that is left |
| Signals just sent | Use up their direction's 3% for the 4 hours in which they may be entered, or until they are recorded (journal: by the signal, or the same pair, market and side; Spot: also a BUY in the Portfolio). Otherwise five LONG signals of one candle would all pass. They are no exposure |
| Cannot be checked (`capital_missing`, `size_unknown`, `error`) | No trading capital, no size for the signal, or an error in the Risk Engine: held back. A limit that cannot be checked has not been kept |

Spot that is in both the journal and the short-term part of the Portfolio counts once, from the Portfolio, with a warning.
Next to a long-term coin, a Spot trade in the journal is a position of its own. Of several signals in
one candle, Spot comes before futures and the most traded pair first; the decision engine's own come after those, best
score first. The maximum number of open positions and the minimum risk/reward are not rules of the Risk Engine: the
message says when a signal breaks them, as before.

### What happens to a held signal

- No entry message, no messages about its targets, stop, end or forecast, and no AI second opinion is asked for.
- The row in `signals`, its events, its paper trade and its result are the same as without the Risk Engine.
- Every reason is kept in `signals.sizing` under `risk_engine` (`held`, `reasons` with `code` and `text`, `warnings`, the
  risk before and after in percent, `version`). The table and its columns did not change.
- It shows as "Ditahan" with the reasons on Sinyal and under Pengaturan › Modal & risiko, and the page for a pair says WAIT.
- In the opportunity tracker it stays an issued signal, with `held` and the codes in its reference.

A signal that passes says so in its message ("Total risiko LONG jadi 2% modal, batasnya 3%"), with up to three warnings.
Held and passed signals are compared under Pengaturan › Modal & risiko once each has 30 finished ones.

### Switching it on and off

```bash
bash /root/valtrixo/deploy/vps/risk-engine.sh status    # the switch, what it sees now, what it held back
bash /root/valtrixo/deploy/vps/risk-engine.sh on        # restarts the worker and the API
bash /root/valtrixo/deploy/vps/risk-engine.sh off
```

`status` and the dashboard work while it is off: they show what would be held back. Off, no signal gets a verdict and
every message is what it was before. Signals that were held back earlier stay silent to their end.

There is no migration. Rollback: `risk-engine.sh off`, or go back to the commit before; older code ignores the extra key.

Tests: `tests/unit/test_risk_limits.py` (the rules), `tests/integration/test_risk_engine.py` (signals, messages, and every
PAPER mode with the Risk Engine off and on).

## Not yet included

Partial take-profits, break-even stops and trailing stops are part of the exit plans since phase 3 and are
modelled in the backtester (BACKTESTING_METHODOLOGY.md), but the calculator and journal still record a single
take-profit per trade. The AI analyst sizes its suggestions with the same calculator (AI_ANALYST.md).
