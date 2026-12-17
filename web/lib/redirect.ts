import { HOME } from "@/lib/nav";

/**
 * Where to go after signing in. Only same-site paths are allowed, so a crafted
 * `?next=https://evil.example` or `//evil.example` can't send the user elsewhere.
 */
export function safeNextPath(next: string | null | undefined): string {
  if (!next || !next.startsWith("/") || next.startsWith("//") || next.startsWith("/\\")) {
    return HOME;
  }
  if (next === "/sign-in" || next.startsWith("/sign-in?") || next.startsWith("/api/")) return HOME;
  return next;
}
