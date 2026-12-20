import type { ApiError } from "./types";

/** POST/PUT/PATCH/DELETE through the dashboard proxy. Throws an Error carrying the API's message. */
export async function apiSend<T>(method: "POST" | "PUT" | "PATCH" | "DELETE", path: string, body?: unknown): Promise<T> {
  const res = await fetch(`/api/v/${path}`, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    cache: "no-store",
  });
  if (res.status === 204) return undefined as T;
  const data = (await res.json().catch(() => null)) as T | ApiError | null;
  if (!res.ok) {
    throw new Error((data as ApiError | null)?.error?.message ?? `Request failed with status ${res.status}`);
  }
  return data as T;
}
