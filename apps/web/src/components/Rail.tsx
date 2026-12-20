"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const SECTIONS: { href: string; label: string; phase?: number }[] = [
  { href: "/", label: "Overview" },
  { href: "/scanner", label: "Market scanner" },
  { href: "/signals", label: "Trading signals", phase: 2 },
  { href: "/analysis", label: "Asset analysis" },
  { href: "/strategy-lab", label: "Strategy lab", phase: 4 },
  { href: "/backtesting", label: "Backtesting", phase: 4 },
  { href: "/journal", label: "Trading journal", phase: 3 },
  { href: "/risk", label: "Risk management", phase: 3 },
  { href: "/settings", label: "Settings" },
];

export function Rail() {
  const pathname = usePathname();
  return (
    <nav
      aria-label="Sections"
      className="flex shrink-0 gap-1 overflow-x-auto border-b border-rule px-3 py-2 md:w-56 md:flex-col md:gap-0 md:overflow-visible md:border-b-0 md:border-r md:px-0 md:py-5"
    >
      <div className="hidden px-5 pb-6 md:block">
        <div className="text-lg font-[650] leading-none tracking-[0.01em]" style={{ fontStretch: "122%" }}>
          Valtrixo
        </div>
        <div className="mt-1.5 text-xs text-muted">Trading intelligence</div>
      </div>
      {SECTIONS.map((s) => {
        const active = s.href === "/" ? pathname === "/" : pathname.startsWith(s.href);
        return (
          <Link
            key={s.href}
            href={s.href}
            aria-current={active ? "page" : undefined}
            className={[
              "flex items-baseline justify-between gap-3 whitespace-nowrap rounded-sm px-3 py-1.5 md:rounded-none md:border-l-2 md:px-5",
              active
                ? "bg-panel text-paper md:border-paper md:bg-transparent"
                : "text-muted hover:text-paper md:border-transparent",
            ].join(" ")}
          >
            <span>{s.label}</span>
            {s.phase ? <span className="hidden text-xs text-faint md:inline">Phase {s.phase}</span> : null}
          </Link>
        );
      })}
      <p className="mt-auto hidden px-5 pt-8 text-xs leading-relaxed text-faint md:block">
        Signals only. Valtrixo never places orders; every trade is yours to make.
      </p>
    </nav>
  );
}
