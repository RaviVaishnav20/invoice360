// Signing out (S-36.10): only a reply from the API ends the session, so a failed request must
// say so instead of showing the sign-in page over a session that is still open.

export const SIGN_OUT_FAILED = "Couldn't sign out. Check your connection and try again.";

export type SignOutResult = { ok: true } | { ok: false; message: string };

/** `POST /auth/logout`. A 401 means the session had already ended, which is as good. */
export async function requestSignOut(
  fetchImpl: typeof fetch = (input, init) => fetch(input, init),
): Promise<SignOutResult> {
  try {
    const res = await fetchImpl("/api/auth/logout", { method: "POST" });
    if (res.ok || res.status === 401) return { ok: true };
  } catch {
    // Offline or the API is down: the session cookie is still there.
  }
  return { ok: false, message: SIGN_OUT_FAILED };
}
