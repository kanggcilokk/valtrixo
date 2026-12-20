import { backendFetch } from "@/lib/backend";

// Exchanges the server-held read token for a short-lived WebSocket ticket for the browser.
// Returns { ticket: null } when the API runs without a ticket secret (local development only).
export async function POST() {
  const res = await backendFetch("auth/ws-ticket", { method: "POST" });
  if (res.status === 503) {
    const body = (await res.json().catch(() => null)) as { error?: { code?: string } } | null;
    if (body?.error?.code === "unavailable") return Response.json({ ticket: null, expires_at: null });
  }
  return res;
}
