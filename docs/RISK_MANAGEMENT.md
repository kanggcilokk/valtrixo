# Risk management (Phase 3 design)

**Status: designed, not implemented.** The `risk_settings` table and its default profile exist; the calculator,
endpoints and dashboard page arrive in Phase 3. Limits are always configurable and never silently overridden.

## Defaults for testing (seeded by migration 0001)

| Setting | Default |
| --- | --- |
| Risk per trade | 1% of trading capital |
| Maximum simultaneous positions | 3 |
| Daily loss limit | 3% |
| Minimum risk/reward | 1:2 |
| Maximum portfolio exposure | 50% |
| Consecutive-loss warning | after 3 |
| Fee rate | 0.1% per side (adjust to your Binance fee tier) |
| Slippage | 5 bps per fill (an assumption; measure and adjust) |

## Position sizing

```
Risk amount   = Trading capital × Risk %
Position size = Risk amount ÷ |Entry − Stop|
```
then, in order:
1. include costs: the effective loss per unit is `|entry − stop| + entry × (fee + slippage) + stop × (fee + slippage)`
   plus half the spread on entry and exit;
2. round the quantity **down** to the symbol's `LOT_SIZE.stepSize`;
3. reject if quantity < `minQty` or notional < `minNotional` (`NOTIONAL` filter);
4. cap by maximum portfolio exposure and remaining position slots; report which cap applied.

Prices are rounded to `PRICE_FILTER.tickSize` (entry down for buys, stops down, targets down). All arithmetic uses
`Decimal`.

### Worked example (will be a unit test)

Capital 10,000 USDT, risk 1%, entry 100.00, stop 95.00, fee 0.1%, slippage 0.05%, spread ignored, step size 0.01.
- Risk amount = 100.00 USDT.
- Effective loss per unit = 5.00 + 100 × 0.0015 + 95 × 0.0015 = 5.2925.
- Raw size = 100 ÷ 5.2925 = 18.894…; rounded down to 18.89 units (notional 1,889 USDT, 18.9% exposure).
- Without costs the size would be 20.00 units. The difference is exactly why costs are included.

## Stops and targets

- **ATR stop:** entry − k × ATR14 (k configurable, default 1.5).
- **Swing stop:** below the last confirmed swing low minus a buffer (in ticks or a fraction of ATR).
- **Support/resistance invalidation:** a close below the level that defines the setup.
- **Partial take profit:** fractions per TP level (for example 40 / 30 / 30%); the remainder after TP1 may trail.
- **Trailing stop:** moves only in the trade's favour, by ATR multiple or below each new confirmed swing low.

## Portfolio checks (all must pass for a BUY to be actionable)

open positions < max; exposure after the trade ≤ max exposure; today's realised + open loss < daily loss limit;
R:R after costs ≥ minimum. Three consecutive losses raise a warning but never block silently.

## Tests

Every formula above gets unit tests with expected values, including rounding at step and tick boundaries,
min-notional rejection, exposure caps and the cost-adjusted example.
