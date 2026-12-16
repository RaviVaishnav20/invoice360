export type CheckStatus = "ok" | "error";

export type Health = {
  api: CheckStatus;
  db: CheckStatus;
  redis: CheckStatus;
};

const ALL_DOWN: Health = { api: "error", db: "error", redis: "error" };

/** Normalise any JSON body into a Health value; unknown values count as errors. */
export function parseHealth(body: unknown): Health {
  if (typeof body !== "object" || body === null) return ALL_DOWN;
  const b = body as Record<string, unknown>;
  const status = (v: unknown): CheckStatus => (v === "ok" ? "ok" : "error");
  return { api: status(b.api), db: status(b.db), redis: status(b.redis) };
}

/** Server-side call to the API. Never throws: an unreachable API shows as all errors. */
export async function fetchHealth(baseUrl: string, timeoutMs = 3000): Promise<Health> {
  try {
    const res = await fetch(`${baseUrl}/health`, {
      cache: "no-store",
      signal: AbortSignal.timeout(timeoutMs),
    });
    if (!res.ok) return ALL_DOWN;
    return parseHealth(await res.json());
  } catch {
    return ALL_DOWN;
  }
}
