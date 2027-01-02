// Browser-side calls to the API through the /api pass-through (see next.config.ts).

export type ApiResult<T> = { ok: true; data: T } | { ok: false; status: number; message: string };

const FALLBACK = "Something went wrong. Try again in a moment.";

/**
 * The message to show for a failed call. 400, 403, 404, 409 and 429 carry a short, user-safe
 * message from the API in `detail`; a validation error (422) or anything else gets a generic one,
 * so server internals never reach the screen.
 */
export function apiErrorMessage(status: number, body: unknown): string {
  if (status === 422) return "Check the form and try again.";
  if ([400, 403, 404, 409, 429].includes(status)) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    if (typeof detail === "string" && detail) return detail;
  }
  return FALLBACK;
}

/** The header that tells the API the browser's time zone (S-36.10; `app.clock` in the API). */
export const TIME_ZONE_HEADER = "X-Time-Zone";

/** The device's IANA time zone, e.g. "Asia/Dubai"; null when the browser doesn't say. */
export function deviceTimeZone(): string | null {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
  } catch {
    return null;
  }
}

/**
 * The headers of an API call: its time zone, so "This month" and "Due tomorrow" follow the user's
 * calendar, not UTC's; and the content type when it has a JSON body.
 */
export function apiHeaders(json: boolean, timeZone: string | null = deviceTimeZone()) {
  const headers: Record<string, string> = {};
  if (timeZone) headers[TIME_ZONE_HEADER] = timeZone;
  if (json) headers["content-type"] = "application/json";
  return headers;
}

/**
 * Call the API. When the session has ended (401: signed out, disabled or password reset by an
 * admin) the browser goes to the sign-in page with a full load.
 */
export async function callApi<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<ApiResult<T>> {
  let res: Response;
  try {
    res = await fetch(`/api${path}`, {
      method,
      headers: apiHeaders(body !== undefined),
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
  } catch {
    return { ok: false, status: 0, message: FALLBACK };
  }
  const json: unknown = await res.json().catch(() => null);
  if (res.status === 401) {
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination
    window.location.assign("/sign-in");
    return { ok: false, status: 401, message: "Signed out." };
  }
  if (!res.ok) return { ok: false, status: res.status, message: apiErrorMessage(res.status, json) };
  return { ok: true, data: json as T };
}
