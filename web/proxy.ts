import { NextResponse, type NextRequest } from "next/server";

import { SESSION_COOKIE } from "@/lib/session";

/**
 * Fast path for signed-out visitors: no session cookie → straight to sign-in, remembering where
 * they were going. Whether a cookie is still valid is checked on the server by lib/auth.ts.
 */
export function proxy(request: NextRequest) {
  if (request.cookies.has(SESSION_COOKIE)) return NextResponse.next();
  const { pathname, search } = request.nextUrl;
  const url = new URL("/sign-in", request.url);
  if (pathname !== "/") url.searchParams.set("next", pathname + search);
  return NextResponse.redirect(url);
}

export const config = {
  // Everything except the API pass-through, Next.js assets, public files and public pages.
  // /share (the Android share target) goes to the API, which sends a signed-out user to sign-in.
  matcher: [
    "/((?!api/|_next/|pdfjs/|favicon\\.ico$|sign-in$|status$|share$|sw\\.js$|offline\\.html$|.*\\.(?:png|svg|ico|webmanifest)$).*)",
  ],
};
