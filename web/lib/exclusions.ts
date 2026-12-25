// What the Overview leaves out (S-34.4), in page URLs and API queries. Also carried to the
// Invoices and Transactions tabs when an Overview row opens them (S-34.9). No imports, so every
// list's helpers can use it.

/** What the Overview leaves out. Each list holds what is left out, so anything new (an account
 * added later, a new category) counts until it's left out. */
export type Exclusions = {
  excludeTransfers: boolean; // money sent to others, wallet top-ups and transfer costs
  excludeAccounts: string[]; // account ids, "cash" or "unlinked" (the "Paid from" keys)
  excludeCategories: string[]; // category ids, "none" (uncategorised) or "cash" (unaccounted)
  excludeMerchants: string[]; // merchant ids, or "name:<printed name>"
};

export const NO_EXCLUSIONS: Exclusions = {
  excludeTransfers: false,
  excludeAccounts: [],
  excludeCategories: [],
  excludeMerchants: [],
};

/** Whether anything is left out. */
export function hasExclusions(filters: Exclusions): boolean {
  return (
    filters.excludeTransfers ||
    filters.excludeAccounts.length > 0 ||
    filters.excludeCategories.length > 0 ||
    filters.excludeMerchants.length > 0
  );
}

// The page's URL names for the exclusions, and the API's.
const LISTS: [keyof Omit<Exclusions, "excludeTransfers">, string, string][] = [
  ["excludeAccounts", "no-account", "exclude_account"],
  ["excludeCategories", "no-category", "exclude_category"],
  ["excludeMerchants", "no-merchant", "exclude_merchant"],
];

/** Distinct, non-empty values in their first order. */
function distinct(values: string[]): string[] {
  return [...new Set(values.map((v) => v.trim()).filter(Boolean))];
}

/** The exclusions in a page URL. */
export function exclusionsFromParams(params: URLSearchParams): Exclusions {
  return {
    excludeTransfers: params.get("no-transfers")?.trim() === "1",
    excludeAccounts: distinct(params.getAll("no-account")),
    excludeCategories: distinct(params.getAll("no-category")),
    excludeMerchants: distinct(params.getAll("no-merchant")),
  };
}

/** Adds the page URL's parameters for what is left out. */
export function appendExclusionParams(params: URLSearchParams, filters: Exclusions): void {
  if (filters.excludeTransfers) params.set("no-transfers", "1");
  for (const [key, name] of LISTS) for (const v of filters[key]) params.append(name, v);
}

/** Adds the API's `exclude_*` parameters for what is left out. */
export function appendExclusions(params: URLSearchParams, filters: Exclusions): void {
  if (filters.excludeTransfers) params.set("exclude_transfers", "true");
  for (const [key, , api] of LISTS) for (const v of filters[key]) params.append(api, v);
}

/** "2 categories left out", one per kind of filter in use. */
export function exclusionSummary(filters: Exclusions): string[] {
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many} left out`;
  const out: string[] = [];
  if (filters.excludeTransfers) out.push("Transfers left out");
  if (filters.excludeAccounts.length)
    out.push(count(filters.excludeAccounts.length, "account", "accounts"));
  if (filters.excludeCategories.length)
    out.push(count(filters.excludeCategories.length, "category", "categories"));
  if (filters.excludeMerchants.length)
    out.push(count(filters.excludeMerchants.length, "merchant", "merchants"));
  return out;
}
