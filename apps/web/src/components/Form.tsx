import type { InputHTMLAttributes, ReactNode } from "react";

/** Labelled input; decimal fields stay strings so no precision is lost before the API sees them. */
export function Field({
  label,
  hint,
  suffix,
  className = "",
  ...input
}: { label: string; hint?: ReactNode; suffix?: string } & InputHTMLAttributes<HTMLInputElement>) {
  return (
    <label className={`block ${className}`}>
      <span className="block text-muted">{label}</span>
      <span className="mt-1 flex items-center rounded-sm border border-rule-strong bg-panel focus-within:border-paper">
        <input
          {...input}
          className="num w-full min-w-0 bg-transparent px-2.5 py-1.5 text-paper outline-none placeholder:text-faint"
        />
        {suffix ? <span className="pr-2.5 text-muted">{suffix}</span> : null}
      </span>
      {hint ? <span className="mt-1 block text-xs text-faint">{hint}</span> : null}
    </label>
  );
}

export function Button({
  children,
  variant = "primary",
  ...props
}: { variant?: "primary" | "quiet" | "danger" } & React.ButtonHTMLAttributes<HTMLButtonElement>) {
  const styles = {
    primary: "bg-paper text-ground hover:bg-white disabled:opacity-50",
    quiet: "border border-rule-strong text-paper hover:border-paper disabled:opacity-50",
    danger: "border border-down/60 text-down hover:border-down disabled:opacity-50",
  }[variant];
  return (
    <button type="button" {...props} className={`rounded-sm px-3 py-1.5 font-medium ${styles} ${props.className ?? ""}`}>
      {children}
    </button>
  );
}

export function Message({ tone, children }: { tone: "ok" | "error" | "warn"; children: ReactNode }) {
  const color = { ok: "border-up text-paper", error: "border-down text-paper", warn: "border-brass text-paper" }[tone];
  return (
    <div role={tone === "error" ? "alert" : "status"} className={`border-l-2 py-1.5 pl-3 ${color}`}>
      {children}
    </div>
  );
}

export const isDecimal = (v: string) => /^\d+(\.\d+)?$/.test(v.trim());
