import type { Metadata } from "next";

import { StrategyLabView } from "./strategy-lab-view";

export const metadata: Metadata = { title: "Strategi" };

export default function StrategyLabPage() {
  return <StrategyLabView />;
}
