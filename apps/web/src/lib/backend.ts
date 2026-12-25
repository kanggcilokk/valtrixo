import "server-only";

// Server-side access to the Valtrixo API. Tokens never reach the browser.

const READ_GET = [
  /^health$/,
  /^system\/config$/,
  /^market\/(assets|ticker|candles)$/,
  /^scanner\/(status|runs)$/,
  /^settings\/risk$/,
  /^risk\/(status|engine)$/,
  /^journal$/,
  /^portfolio\/(overview|transactions)$/,
  /^portfolio\/transactions\/\d+$/,
  /^portfolio\/assets\/[A-Za-z0-9]{1,20}(\/outlook)?$/,
  /^futures\/(universe|candles|metrics)$/,
  /^forecasts(\/[A-Za-z0-9]{1,30})?$/, // the list, the model registry (forecasts/models) and one symbol
  /^performance\/(forecasts|signals|opportunities)$/,
  /^opportunities(\/\d{1,18})?$/, // the list and one of them
  /^regime\/permits$/,
  /^decisions(\/(records|modes|paper|linkable))?$/,
  /^decisions\/[A-Za-z0-9]{1,30}\/history$/,
  /^notifications$/,
  /^strategies$/,
  /^backtest\/runs$/,
  /^backtest\/results\/\d+$/,
  /^ai\/settings$/,
  /^ai\/predictions$/,
  /^ai\/predictions\/\d+$/,
  /^signals$/,
  /^signals\/\d+$/,
  /^live\/strategies$/,
  /^alerts\/settings$/,
  /^guard$/,
];

// Non-GET routes the dashboard may call. `write: true` uses the write token and needs a protected dashboard.
// `timeoutMs` covers routes that wait on an outside service (an AI provider can take a minute or two).
const MUTATIONS: { method: string; path: RegExp; write: boolean; timeoutMs?: number }[] = [
  { method: "POST", path: /^risk\/calculate$/, write: false },
  { method: "PUT", path: /^settings\/risk$/, write: true },
  { method: "POST", path: /^journal$/, write: true },
  { method: "PATCH", path: /^journal\/\d+$/, write: true },
  { method: "DELETE", path: /^journal\/\d+$/, write: true },
  // a fee paid in BNB is valued from Binance's price at the trade's minute
  { method: "POST", path: /^portfolio\/transactions$/, write: true, timeoutMs: 20_000 },
  { method: "PUT", path: /^portfolio\/transactions\/\d+$/, write: true, timeoutMs: 20_000 },
  { method: "POST", path: /^portfolio\/transactions\/\d+\/reverse$/, write: true },
  { method: "PATCH", path: /^portfolio\/assets\/[A-Za-z0-9]{1,20}$/, write: true },
  { method: "POST", path: /^backtest\/run$/, write: true },
  { method: "DELETE", path: /^backtest\/runs\/\d+$/, write: true },
  { method: "PUT", path: /^ai\/settings$/, write: true },
  { method: "PUT", path: /^ai\/keys\/(openai|anthropic)$/, write: true },
  { method: "DELETE", path: /^ai\/keys\/(openai|anthropic)$/, write: true },
  { method: "POST", path: /^ai\/keys\/(openai|anthropic)\/models$/, write: true, timeoutMs: 30_000 },
  { method: "POST", path: /^ai\/analyze$/, write: true, timeoutMs: 150_000 },
  { method: "POST", path: /^ai\/explain$/, write: true, timeoutMs: 260_000 }, // it may ask twice
  { method: "PUT", path: /^live\/strategies\/[a-z0-9_]{1,40}$/, write: true },
  { method: "PUT", path: /^alerts\/telegram$/, write: true, timeoutMs: 25_000 },
  { method: "DELETE", path: /^alerts\/telegram$/, write: true },
  { method: "POST", path: /^alerts\/telegram\/(detect-chat|test|recap)$/, write: true, timeoutMs: 25_000 },
];

export type Access = { allowed: false } | { allowed: true; write: boolean; timeoutMs?: number };

export function accessFor(method: string, path: string): Access {
  if (method === "GET") return READ_GET.some((r) => r.test(path)) ? { allowed: true, write: false } : { allowed: false };
  const rule = MUTATIONS.find((m) => m.method === method && m.path.test(path));
  return rule ? { allowed: true, write: rule.write, timeoutMs: rule.timeoutMs } : { allowed: false };
}

/**
 * Edits from the dashboard are allowed only when the dashboard itself is password-protected
 * (DASHBOARD_BASIC_AUTH), or during local development.
 */
export function writesEnabled(): boolean {
  return process.env.NODE_ENV !== "production" || Boolean(process.env.DASHBOARD_BASIC_AUTH);
}

export async function backendFetch(
  path: string,
  init: RequestInit & { search?: string; write?: boolean; timeoutMs?: number } = {},
): Promise<Response> {
  const baseUrl = process.env.VALTRIXO_API_URL?.replace(/\/+$/, "");
  if (!baseUrl) {
    return Response.json(
      { error: { code: "not_configured", message: "VALTRIXO_API_URL is not set for the dashboard" } },
      { status: 503 },
    );
  }
  const token = init.write ? process.env.VALTRIXO_API_WRITE_TOKEN : process.env.VALTRIXO_API_READ_TOKEN;
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  headers.set("Accept", "application/json");
  const { search, write: _write, timeoutMs = 10_000, ...rest } = init;
  void _write;
  try {
    const res = await fetch(`${baseUrl}/api/${path}${search ?? ""}`, {
      ...rest,
      headers,
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    const body = res.status === 204 ? null : await res.text();
    const out = new Headers({ "Cache-Control": "no-store" });
    if (body !== null) out.set("Content-Type", res.headers.get("content-type") ?? "application/json");
    const retry = res.headers.get("retry-after");
    if (retry) out.set("Retry-After", retry);
    return new Response(body, { status: res.status, headers: out });
  } catch (err) {
    const message = err instanceof Error ? err.message : "request failed";
    return Response.json(
      { error: { code: "backend_unreachable", message: `API Valtrixo tidak bisa dihubungi (${message})` } },
      { status: 502 },
    );
  }
}
