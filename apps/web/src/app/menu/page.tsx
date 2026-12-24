import type { Metadata } from "next";
import Link from "next/link";

import { PageHeader } from "@/components/PageHeader";
import { Panel } from "@/components/ui";
import { DAILY, GROUPS } from "@/lib/nav";

export const metadata: Metadata = { title: "Menu" };

/** Everything that is not under the thumb on a phone, with what it is for. */
export default function MenuPage() {
  return (
    <div className="space-y-5">
      <PageHeader title="Menu" />
      {GROUPS.map((g) => {
        const items = g.items.filter((i) => !DAILY.includes(i.href));
        if (!items.length) return null;
        return (
          <Panel key={g.key} title={g.label} flush>
            <ul className="divide-y divide-rule">
              {items.map((i) => (
                <li key={i.href}>
                  <Link href={i.href} className="flex min-h-14 items-center justify-between gap-4 px-4 py-2.5 hover:bg-raised md:px-5">
                    <span>
                      <span className="block font-medium">{i.label}</span>
                      <span className="block text-xs text-muted">{i.about}</span>
                    </span>
                    <svg aria-hidden width="8" height="14" viewBox="0 0 8 14" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" className="shrink-0 text-faint">
                      <path d="M1 1l6 6-6 6" />
                    </svg>
                  </Link>
                </li>
              ))}
            </ul>
          </Panel>
        );
      })}
    </div>
  );
}
