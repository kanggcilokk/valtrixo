import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Risk management" };

export default function RiskPage() {
  return (
    <PhaseNotice
      title="Risk management"
      phase={3}
      summary="Position sizing from your capital and risk per trade, with limits that every signal must pass before it is shown as actionable."
      planned={[
        "Position size = capital × risk % ÷ |entry − stop|, rounded to the exchange's lot size and minimum order value",
        "Defaults for testing: 1% risk per trade, 3 open positions, 3% daily loss limit, 1:2 minimum risk/reward, 50% maximum exposure",
        "A warning after 3 consecutive losses",
        "Fees, slippage and spread included in every calculation",
        "Limits are yours to change and are never silently overridden",
      ]}
    />
  );
}
