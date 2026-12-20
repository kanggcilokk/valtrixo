import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Strategy lab" };

export default function StrategyLabPage() {
  return (
    <PhaseNotice
      title="Strategy lab"
      phase={4}
      summary="Versioned strategy definitions: every signal and backtest records the exact strategy name and version that produced it."
      planned={[
        "Strategy versions with their parameters, stored and never edited in place",
        "Side-by-side results per version from chronological, walk-forward and out-of-sample tests",
        "Guards against overfitting: parameters are chosen on one period and judged on another",
      ]}
    />
  );
}
