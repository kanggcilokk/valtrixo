import type { CSSProperties } from "react";

import { EDGE, ladder, type LadderInput } from "@/lib/ladder";

const px = (v: number) => v.toLocaleString("en-US", { maximumSignificantDigits: 6 });
const pct = (v: number | null) => (v === null ? "" : `${v > 0 ? "+" : ""}${v.toFixed(1)}%`);
const INK = { stop: "text-down", entry: "text-muted", target: "text-up" };

/** Keeps a label inside the line: the first one starts at its mark, the last one ends there. */
const shift = (at: number) => (at < EDGE ? "0%" : at > 100 - EDGE ? "-100%" : "-50%");
const align = (at: number) => (at < EDGE ? "text-left" : at > 100 - EDGE ? "text-right" : "text-center");

/**
 * The trade as a line: the stop on the left, the targets on the right, and where the price is now. It answers "how
 * close is it" without reading four numbers.
 */
export function Ladder(x: LadderInput) {
  const l = ladder(x);
  if (!l) return null;
  const words = l.rungs.map((r) => `${r.label} ${px(r.price)} ${pct(r.away)}${r.hit ? " tercapai" : ""}`).join(", ");
  return (
    <figure className="num" aria-label={`${words}${l.now ? `. Harga sekarang ${px(l.now.price)}` : ""}`}>
      <div aria-hidden>
        {l.now ? (
          <div className="relative h-6 text-xs">
            <span className={`absolute whitespace-nowrap font-semibold ${align(l.now.at)}`} style={{ left: `${l.now.at}%`, transform: `translateX(${shift(l.now.at)})` }}>
              {px(l.now.price)}
              {l.now.away !== null ? <span className={l.run?.gain ? "text-up" : "text-down"}> {pct(l.now.away)}</span> : null}
            </span>
          </div>
        ) : null}
        <div className="relative h-4">
          <div className="absolute inset-x-0 top-1/2 h-1 -translate-y-1/2 rounded-full bg-rule-strong" />
          {l.run ? (
            <div
              className={`absolute top-1/2 h-1 -translate-y-1/2 rounded-full ${l.run.gain ? "bg-up" : "bg-down"}`}
              style={{ left: `${l.run.from}%`, width: `${l.run.to - l.run.from}%` }}
            />
          ) : null}
          {l.rungs.map((r) => (
            <span
              key={r.label}
              className={`absolute top-1/2 h-4 w-1 -translate-x-1/2 -translate-y-1/2 rounded-[1px] ${r.kind === "stop" ? "bg-down" : r.kind === "entry" ? "bg-muted" : r.hit ? "bg-up" : "border border-up bg-panel"}`}
              style={{ left: `${r.at}%` }}
            />
          ))}
          {l.now ? (
            <span className="absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rotate-45 border-2 border-panel bg-paper" style={{ left: `${l.now.at}%` }} />
          ) : null}
        </div>
        <div className="relative mt-1 h-10 text-xs">
          {l.rungs.map((r) => (
            <span
              key={r.label}
              className={`rung absolute whitespace-nowrap leading-tight ${align(r.at)}`}
              style={
                { "--at": `${r.labelAt}%`, "--shift": shift(r.labelAt), "--at-wide": `${r.labelWide}%`, "--shift-wide": shift(r.labelWide) } as CSSProperties
              }
            >
              <span className={`block ${INK[r.kind]}`}>
                {r.label}
                {r.hit ? " ✓" : ""}
                {r.away !== null ? ` ${pct(r.away)}` : ""}
              </span>
              <span className="block">{px(r.price)}</span>
            </span>
          ))}
        </div>
      </div>
    </figure>
  );
}

/** BTC against its 200-day average: right of the middle the modes may trade, left of it they wait. */
export function MarketGauge({ distance }: { distance: number }) {
  const reach = 40;
  const at = 50 + (Math.max(-reach, Math.min(reach, distance)) / reach) * 50;
  const strong = distance >= 0;
  return (
    <figure className="num" aria-label={`BTC ${pct(distance)} dari rata-rata 200 harinya`}>
      <div aria-hidden>
        <div className="relative h-6 text-xs font-semibold">
          <span className="absolute whitespace-nowrap" style={{ left: `${at}%`, transform: `translateX(${shift(at)})` }}>
            BTC <span className={strong ? "text-up" : "text-down"}>{pct(distance)}</span>
          </span>
        </div>
        <div className="relative flex h-2.5 gap-0.5 overflow-hidden rounded-full">
          <div className="h-full flex-1 bg-down/30" />
          <div className="h-full flex-1 bg-up/30" />
        </div>
        <div className="relative -mt-2.5 h-2.5">
          <span className="absolute top-1/2 h-3.5 w-3.5 -translate-x-1/2 -translate-y-1/2 rotate-45 border-2 border-panel bg-paper" style={{ left: `${at}%` }} />
        </div>
        <div className="mt-1.5 grid grid-cols-3 text-xs text-muted">
          <span>Mode diam</span>
          <span className="text-center">Rata-rata 200 hari</span>
          <span className="text-right">Mode boleh masuk</span>
        </div>
      </div>
    </figure>
  );
}
