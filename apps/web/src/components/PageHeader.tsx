import type { ReactNode } from "react";

export function PageHeader({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-4 pb-6">
      <h1 className="title">{title}</h1>
      {children ? <div className="flex flex-wrap items-center gap-3 text-muted">{children}</div> : null}
    </div>
  );
}
