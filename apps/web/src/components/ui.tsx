"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useId, useState, type ReactNode } from "react";

import { DECISION_LABEL } from "@/lib/decisions";
import type { DecisionWord } from "@/lib/types";

/* ------------------------------------------------------------------------------------------- sheets */
/**
 * What belongs together, on one sheet. ``help`` is for what is worth reading once: it stays folded behind
 * "Penjelasan" so the sheet itself only shows what changes.
 */
export function Panel({
  title,
  aside,
  help,
  flush = false,
  rows = false,
  children,
  className = "",
}: {
  title?: ReactNode;
  aside?: ReactNode;
  help?: ReactNode;
  /** The content brings its own padding: a table. */
  flush?: boolean;
  /** The children are rows with a rule between them. */
  rows?: boolean;
  children: ReactNode;
  className?: string;
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <section aria-labelledby={title ? id : undefined} className={`panel ${className}`}>
      {title ? (
        <div className="panel-head">
          <h2 id={id} className="heading">
            {title}
          </h2>
          {aside || help ? (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
              {aside}
              {help ? (
                <button
                  type="button"
                  aria-expanded={open}
                  aria-controls={`${id}-help`}
                  onClick={() => setOpen((x) => !x)}
                  className="flex items-center gap-1.5 text-xs text-muted hover:text-paper"
                >
                  <span aria-hidden className="grid h-4.5 w-4.5 place-items-center rounded-full border border-rule-strong text-[0.7rem] font-semibold leading-none">
                    ?
                  </span>
                  {open ? "Tutup" : "Penjelasan"}
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}
      {help && open ? (
        <div id={`${id}-help`} className="space-y-2 border-b border-rule px-4 py-3 text-muted md:px-5 [&>*]:max-w-3xl">
          {help}
        </div>
      ) : null}
      {flush ? children : <div className={rows ? "panel-rows" : "panel-body space-y-4"}>{children}</div>}
    </section>
  );
}

/** Folded away until asked for. */
export function More({ label, children, open = false }: { label: string; children: ReactNode; open?: boolean }) {
  return (
    <details open={open}>
      <summary className="inline-flex cursor-pointer list-none items-center gap-2 rounded-sm border border-rule-strong px-3 py-1.5 font-medium text-muted hover:border-muted hover:text-paper [&::-webkit-details-marker]:hidden">
        <svg aria-hidden width="10" height="10" viewBox="0 0 10 10" className="transition-transform [details[open]>summary>&]:rotate-90">
          <path d="M3 1l4 4-4 4" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
        {label}
      </summary>
      <div className="mt-4 space-y-4">{children}</div>
    </details>
  );
}

/* ------------------------------------------------------------------------------------------ figures */
export function Figures({ children, className = "" }: { children: ReactNode; className?: string }) {
  return <dl className={`figures ${className}`}>{children}</dl>;
}

export function Figure({ name, value, note, tone = "" }: { name: ReactNode; value: ReactNode; note?: ReactNode; tone?: string }) {
  return (
    <div>
      <dt className="text-xs text-muted">{name}</dt>
      <dd className={`num text-md font-medium ${tone}`}>{value}</dd>
      {note ? <dd className="num text-xs text-faint">{note}</dd> : null}
    </div>
  );
}

/** Colour of a gain or a loss; what rounds to nothing stays neutral. */
export function gainTone(v: number | null | undefined, zero = 0.005): string {
  return v == null || Math.abs(v) < zero ? "" : v > 0 ? "text-up" : "text-down";
}

/* --------------------------------------------------------------------------------------------- chips */
export type Tone = "up" | "down" | "brass" | "plain";
const CHIP: Record<Tone, string> = {
  up: "bg-up/15 text-up",
  down: "bg-down/15 text-down",
  brass: "bg-brass/15 text-brass",
  plain: "bg-rule text-paper",
};

export function Chip({ tone = "plain", children, title }: { tone?: Tone; children: ReactNode; title?: string }) {
  return (
    <span title={title} className={`inline-block whitespace-nowrap rounded-sm px-2 py-0.5 text-xs font-semibold ${CHIP[tone]}`}>
      {children}
    </span>
  );
}

export function PaperChip() {
  return (
    <span title="Uji coba tanpa uang asli" className="inline-block whitespace-nowrap rounded-sm border border-dashed border-brass px-2 py-0.5 text-xs font-semibold text-brass">
      PAPER
    </span>
  );
}

const DECISION_TONE: Record<DecisionWord, Tone> = {
  BUY: "up",
  LONG: "up",
  SHORT: "down",
  WAIT: "plain",
  HOLD: "plain",
  HOLD_LONG: "plain",
  HOLD_SHORT: "plain",
  PARTIAL_SELL: "brass",
  FULL_SELL: "down",
  CLOSE_LONG: "down",
  CLOSE_SHORT: "down",
};

export function DecisionChip({ d }: { d: DecisionWord }) {
  return <Chip tone={DECISION_TONE[d]}>{DECISION_LABEL[d]}</Chip>;
}

/** Met, not met, or not known yet: a sign and never only a colour. */
export function Mark({ met }: { met: boolean | null }) {
  const [path, cls, word] =
    met === true
      ? ["M3 8.5l3.2 3.2L13 4.8", "bg-up/15 text-up", "Terpenuhi"]
      : met === false
        ? ["M4.5 4.5l7 7M11.5 4.5l-7 7", "bg-down/15 text-down", "Belum terpenuhi"]
        : ["M4 8h8", "bg-raised text-faint", "Belum bisa dinilai"];
  return (
    <span role="img" aria-label={word} className={`grid h-5 w-5 shrink-0 place-items-center rounded-full ${cls}`}>
      <svg aria-hidden width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
        <path d={path} />
      </svg>
    </span>
  );
}

/* ------------------------------------------------------------------------------------------- notices */
/** Something to know before reading on. */
export function Notice({ tone = "brass", children }: { tone?: "brass" | "down" | "plain"; children: ReactNode }) {
  const cls = { brass: "border-brass/50 bg-brass/10", down: "border-down/50 bg-down/10", plain: "border-rule bg-panel" }[tone];
  return <div className={`rounded-md border px-4 py-3 [&>*]:max-w-3xl ${cls}`}>{children}</div>;
}

/* -------------------------------------------------------------------------------------------- links */
/** A link that is a step to take, not a word in a sentence. */
export function ActionLink({ href, children, primary = false }: { href: string; children: ReactNode; primary?: boolean }) {
  const cls = primary ? "bg-paper text-ground hover:bg-white" : "border border-rule-strong text-paper hover:border-paper";
  return (
    <Link href={href} className={`inline-flex min-h-9 items-center rounded-sm px-3 py-1.5 font-medium ${cls}`}>
      {children}
    </Link>
  );
}

export const inlineLink = "text-paper underline decoration-faint underline-offset-4 hover:decoration-paper";

/* --------------------------------------------------------------------------------------------- tabs */
/** One of a few views or filters. */
export function Segments<T extends string>({
  label,
  options,
  value,
  onChange,
}: {
  label: string;
  options: readonly (readonly [T, string])[];
  value: T;
  onChange: (v: T) => void;
}) {
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex rounded-sm border border-rule-strong bg-ground p-0.5">
      {options.map(([k, text]) => (
        <button
          key={k}
          type="button"
          role="radio"
          aria-checked={value === k}
          onClick={() => onChange(k)}
          className={`min-h-8 whitespace-nowrap rounded-[3px] px-3 py-1 font-medium ${value === k ? "bg-paper text-ground" : "text-muted hover:text-paper"}`}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

/** The views of one page, remembered in its address (``?view=``). The first one has no name there. */
export function Tabs({ label, views, value }: { label: string; views: readonly { key: string; label: string }[]; value: string }) {
  const router = useRouter();
  const pathname = usePathname();
  return (
    <div role="tablist" aria-label={label} className="flex gap-1 overflow-x-auto overflow-y-hidden border-b border-rule-strong">
      {views.map((v, i) => (
        <button
          key={v.key}
          type="button"
          role="tab"
          aria-selected={value === v.key}
          onClick={() => router.replace(i === 0 ? pathname : `${pathname}?view=${v.key}`, { scroll: false })}
          className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2.5 ${value === v.key ? "border-paper font-semibold" : "border-transparent text-muted hover:text-paper"}`}
        >
          {v.label}
        </button>
      ))}
    </div>
  );
}

/** Names on the left, values on the right, a rule under each: for settings and states that are read, not compared. */
export function Rows({ items }: { items: readonly (readonly [ReactNode, ReactNode, string?])[] }) {
  return (
    <dl className="divide-y divide-rule">
      {items.map(([k, v, cls], i) => (
        <div key={i} className="grid gap-x-6 px-4 py-2.5 sm:grid-cols-[15rem_minmax(0,1fr)] md:px-5">
          <dt className="text-muted">{k}</dt>
          <dd className={`num ${cls ?? ""}`}>{v}</dd>
        </div>
      ))}
    </dl>
  );
}
