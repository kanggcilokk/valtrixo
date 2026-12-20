import type { NextRequest } from "next/server";

import { backendFetch, isAllowedGet } from "@/lib/backend";

// Read-only pass-through to the Valtrixo API for client components. Only allow-listed GET paths are
// forwarded; the read token is attached on the server.
export async function GET(request: NextRequest, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  const joined = path.join("/");
  if (!isAllowedGet(joined)) {
    return Response.json({ error: { code: "not_found", message: "unknown endpoint" } }, { status: 404 });
  }
  return backendFetch(joined, { method: "GET", search: request.nextUrl.search });
}
