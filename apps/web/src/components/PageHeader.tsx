import type { ReactNode } from "react";

/** ``lead`` says in one line what the page is for; ``children`` are its actions. */
export function PageHeader({ title, lead, children }: { title: string; lead?: ReactNode; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-x-6 gap-y-3">
      <div>
        <h1 className="title">{title}</h1>
        {lead ? <p className="mt-1 max-w-3xl text-muted">{lead}</p> : null}
      </div>
      {children ? <div className="flex flex-wrap items-center gap-3 text-muted">{children}</div> : null}
    </div>
  );
}
