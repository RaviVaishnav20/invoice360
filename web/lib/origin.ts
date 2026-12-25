import { TABS, isActive } from "@/lib/nav";

/**
 * Where a detail page was opened from (S-34.10). Links into a detail page carry the page they
 * were on, path and query, as `from`; the detail page's Back link returns there, labelled by it.
 */

export const FROM_PARAM = "from";

/** A `from` longer than this is dropped: chains (upload → statement → invoice) nest, so cap them. */
export const MAX_ORIGIN_LENGTH = 2000;

/** Detail pages that aren't below a tab of their own. */
const LOOSE_ROOTS = ["/statements", "/contracts"];

/** Detail pages, most specific first, and how Back names them. */
const DETAIL_LABELS: readonly { pattern: RegExp; label: string }[] = [
  { pattern: /^\/invoices\/review$/, label: "review queue" },
  { pattern: /^\/invoices\/[^/]+$/, label: "invoice" },
  { pattern: /^\/statements\/[^/]+$/, label: "statement" },
  { pattern: /^\/insights\/trips\/[^/]+$/, label: "trip" },
  { pattern: /^\/recurring\/products\/[^/]+(\/prices)?$/, label: "product" },
  { pattern: /^\/contracts\/[^/]+$/, label: "contract" },
  { pattern: /^\/accounts\/transactions\/[^/]+$/, label: "transaction" },
  { pattern: /^\/accounts\/transactions$/, label: "transactions" },
  { pattern: /^\/assets\/[^/]+$/, label: "asset" },
  { pattern: /^\/invoice-types\/[^/]+$/, label: "invoice type" },
];

const BASE = "http://origin.invalid";

/** The path and query of `from` when it is a page of this app, else null. */
export function safeOrigin(from: string | null | undefined): string | null {
  if (!from || from.length > MAX_ORIGIN_LENGTH) return null;
  if (!from.startsWith("/") || from.startsWith("//") || from.includes("\\")) return null;
  if (/[\u0000-\u001f\u007f]/.test(from)) return null;
  let url: URL;
  try {
    url = new URL(from, BASE);
  } catch {
    return null;
  }
  if (url.origin !== BASE || url.hash) return null;
  const path = url.pathname;
  if (path.split("/").some((s) => s === ".." || s === ".")) return null;
  const known =
    TABS.some((t) => isActive(t, path)) ||
    LOOSE_ROOTS.some((root) => path === root || path.startsWith(`${root}/`));
  if (!known) return null;
  return `${path}${url.search}`;
}

/** What Back calls the page at `path`: "upload", "invoice", "accounts and statements"... */
export function originLabel(path: string): string | null {
  const detail = DETAIL_LABELS.find((d) => d.pattern.test(path));
  if (detail) return detail.label;
  const tab = TABS.find((t) => isActive(t, path));
  return tab ? tab.label.toLowerCase() : null;
}

export type BackTarget = { href: string; label: string };

/**
 * Where Back goes from a detail page whose home tab is `home`. `from` is the page it was opened
 * from; a bare query (`status=failed&page=2`, the older form) is read as the home list's query,
 * through `legacy` when the list has its own reader that keeps only its filters.
 * Without a usable `from` (opened from a notification, an email, a new tab) it goes home.
 */
export function backTarget(
  from: string | null | undefined,
  home: string,
  legacy?: (query: string) => string,
): BackTarget {
  const homeTarget = { href: home, label: `Back to ${originLabel(home) ?? "previous page"}` };
  if (!from) return homeTarget;
  if (!from.startsWith("/")) {
    if (legacy) return { ...homeTarget, href: legacy(from) };
    // Only plain `key=value` pairs: anything else (`https://…`) isn't a list's query.
    const params = new URLSearchParams(
      [...new URLSearchParams(from)].filter(([key]) => /^[\w-]+$/.test(key)),
    );
    const query = params.toString();
    return { ...homeTarget, href: query ? `${home}?${query}` : home };
  }
  const origin = safeOrigin(from);
  if (!origin) return homeTarget;
  const label = originLabel(origin.split("?")[0]);
  return label ? { href: origin, label: `Back to ${label}` } : homeTarget;
}

/** `href` with `origin` as its `from`, so its Back link returns to `origin`. */
export function withFrom(href: string, origin: string | null | undefined): string {
  const safe = safeOrigin(origin);
  if (!safe) return href;
  const [path, query = ""] = href.split("?");
  const params = new URLSearchParams(query);
  params.set(FROM_PARAM, safe);
  return `${path}?${params.toString()}`;
}

/** The query of `origin` when it is the list at `listPath`, else null. */
export function originQuery(origin: string | null, listPath: string): URLSearchParams | null {
  if (!origin) return null;
  const [path, query = ""] = origin.split("?");
  return path === listPath ? new URLSearchParams(query) : null;
}

// --- Coming back to where the page was left -------------------------------------------------

/** The part of `sessionStorage` used here, so tests can pass a fake. */
export type KeyStore = Pick<Storage, "getItem" | "setItem" | "removeItem">;

/** What a page saves when it is left: its scroll, plus anything of its own (open batches...). */
export type Snapshot = { scrollY: number; extra?: unknown };

const SNAPSHOT_PREFIX = "i360:snapshot:";
const RETURN_PREFIX = "i360:return:";

/** `url` with its query sorted, so the order of its filters doesn't count. */
export function normalUrl(url: string): string {
  const [path, query = ""] = url.split("?");
  const params = new URLSearchParams(query);
  params.sort();
  const sorted = params.toString();
  return sorted ? `${path}?${sorted}` : path;
}

/** The key a page's snapshot is kept under. */
export function snapshotKey(url: string): string {
  return `${SNAPSHOT_PREFIX}${normalUrl(url)}`;
}

export function saveSnapshot(store: KeyStore, url: string, snapshot: Snapshot): void {
  try {
    store.setItem(snapshotKey(url), JSON.stringify(snapshot));
  } catch {
    // Storage full or blocked: the page just opens at the top.
  }
}

export function readSnapshot(store: KeyStore, url: string): Snapshot | null {
  let raw: string | null;
  try {
    raw = store.getItem(snapshotKey(url));
  } catch {
    return null;
  }
  if (!raw) return null;
  try {
    const value: unknown = JSON.parse(raw);
    if (value === null || typeof value !== "object") return null;
    const { scrollY, extra } = value as Record<string, unknown>;
    if (typeof scrollY !== "number" || !Number.isFinite(scrollY) || scrollY < 0) return null;
    return { scrollY, extra };
  } catch {
    return null;
  }
}

/** Back marks the page it goes to, so only a return restores the place; a new visit starts fresh. */
export function markReturn(store: KeyStore, url: string): void {
  try {
    store.setItem(`${RETURN_PREFIX}${snapshotKey(url)}`, "1");
  } catch {
    // ignore
  }
}

/** True once when `url` was marked by `markReturn`; the mark is used up. */
export function takeReturn(store: KeyStore, url: string): boolean {
  const key = `${RETURN_PREFIX}${snapshotKey(url)}`;
  try {
    const marked = store.getItem(key) !== null;
    if (marked) store.removeItem(key);
    return marked;
  } catch {
    return false;
  }
}
