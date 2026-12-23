"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

import { DAILY, GROUPS, groupOf, isActive, MENU, type NavGroup } from "@/lib/nav";

const linkClass = (active: boolean) =>
  `flex min-h-9 items-center rounded-sm px-3 ${active ? "bg-raised font-medium text-paper shadow-[inset_3px_0_0_var(--color-paper)]" : "text-muted hover:bg-raised/60 hover:text-paper"}`;

/** Laptop: a sidebar that stays in place, with the three working groups and Pengaturan at the bottom. */
export function Rail() {
  const pathname = usePathname();
  const settings = GROUPS.find((g) => g.key === "pengaturan") as NavGroup;
  const inSettings = groupOf(pathname).key === "pengaturan";
  return (
    <nav aria-label="Menu" className="sticky top-0 hidden h-dvh w-56 shrink-0 flex-col overflow-y-auto border-r border-rule bg-panel px-3 py-5 md:flex">
      <Link href="/" className="px-3 pb-6">
        <span className="block text-lg font-[680] leading-none tracking-[0.01em]" style={{ fontStretch: "122%" }}>
          Valtrixo
        </span>
      </Link>
      {GROUPS.filter((g) => g.key !== "pengaturan").map((g) => (
        <div key={g.key} className="pb-4">
          <h2 className="px-3 pb-1 text-xs text-faint">{g.label}</h2>
          <ul className="space-y-0.5">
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
        <p className="px-3 pt-3 text-xs text-faint">Valtrixo tidak pernah memasang order. Setiap trade kamu yang eksekusi.</p>
      </div>
    </nav>
  );
}

const ICONS: Record<string, string> = {
  "/": "M4 11l8-7 8 7v8a1 1 0 0 1-1 1h-4v-6H9v6H5a1 1 0 0 1-1-1z",
  "/signals": "M2 12h4l3-7 4 14 3-7h6",
  "/portfolio": "M4 7h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2zM4 7l11-3v3M16.5 13.5h.01",
  "/journal": "M6 3h11a1 1 0 0 1 1 1v16a1 1 0 0 1-1 1H6zM6 3v18M10 8h5M10 12h5",
  [MENU]: "M5 7h14M5 12h14M5 17h14",
};

/** Phone: the daily pages under the thumb, and everything else behind "Lainnya". */
export function BottomBar() {
  const pathname = usePathname();
  const label = (href: string) => GROUPS[0].items.find((i) => i.href === href)?.label ?? "";
  const items = [...DAILY.map((href) => ({ href, label: label(href), active: isActive(href, pathname) }))];
  items.push({ href: MENU, label: "Lainnya", active: !items.some((i) => i.active) });
  return (
    <nav
      aria-label="Menu"
      className="fixed inset-x-0 bottom-0 z-20 grid grid-cols-5 border-t border-rule-strong bg-panel md:hidden"
      style={{ paddingBottom: "env(safe-area-inset-bottom)" }}
    >
      {items.map((i) => (
        <Link
          key={i.href}
          href={i.href}
          aria-current={i.active ? "page" : undefined}
          className={`flex min-h-14 flex-col items-center justify-center gap-1 text-xs ${i.active ? "font-semibold text-paper shadow-[inset_0_2px_0_var(--color-paper)]" : "text-muted"}`}
        >
          <svg aria-hidden width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
            <path d={ICONS[i.href]} />
          </svg>
          {i.label}
        </Link>
      ))}
    </nav>
  );
}

/** Tabs for the pages inside a group: always for Pengaturan, on a phone for the groups behind "Lainnya". */
export function SubNav() {
  const pathname = usePathname();
  const group = groupOf(pathname);
  if (pathname === MENU || group.key === "trading") return null;
  return (
    <nav aria-label={group.label} className={`flex gap-1 overflow-x-auto border-b border-rule bg-panel px-3 md:px-6 ${group.key === "pengaturan" ? "" : "md:hidden"}`}>
      {group.items.map((i) => {
        const active = isActive(i.href, pathname);
        return (
          <Link
            key={i.href}
            href={i.href}
            aria-current={active ? "page" : undefined}
            className={`-mb-px whitespace-nowrap border-b-2 px-3 py-3 ${active ? "border-paper font-medium text-paper" : "border-transparent text-muted hover:text-paper"}`}
          >
            {i.label}
          </Link>
        );
      })}
    </nav>
  );
}
