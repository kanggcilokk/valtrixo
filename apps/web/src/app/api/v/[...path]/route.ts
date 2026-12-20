import type { NextRequest } from "next/server";

import { accessFor, backendFetch, writesEnabled } from "@/lib/backend";

// Pass-through to the Valtrixo API for client components. Only allow-listed routes are forwarded and the
// API tokens are attached here, on the server.
type Ctx = { params: Promise<{ path: string[] }> };

async function forward(request: NextRequest, { params }: Ctx): Promise<Response> {
  const { path } = await params;
  const joined = path.join("/");
  const access = accessFor(request.method, joined);
  if (!access.allowed) {
    return Response.json({ error: { code: "not_found", message: "unknown endpoint" } }, { status: 404 });
  }
  if (access.write && !writesEnabled()) {
    return Response.json(
      {
        error: {
          code: "forbidden",
          message: "Editing is disabled until the dashboard is password-protected (set DASHBOARD_BASIC_AUTH).",
        },
      },
      { status: 403 },
    );
  }
  const hasBody = request.method !== "GET" && request.method !== "DELETE";
  return backendFetch(joined, {
    method: request.method,
    search: request.nextUrl.search,
    write: access.write,
    timeoutMs: access.timeoutMs,
    body: hasBody ? await request.text() : undefined,
    headers: hasBody ? { "Content-Type": "application/json" } : undefined,
  });
}

export const GET = forward;
export const POST = forward;
export const PUT = forward;
export const PATCH = forward;
export const DELETE = forward;
