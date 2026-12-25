import { PAGE_SIZE, filtersFromParams, invoiceListPath, type InvoiceFilters } from "@/lib/invoices";
import { normalUrl, originQuery, safeOrigin, type KeyStore } from "@/lib/origin";

/**
 * "Next to fix" (S-34.10): after an invoice opened from the Invoices list is fixed, the next one in
 * that list (its filters and sort) that still needs review.
 */

export const INVOICES_LIST = "/invoices";

/** Pages of the "needs review" list read to find the next one. */
export const NEXT_TO_FIX_PAGES = 3;

const LIST_PREFIX = "i360:list:";

/** The Invoices list's filters when `from` is that list, else null: only it offers Next to fix. */
export function originFilters(from: string | null): InvoiceFilters | null {
  const query = originQuery(safeOrigin(from), INVOICES_LIST);
  return query ? filtersFromParams(query) : null;
}

/** The `GET /invoices` paths that list what still needs review, in the origin list's order. */
export function reviewListPaths(filters: InvoiceFilters, pages = NEXT_TO_FIX_PAGES): string[] {
  return Array.from({ length: pages }, (_, i) =>
    invoiceListPath({ ...filters, status: "needs_review", page: i + 1 }),
  );
}

/** True when another page of the "needs review" list may hold more. */
export function hasMorePages(total: number, pagesRead: number): boolean {
  return total > pagesRead * PAGE_SIZE;
}

/**
 * The invoice to open next: the first one still needing review that came after `current` in the
 * list it was opened from (`order`, the rows shown then), else the first one still needing review.
 * `candidates` are the ids still needing review, in the list's order. Null when none are left.
 */
export function pickNext(
  current: string,
  order: readonly string[],
  candidates: readonly string[],
): string | null {
  const left = candidates.filter((id) => id !== current);
  if (left.length === 0) return null;
  const at = order.indexOf(current);
  if (at >= 0) {
    const waiting = new Set(left);
    const after = order.slice(at + 1).find((id) => waiting.has(id));
    if (after) return after;
  }
  return left[0];
}

/** Remembers the rows of the list at `origin` when one of them is opened. */
export function rememberList(store: KeyStore, origin: string, ids: readonly string[]): void {
  try {
    store.setItem(`${LIST_PREFIX}${normalUrl(origin)}`, JSON.stringify(ids));
  } catch {
    // Storage full or blocked: Next to fix starts from the top of the list instead.
  }
}

/** The rows remembered for the list at `origin`; empty when none were. */
export function rememberedList(store: KeyStore, origin: string): string[] {
  try {
    const raw = store.getItem(`${LIST_PREFIX}${normalUrl(origin)}`);
    const value: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}
