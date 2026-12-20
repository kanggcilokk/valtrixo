import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Trading journal" };

export default function JournalPage() {
  return (
    <PhaseNotice
      title="Trading journal"
      phase={3}
      summary="A record of the trades you place yourself on the exchange, linked to the signal and strategy that prompted them."
      planned={[
        "Entry and exit time, price and position size",
        "Fees and realised profit or loss",
        "Notes and strategy attribution",
        "Paper trades kept apart from real ones",
      ]}
    />
  );
}
