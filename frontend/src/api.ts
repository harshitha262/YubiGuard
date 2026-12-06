import { Conn } from "./types";

export async function api<T>(c: Conn, path: string, init?: RequestInit): Promise<T> {
  const r = await fetch(c.base + path, {
    ...init,
    headers: { "X-API-Key": c.key, "Content-Type": "application/json", ...(init?.headers ?? {}) },
  });
  if (!r.ok) {
    const body = await r.text();
    throw new Error(`${r.status} ${r.statusText}: ${body.slice(0, 300)}`);
  }
  return (await r.json()) as T;
}
