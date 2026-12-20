import type { Metadata } from "next";

import { PhaseNotice } from "@/components/PhaseNotice";

export const metadata: Metadata = { title: "Backtesting" };

export default function BacktestingPage() {
  return (
    <PhaseNotice
      title="Backtesting"
      phase={4}
      summary="Historical tests that replay closed candles in order, with fees, slippage and spread charged on every fill. No result is shown until a test has actually run."
      planned={[
        "Strategy, asset, date range, timeframe and trading-cost settings",
        "Total trades, win rate, gross profit and loss, net P/L, profit factor and expectancy",
        "Maximum drawdown, average R, Sharpe ratio, average holding time and the cost of fees and slippage",
        "Equity curve, drawdown chart and the full trade list",
        "No look-ahead: a decision only sees candles that had closed at that moment",
      ]}
    />
  );
}
