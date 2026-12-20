import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Trading signals" };

export default function SignalsPage() {
  return (
    <PhaseNotice
      title="Trading signals"
      phase={2}
      summary="Explainable BUY, SELL and WAIT signals built only from closed candles that pass the data-integrity checks shown on the overview."
      planned={[
        "Direction, score out of 100 and its breakdown (trend, structure, momentum, volume, entry, risk/reward)",
        "Entry zone, stop loss, three take-profit levels and the risk/reward ratio",
        "A plain-language explanation and the conditions that would invalidate the setup",
        "Full status history: candidate, active, triggered, take-profit levels, completed, stopped or expired",
        "SELL means reducing or exiting a spot holding, never opening a short",
        "A score ranks setups; it is not a probability of winning",
      ]}
    />
  );
}
