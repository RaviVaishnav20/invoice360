// Server-only: reads the request's cookies and calls the API from the Next.js server.
import { cache } from "react";
import { cookies } from "next/headers";
import { notFound, redirect } from "next/navigation";

import { API_URL, SESSION_COOKIE } from "@/lib/session";
import { parseUser, type CurrentUser } from "@/lib/user";

/**
 * The signed-in user from `GET /auth/me`, or null when signed out or the session has ended.
 * Deduplicated per request. Throws if the API can't be reached, so the error page shows rather
 * than a misleading sign-in screen.
 */
export const getCurrentUser = cache(async (): Promise<CurrentUser | null> => {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  if (!token) return null;
  const res = await fetch(`${API_URL}/auth/me`, {
    headers: { cookie: `${SESSION_COOKIE}=${token}` },
    cache: "no-store",
    signal: AbortSignal.timeout(5000),
  });
  if (res.status === 401) return null;
  if (!res.ok) throw new Error(`GET /auth/me returned ${res.status}`);
  return parseUser(await res.json());
});

/** The signed-in user; sends anyone else to the sign-in page. */
export async function requireUser(): Promise<CurrentUser> {
  const user = await getCurrentUser();
  if (!user) redirect("/sign-in");
  return user;
}

/** The signed-in admin; a plain user gets "not found", as if the page didn't exist. */
export async function requireAdmin(): Promise<CurrentUser> {
  const user = await requireUser();
  if (user.role !== "admin") notFound();
  return user;
}
