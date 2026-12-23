import type { ReactNode } from "react";

export function Loading({ label = "Memuat" }: { label?: string }) {
  return (
    <p className="state py-4 text-muted" role="status">
      {label}…
    </p>
  );
}

export function ErrorNote({ message, hint }: { message: string; hint?: ReactNode }) {
  return (
    <div className="state-note rounded-md border border-down/50 bg-down/10 px-4 py-3" role="alert">
      <p>{message}</p>
      {hint ? <p className="mt-1 text-muted">{hint}</p> : null}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <div className="state max-w-3xl text-muted">{children}</div>;
}
