# Risk management and journal

**Status: implemented (phase 2).** Code: `services/engine/valtrixo/risk/sizing.py` and `risk/journal.py`
(pure Decimal functions), endpoints in `api/routes_trading.py`, pages at `/risk` and `/journal`.
Every formula below has unit tests with hand-worked expected values (`tests/unit/test_risk_sizing.py`,
`tests/unit/test_risk_journal.py`).

Limits are yours: the server stores exactly what you save and never changes them. A trade that breaks a limit
is reported as **blocked** with the reasons; it is never resized past a limit without saying so.

## Settings

Stored in `risk_settings` (one active profile), edited on the Risk management page or with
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

## Journal

`trading_journal` rows are your own trades, entered on the Trading journal page (or prefilled from the
calculator). Live and paper trades are kept apart; paper trades never affect live risk numbers.

```
realized P/L  = (exit − entry) × quantity − fees
initial risk  = (entry − stop) × quantity           (only when a stop below the entry is recorded)
R multiple    = realized P/L ÷ initial risk
win rate      = winning trades ÷ closed trades
profit factor = gross profit ÷ |gross loss|          (none when there are no losses)
expectancy    = net P/L ÷ closed trades; average R over trades that have a stop
loss streak   = consecutive losing trades counted back from the most recent close
```
Database checks enforce: positive price and quantity, stop below entry, exit price and time recorded together,
exit not before entry, fees not negative.

## Risk status and alerts (`GET /api/risk/status`)

Open positions, exposure, today's realised P/L (UTC), share of the daily loss limit used, losing streak, and
alerts for: capital not set; daily loss limit reached (danger) or at least 50% used; maximum positions reached;
exposure at or above the limit; losing streak at the warning threshold; open trades with no stop recorded.

## Not yet included

Partial take-profits, break-even stops and trailing stops are part of the exit plans since phase 3 and are
modelled in the backtester (BACKTESTING_METHODOLOGY.md), but the calculator and journal still record a single
take-profit per trade. The AI analyst sizes its suggestions with the same calculator (AI_ANALYST.md).
