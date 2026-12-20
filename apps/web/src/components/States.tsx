import type { ReactNode } from "react";

export function Loading({ label = "Loading" }: { label?: string }) {
  return (
    <p className="py-6 text-muted" role="status">
      {label}…
    </p>
  );
}

export function ErrorNote({ message, hint }: { message: string; hint?: ReactNode }) {
  return (
    <div className="border-l-2 border-down py-2 pl-4" role="alert">
      <p className="text-paper">{message}</p>
      {hint ? <p className="mt-1 text-muted">{hint}</p> : null}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="border-l-2 border-rule-strong py-2 pl-4 text-muted">{children}</div>;
}
