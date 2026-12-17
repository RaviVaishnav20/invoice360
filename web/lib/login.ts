const FALLBACK = "Can't sign in right now. Try again in a moment.";

/**
 * The message to show when `POST /auth/login` fails. 401, 403 and 429 carry a short, user-safe
 * message from the API in `detail`; anything else gets a generic one.
 */
export function loginErrorMessage(status: number, body: unknown): string {
  if (status === 422) return "Enter your email and password.";
  if (status === 401 || status === 403 || status === 429) {
    const detail = (body as { detail?: unknown } | null)?.detail;
    if (typeof detail === "string" && detail) return detail;
    return status === 401 ? "Incorrect email or password." : FALLBACK;
  }
  return FALLBACK;
}
