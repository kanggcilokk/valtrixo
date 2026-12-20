import type { Metadata } from "next";
import { Suspense } from "react";

import { Loading } from "@/components/States";

import { BacktestingView } from "./backtesting-view";

export const metadata: Metadata = { title: "Backtesting" };

export default function BacktestingPage() {
  return (
    <Suspense fallback={<Loading label="Loading backtests" />}>
      <BacktestingView />
    </Suspense>
  );
}
