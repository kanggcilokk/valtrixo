import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Trading signals" };

export default function SignalsPage() {
  return (
    <PhaseNotice
      title="Trading signals"
      phase={4}
      summary="Explainable BUY, SELL and WAIT signals from a strategy that has passed backtesting, built only from closed candles that pass the data-integrity checks. They start in paper trading, with a Telegram alert when a setup qualifies."
      planned={[
        "Swing timeframes: 1D and 4H for direction, 1H for entries",
        "Direction, score out of 100 and its breakdown (trend, structure, momentum, volume, entry, risk/reward)",
        "Position size from your risk limits, ready to place by hand",
        "Entry zone, stop loss, three take-profit levels and the risk/reward ratio",
        "A plain-language explanation and the conditions that would invalidate the setup",
        "Full status history: candidate, active, triggered, take-profit levels, completed, stopped or expired",
        "SELL means reducing or exiting a spot holding, never opening a short",
        "A score ranks setups; it is not a probability of winning",
      ]}
    />
  );
}
