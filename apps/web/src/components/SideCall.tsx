import { sideChance, sideText } from "@/lib/forecast";
import type { SideCall } from "@/lib/types";

/** The likelier side in its own colour once proven, plain until then. */
export function SideWord({ s, short = false }: { s: SideCall; short?: boolean }) {
  return <span className={s.proven ? (s.lean === "up" ? "text-up" : "text-down") : ""}>{sideText(s, short)}</span>;
}

/** Both chances side by side: down on the left, up on the right, the likelier one coloured. */
export function SideBar({ s }: { s: SideCall }) {
  const down = 100 - s.chance_up_pct;
  const colour = s.lean === "up" ? "var(--color-up)" : "var(--color-down)";
  return (
    <div className={`flex h-1.5 gap-0.5 ${s.proven ? "" : "opacity-60"}`} role="img" aria-label={`Turun ${Math.round(down)}%, naik ${Math.round(s.chance_up_pct)}%`}>
      <span className="rounded-l-sm" style={{ width: `${down}%`, background: s.lean === "down" ? colour : "var(--color-rule-strong)" }} />
      <span className="flex-1 rounded-r-sm" style={{ background: s.lean === "up" ? colour : "var(--color-rule-strong)" }} />
    </div>
  );
}

/** How often answers of this strength were right on data the model had not seen. */
export function SideRecord({ s }: { s: SideCall }) {
  if (s.right_pct == null) return <>belum cukup diuji</>;
  return (
    <span title={`Tebakan sekuat ${Math.round(sideChance(s))}% di data uji`}>
      benar {Math.round(s.right_pct)} dari 100 di data uji
    </span>
  );
}
