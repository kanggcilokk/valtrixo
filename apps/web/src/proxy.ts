import { NextResponse, type NextRequest } from "next/server";

// Optional HTTP Basic protection for the whole dashboard: set DASHBOARD_BASIC_AUTH="user:password".
// Use Vercel Deployment Protection or real user auth for anything beyond a personal deployment.
export function proxy(request: NextRequest) {
  const expected = process.env.DASHBOARD_BASIC_AUTH;
  if (!expected) return NextResponse.next();
  const header = request.headers.get("authorization") ?? "";
  const [scheme, encoded] = header.split(" ");
  if (scheme === "Basic" && encoded && safeEqual(decode(encoded), expected)) return NextResponse.next();
  return new NextResponse("Authentication required", {
    status: 401,
    headers: { "WWW-Authenticate": 'Basic realm="Valtrixo", charset="UTF-8"' },
  });
}

function decode(value: string): string {
  try {
    return atob(value);
  } catch {
    return "";
  }
}

function safeEqual(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let diff = 0;
  for (let i = 0; i < a.length; i++) diff |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return diff === 0;
}

export const config = {
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
