export type Role = "user" | "admin";

/** The user an admin is viewing as, read-only (S-15.2). */
export type ViewedUser = { id: string; displayName: string };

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
  /** Reminders (S-20.3): 30 days before a warranty ends, 2 days before a return window closes. */
  notifyWarrantyExpiry: boolean;
  notifyReturnWindow: boolean;
  notifyContractEnd: boolean;
  /** S-28.3: a large electronics or appliance charge with no invoice a week later. */
  notifyMissingInvoice: boolean;
  notifyCardDue: boolean;
  /** Set while an admin views another user's spending (S-15.2). */
  viewAs: ViewedUser | null;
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
    notifyWarrantyExpiry: b.notify_warranty_expiry !== false,
    notifyReturnWindow: b.notify_return_window !== false,
    notifyContractEnd: b.notify_contract_end !== false,
    notifyMissingInvoice: b.notify_missing_invoice !== false,
    notifyCardDue: b.notify_card_due !== false,
    viewAs: parseViewedUser(b.view_as),
  };
}

function parseViewedUser(value: unknown): ViewedUser | null {
  if (typeof value !== "object" || value === null) return null;
  const v = value as Record<string, unknown>;
  if (typeof v.id !== "string" || typeof v.display_name !== "string") return null;
  return { id: v.id, displayName: v.display_name };
}

export function roleLabel(role: Role): string {
  return role === "admin" ? "Admin" : "User";
}

/** Up to two initials for the avatar, e.g. "Ravi Kumar" → "RK". */
export function initials(name: string): string {
  // Words only: "Demo user (UAE)" is "DU", not "D(".
  const parts = name
    .trim()
    .split(/\s+/)
    .map((part) => part.replace(/[^\p{L}\p{N}]/gu, ""))
    .filter(Boolean);
  if (parts.length === 0) return "?";
  const first = parts[0][0];
  const last = parts.length > 1 ? parts[parts.length - 1][0] : "";
  return (first + last).toUpperCase();
}
