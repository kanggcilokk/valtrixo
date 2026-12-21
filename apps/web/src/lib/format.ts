// Display formatting. Prices keep the exchange's own decimals; only grouping is added.

const compact = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 2 });

export function trimDecimal(value: string): string {
  if (!value.includes(".")) return value;
  const trimmed = value.replace(/0+$/, "");
  return trimmed.endsWith(".") ? trimmed.slice(0, -1) : trimmed;
}

/** Group the integer part of a decimal string without converting it to a float. */
export function price(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const t = trimDecimal(value);
  const negative = t.startsWith("-");
  const [int, frac] = (negative ? t.slice(1) : t).split(".");
  const grouped = int.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${negative ? "-" : ""}${grouped}${frac ? `.${frac}` : ""}`;
}

const money2 = new Intl.NumberFormat("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

/** Quote-currency amounts (P/L, fees, order value) shown to the cent. */
export function usdt(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? money2.format(n) : "—";
}

export function compactNumber(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? compact.format(n) : "—";
}

export function percent(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return `${n > 0 ? "+" : ""}${n.toFixed(2)}%`;
}

export function bps(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  return Number.isFinite(n) ? `${n < 10 ? n.toFixed(2) : n.toFixed(1)} bps` : "—";
}

export function direction(value: string | null | undefined): "up" | "down" | "flat" {
  const n = Number(value ?? 0);
  if (!Number.isFinite(n) || n === 0) return "flat";
  return n > 0 ? "up" : "down";
}

export function ago(seconds: number | null | undefined): string {
  if (seconds == null || !Number.isFinite(seconds)) return "—";
  if (seconds < 5) return "baru saja";
  if (seconds < 90) return `${Math.round(seconds)} dtk lalu`;
  if (seconds < 5400) return `${Math.round(seconds / 60)} mnt lalu`;
  if (seconds < 172800) return `${Math.round(seconds / 3600)} jam lalu`;
  return `${Math.round(seconds / 86400)} hari lalu`;
}

/** Local date and time, Indonesian month names: "21 Des 14.05". */
export function when(iso: string | number | null | undefined): string {
  if (iso == null || iso === "") return "—";
  return new Date(iso).toLocaleString("id-ID", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit" });
}

/** Local date: "21 Des 2026". */
export function day(iso: string | number | null | undefined): string {
  if (iso == null || iso === "") return "—";
  return new Date(iso).toLocaleDateString("id-ID", { day: "2-digit", month: "short", year: "numeric" });
}

export function secondsSince(iso: string | null | undefined, now: number | null): number | null {
  if (!iso || now === null) return null;
  const t = Date.parse(iso);
  return Number.isFinite(t) ? Math.max(0, (now - t) / 1000) : null;
}

export function utcTime(ms: number | null | undefined): string {
  if (ms == null) return "—";
  const d = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())} ${pad(d.getUTCHours())}:${pad(
    d.getUTCMinutes(),
  )} UTC`;
}

/** Decimal places of an exchange tick size such as "0.01000000" -> 2. */
export function decimalsOf(tick: string | null | undefined, fallback = 2): number {
  if (!tick) return fallback;
  const t = trimDecimal(tick);
  return t.includes(".") ? t.split(".")[1].length : 0;
}

/** A computed price such as an average cost: 4 decimals from 1 upwards, 8 below 1, trailing zeros dropped. */
export function avgPrice(value: string | null | undefined): string {
  if (value == null || value === "") return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return "—";
  return price(n.toFixed(Math.abs(n) >= 1 ? 4 : 8));
}
