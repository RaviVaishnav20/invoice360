import { HOME } from "@/lib/nav";

/** Used to resolve `next` when there is no window (tests, server rendering). */
const FALLBACK_ORIGIN = "https://app.invalid";

// Tabs, new lines, NUL and the rest: browsers drop some of them while parsing a URL, so
// `/\t/evil.example` would become `//evil.example`, another site.
const CONTROL = /[\u0000-\u001f\u007f-\u009f]/;

function currentOrigin(): string {
  return typeof window === "undefined" ? FALLBACK_ORIGIN : window.location.origin;
}

/**
 * Where to go after signing in. `next` is resolved against this app's origin the way the browser
 * would, and kept only when it stays on the same origin, so a crafted `?next=https://evil.example`,
 * `//evil.example` or `/%09/evil.example` can't send the user elsewhere. Returns the resolved path
 * with its query and hash.
 */
export function safeNextPath(
  next: string | null | undefined,
  origin: string = currentOrigin(),
): string {
  if (!next || !next.startsWith("/") || CONTROL.test(next)) return HOME;
  let url: URL;
  try {
    url = new URL(next, origin);
  } catch {
    return HOME;
  }
  if (url.origin !== new URL(origin).origin) return HOME;
  const path = url.pathname;
  if (path === "/sign-in" || path.startsWith("/api/")) return HOME;
  return `${path}${url.search}${url.hash}`;
}
