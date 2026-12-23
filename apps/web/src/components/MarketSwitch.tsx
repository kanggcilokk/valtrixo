"use client";

export type Market = "spot" | "futures";

/** Spot and futures are separate markets with separate data; pages show one at a time. */
export function MarketSwitch({ value, onChange }: { value: Market; onChange: (m: Market) => void }) {
  return (
    <div role="radiogroup" aria-label="Market" className="flex border border-rule-strong">
      {(["spot", "futures"] as const).map((m) => (
        <button
          key={m}
          type="button"
          role="radio"
          aria-checked={value === m}
          onClick={() => onChange(m)}
          className={`px-3 py-1.5 ${value === m ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
        >
          {m === "spot" ? "Spot" : "Futures"}
        </button>
      ))}
    </div>
  );
}
