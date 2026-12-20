import "server-only";

// Server-side access to the Valtrixo API. The read token never reaches the browser.

const ALLOWED_GET = new Set([
  "health",
  "market/assets",
  "market/ticker",
  "market/candles",
  "scanner/status",
  "scanner/runs",
]);

export function backendConfig(): { baseUrl: string | null; token: string } {
  const baseUrl = process.env.VALTRIXO_API_URL?.replace(/\/+$/, "") || null;
  return { baseUrl, token: process.env.VALTRIXO_API_READ_TOKEN ?? "" };
}

export function isAllowedGet(path: string): boolean {
  return ALLOWED_GET.has(path);
}

export async function backendFetch(path: string, init: RequestInit & { search?: string } = {}): Promise<Response> {
  const { baseUrl, token } = backendConfig();
  if (!baseUrl) {
    return Response.json(
      { error: { code: "not_configured", message: "VALTRIXO_API_URL is not set for the dashboard" } },
      { status: 503 },
    );
  }
  const headers = new Headers(init.headers);
  if (token) headers.set("Authorization", `Bearer ${token}`);
  headers.set("Accept", "application/json");
  const url = `${baseUrl}/api/${path}${init.search ?? ""}`;
  try {
    const res = await fetch(url, { ...init, headers, cache: "no-store", signal: AbortSignal.timeout(10_000) });
    const body = await res.text();
    return new Response(body, {
      status: res.status,
      headers: {
        "Content-Type": res.headers.get("content-type") ?? "application/json",
        "Cache-Control": "no-store",
        ...(res.headers.get("retry-after") ? { "Retry-After": res.headers.get("retry-after")! } : {}),
      },
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : "request failed";
    return Response.json(
      { error: { code: "backend_unreachable", message: `Could not reach the Valtrixo API (${message})` } },
      { status: 502 },
    );
  }
}
