/**
 * Name of the API's session cookie. Must match `session_cookie_name` in `api/app/config.py`.
 * The web app only checks that the cookie is present (in proxy.ts); the API decides if it's valid.
 */
export const SESSION_COOKIE = "i360_session";

/** Base URL for server-side calls to the API (the compose service inside Docker). */
export const API_URL = process.env.API_INTERNAL_URL ?? "http://localhost:8000";
