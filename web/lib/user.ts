export type Role = "user" | "admin";

/** The signed-in user, as the web app needs it. */
export type CurrentUser = {
  id: string;
  email: string;
  displayName: string;
  role: Role;
  displayCurrency: string;
  homeCountry: string | null;
  /** Set after an admin creates the account or resets its password. */
  mustChangePassword: boolean;
};

/** Turn the body of `GET /auth/me` into a CurrentUser; null if it isn't one. */
export function parseUser(body: unknown): CurrentUser | null {
  if (typeof body !== "object" || body === null) return null;
  const b = body as Record<string, unknown>;
  if (typeof b.id !== "string" || typeof b.email !== "string") return null;
  if (typeof b.display_name !== "string") return null;
  if (b.role !== "user" && b.role !== "admin") return null;
  if (typeof b.display_currency !== "string") return null;
  if (b.home_country !== null && typeof b.home_country !== "string") return null;
  return {
    id: b.id,
    email: b.email,
    displayName: b.display_name,
    role: b.role,
    displayCurrency: b.display_currency,
    homeCountry: b.home_country,
    mustChangePassword: b.must_change_password === true,
  };
}

export function roleLabel(role: Role): string {
  return role === "admin" ? "Admin" : "User";
}

/** Up to two initials for the avatar, e.g. "Ravi Kumar" → "RK". */
export function initials(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return "?";
  const first = parts[0][0];
  const last = parts.length > 1 ? parts[parts.length - 1][0] : "";
  return (first + last).toUpperCase();
}
