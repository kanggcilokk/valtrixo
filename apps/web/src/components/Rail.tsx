"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { GROUPS, groupOf, isActive, type NavGroup } from "@/lib/nav";

const linkClass = (active: boolean) =>
  [
    "block border-l-2 px-5 py-1.5",
    active ? "border-paper text-paper" : "border-transparent text-muted hover:text-paper",
  ].join(" ");

/** Laptop: a sidebar with the three working groups and Pengaturan at the bottom. Hidden on phones. */
export function Rail() {
  const pathname = usePathname();
  const settings = GROUPS.find((g) => g.key === "pengaturan") as NavGroup;
  const inSettings = groupOf(pathname).key === "pengaturan";
  return (
    <nav aria-label="Menu" className="hidden w-56 shrink-0 flex-col border-r border-rule py-5 md:flex">
      <Link href="/" className="px-5 pb-6">
        <span className="block text-lg font-[650] leading-none tracking-[0.01em]" style={{ fontStretch: "122%" }}>
          Valtrixo
        </span>
        <span className="mt-1.5 block text-xs text-muted">Trading intelligence</span>
      </Link>
      {GROUPS.filter((g) => g.key !== "pengaturan").map((g) => (
        <div key={g.key} className="pb-5">
          <h2 className="px-5 pb-1 text-xs text-faint">{g.label}</h2>
          <ul>
            {g.items.map((i) => {
              const active = isActive(i.href, pathname);
              return (
                <li key={i.href}>
                  <Link href={i.href} aria-current={active ? "page" : undefined} className={linkClass(active)}>
                    {i.label}
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
      <div className="mt-auto border-t border-rule pt-3">
        <Link href={settings.items[0].href} aria-current={inSettings ? "page" : undefined} className={linkClass(inSettings)}>
          {settings.label}
        </Link>
        <p className="px-5 pt-4 text-xs leading-relaxed text-faint">
          Hanya sinyal. Valtrixo tidak pernah memasang order; setiap trade kamu yang eksekusi.
        </p>
      </div>
    </nav>
  );
}

function Icon({ group }: { group: NavGroup["key"] }) {
  const common = {
    width: 20,
    height: 20,
    viewBox: "0 0 24 24",
    fill: "none",
    stroke: "currentColor",
    strokeWidth: 1.6,
    strokeLinecap: "round" as const,
    strokeLinejoin: "round" as const,
    "aria-hidden": true,
  };
  switch (group) {
    case "trading":
      return (
        <svg {...common}>
          <path d="M2 12h4l3-7 4 14 3-7h6" />
        </svg>
      );
    case "riset":
      return (
        <svg {...common}>
          <path d="M9 3h6M10 3v6l-5.4 9.3A1.8 1.8 0 0 0 6.2 21h11.6a1.8 1.8 0 0 0 1.6-2.7L14 9V3" />
          <path d="M7.5 15h9" />
        </svg>
      );
    case "pasar":
      return (
        <svg {...common}>
          <path d="M7 3v4M7 15v6M17 3v2M17 13v8" />
          <rect x="5" y="7" width="4" height="8" rx="0.5" />
          <rect x="15" y="5" width="4" height="8" rx="0.5" />
        </svg>
      );
    case "pengaturan":
      return (
        <svg {...common}>
          <path d="M4 6h9M17 6h3M4 12h3M11 12h9M4 18h11M19 18h1" />
          <circle cx="15" cy="6" r="2" />
          <circle cx="9" cy="12" r="2" />
          <circle cx="17" cy="18" r="2" />
        </svg>
      );
  }
}

/** Phone: a bottom bar with the four groups. */
export function BottomBar() {
  const pathname = usePathname();
  const current = groupOf(pathname).key;
  return (
    <nav
      aria-label="Menu"
      className="fixed inset-x-0 bottom-0 z-20 grid grid-cols-4 border-t border-rule-strong bg-ground md:hidden"
      style={{ paddingBottom: "env(safe-area-inset-bottom)" }}
    >
      {GROUPS.map((g) => {
        const active = g.key === current;
        return (
          <Link
            key={g.key}
            href={g.items[0].href}
            aria-current={active ? "page" : undefined}
            className={`flex flex-col items-center gap-1 pb-2 pt-2.5 text-xs ${active ? "text-paper" : "text-muted"}`}
          >
            <Icon group={g.key} />
            {g.label}
          </Link>
        );
      })}
    </nav>
  );
}

/** Tabs for the pages inside the current group: always for Pengaturan, on phones for the rest. */
export function SubNav() {
  const pathname = usePathname();
  const group = groupOf(pathname);
  const always = group.key === "pengaturan";
  return (
    <nav
      aria-label={group.label}
      className={`flex gap-1 overflow-x-auto border-b border-rule px-3 md:px-6 ${always ? "" : "md:hidden"}`}
    >
      {group.items.map((i) => {
        const active = isActive(i.href, pathname);
        return (
          <Link
            key={i.href}
            href={i.href}
            aria-current={active ? "page" : undefined}
            className={`-mb-px whitespace-nowrap border-b-2 px-3 py-2.5 ${active ? "border-paper text-paper" : "border-transparent text-muted hover:text-paper"}`}
          >
            {i.label}
          </Link>
        );
      })}
    </nav>
  );
}
