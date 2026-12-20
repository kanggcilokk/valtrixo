"use client";

import Link from "next/link";

import { utcTime } from "@/lib/format";
import type { Ticker, Timeframe, TimeframeStatus } from "@/lib/types";

const CELL: Record<TimeframeStatus | "none", string> = {
  ok: "bg-up/80",
  stale: "bg-brass",
  missing: "bg-down",
  none: "bg-rule",
};

const LABEL: Record<TimeframeStatus | "none", string> = {
  ok: "current",
  stale: "stale",
  missing: "missing",
  none: "not tracked",
};

/**
 * Every universe asset against every timeframe: is the newest stored closed candle as recent as it
 * should be? This is the precondition for any signal, so it sits at the top of the overview.
 */
export function IntegrityMatrix({ tickers, timeframes }: { tickers: Ticker[]; timeframes: Timeframe[] }) {
  const counts = { ok: 0, stale: 0, missing: 0, none: 0 };
  for (const t of tickers) {
    for (const tf of timeframes) counts[t.timeframe_health[tf]?.status ?? "none"] += 1;
  }

  return (
    <section aria-labelledby="integrity-heading">
      <div className="flex flex-wrap items-baseline justify-between gap-3 border-b border-rule pb-2">
        <h2 id="integrity-heading" className="heading">
          Data integrity
        </h2>
        <p className="num text-muted">
          {counts.ok} current, {counts.stale} stale, {counts.missing} missing across {tickers.length} assets and{" "}
          {timeframes.length} timeframes
        </p>
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-muted" aria-hidden>
        <span className="dense">Columns: {timeframes.join("  ")}</span>
        {(["ok", "stale", "missing"] as const).map((k) => (
          <span key={k} className="flex items-center gap-1.5">
            <span className={`inline-block h-2.5 w-2.5 ${CELL[k]}`} />
            {LABEL[k]}
          </span>
        ))}
        <span className="flex items-center gap-1.5">
          <span className="inline-block h-2.5 w-2.5 bg-up/80 opacity-60" />
          forming candle incomplete
        </span>
      </div>

      <ul className="mt-4 grid grid-cols-[repeat(auto-fill,minmax(9.5rem,1fr))] gap-x-8 gap-y-1">
        {tickers.map((t) => (
          <li key={t.symbol}>
            <Link
              href={`/analysis?symbol=${t.symbol}`}
              className="group flex items-center gap-2 py-0.5"
              aria-label={`${t.symbol}: ${timeframes.map((tf) => `${tf} ${LABEL[t.timeframe_health[tf]?.status ?? "none"]}`).join(", ")}`}
            >
              <span className="dense w-14 shrink-0 truncate text-muted group-hover:text-paper">
                {t.symbol.replace(/USDT$/, "")}
              </span>
              <span className="flex gap-[3px]">
                {timeframes.map((tf) => {
                  const h = t.timeframe_health[tf];
                  const st = h?.status ?? "none";
                  return (
                    <span
                      key={tf}
                      title={`${t.symbol} ${tf}: ${LABEL[st]}${h?.last_closed_open_time ? `, last closed candle opened ${utcTime(h.last_closed_open_time)}` : ""}${h?.forming_partial ? ", forming candle incomplete" : ""}`}
                      className={`block h-3 w-[9px] ${CELL[st]} ${h?.forming_partial ? "opacity-60" : ""}`}
                    />
                  );
                })}
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}
