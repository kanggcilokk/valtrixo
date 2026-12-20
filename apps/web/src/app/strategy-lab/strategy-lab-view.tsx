"use client";

import Link from "next/link";

import { PageHeader } from "@/components/PageHeader";
import { ErrorNote, Loading } from "@/components/States";
import type { StrategiesResponse } from "@/lib/types";
import { useApi } from "@/lib/useApi";

const PRESET_NOTES: Record<string, string> = {
  quick: "Small, frequent profits. Tight stop, everything closed within two days.",
  standard: "First target equal to the risk, second at twice the risk, the rest trails.",
  patient: "Wider stop with a smaller position, so a dip has room to recover. Held up to a week.",
  atr: "Stop at twice the average candle range, so it adapts to how wild the pair is. Targets at 1R and 2R.",
  structure: "Stop just below the low of the setup itself; if that low breaks, the idea is wrong.",
  reversion: "For bounces: quick exits at 1R and 2R, closed within a day.",
};
const TF_WORDS: Record<string, string> = { "15m": "15-minute", "1h": "1-hour" };

export function StrategyLabView() {
  const meta = useApi<StrategiesResponse>("strategies");
  return (
    <div className="max-w-5xl space-y-12">
      <PageHeader title="Strategy lab">
        <span>The rules behind every signal, in plain words.</span>
      </PageHeader>
      {meta.error ? <ErrorNote message={meta.error} /> : null}
      {meta.loading && !meta.data ? <Loading /> : null}
      {meta.data ? (
        <>
          <section aria-labelledby="how-heading" className="max-w-prose space-y-3">
            <h2 id="how-heading" className="heading border-b border-rule pb-2">
              How a trade is found
            </h2>
            <p>
              Each strategy reads four timeframes. The daily and 4-hour charts decide whether the pair is in an
              uptrend at all, the 1-hour chart confirms it, and the 15-minute chart times the entry. Bitcoin&apos;s
              4-hour trend acts as a market filter: no new longs while BTC is falling. Only closed candles are used,
              and a higher-timeframe candle counts only after it has closed.
            </p>
            <p className="text-muted">
              A signal appears when every rule below is true on a closed candle of the strategy&apos;s entry
              timeframe; the trade starts at the open of the next 15-minute candle. Changing a rule or a number
              creates a new version, so old backtests stay comparable.
            </p>
          </section>

          {meta.data.strategies.map((s) => (
            <section key={s.key} aria-labelledby={`s-${s.key}`} className="space-y-3">
              <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-rule pb-2">
                <h2 id={`s-${s.key}`} className="heading">
                  {s.name} <span className="text-muted">v{s.version}</span>
                </h2>
                <Link href={`/backtesting?strategy=${s.key}`} className="underline decoration-faint underline-offset-4 hover:decoration-paper">
                  Backtest this strategy
                </Link>
              </div>
              <p className="max-w-prose">{s.description}</p>
              <p className="text-muted">
                {s.side === "short" ? <span className="text-down">Short, USDT-M futures only · </span> : null}
                Entries on the {TF_WORDS[s.entry_timeframe] ?? s.entry_timeframe} chart · default exit plan:{" "}
                <span className="capitalize">{s.default_preset}</span>{" "}
                ({meta.data?.preset_labels?.[s.default_preset]})
              </p>
              <ol className="list-decimal space-y-1 pl-6">
                {s.rules.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ol>
            </section>
          ))}

          <section aria-labelledby="exit-heading" className="space-y-3">
            <h2 id="exit-heading" className="heading border-b border-rule pb-2">
              Exit plans
            </h2>
            <p className="max-w-prose text-muted">
              A stop is a fixed percentage, a multiple of the average candle range (ATR), or the low of the setup.
              Targets are percentages or multiples of the risk (R: 1R is the distance from entry to stop). Position
              size follows from your risk per trade, so a wider stop means a smaller position, not a bigger loss.
              After the first target fills, the stop moves to the entry price. Which plan works best is a question
              for the backtester: walk-forward testing picks it on past data and checks it on the period after.
            </p>
            <div className="overflow-x-auto">
              <table className="grid-table">
                <thead>
                  <tr>
                    <th>Preset</th>
                    <th>Plan</th>
                    <th>Meant for</th>
                  </tr>
                </thead>
                <tbody className="num">
                  {Object.keys(meta.data.presets).map((k) => (
                    <tr key={k}>
                      <td className="capitalize">{k}</td>
                      <td>{meta.data?.preset_labels?.[k] ?? ""}</td>
                      <td className="whitespace-normal text-muted">{PRESET_NOTES[k] ?? ""}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      ) : null}
    </div>
  );
}
