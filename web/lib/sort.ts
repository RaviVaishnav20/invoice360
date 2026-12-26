// Click a column header to sort a table (S-34.13): the rule every table shares, the comparison,
// and the sort kept in the page URL so Back returns to the same order.

export type SortOrder = "asc" | "desc";

/** The column and direction a table is sorted by; null for the table's own default order. */
export type SortState<K extends string = string> = { key: K; order: SortOrder } | null;

/** Text sorts A to Z, numbers low to high and dates old to new, before a click reverses them. */
export type SortKind = "text" | "number" | "date";

export type SortValue = string | number | null | undefined;

export type SortColumn<T> = { kind: SortKind; value: (row: T) => SortValue };

/** A click on a column: a new column sorts ascending, the same column then reverses, and a third
 * click goes back to the table's default order. */
export function nextSortState<K extends string>(current: SortState<K>, key: K): SortState<K> {
  if (!current || current.key !== key) return { key, order: "asc" };
  if (current.order === "asc") return { key, order: "desc" };
  return null;
}

// Case and accents are ignored; numbers inside text ("Item 2" before "Item 10") read as numbers.
const collator = new Intl.Collator(undefined, { sensitivity: "base", numeric: true });

const blank = (value: SortValue): boolean =>
  value === null ||
  value === undefined ||
  (typeof value === "string" && value.trim() === "") ||
  (typeof value === "number" && Number.isNaN(value));

function numberOf(value: string | number): number {
  return typeof value === "number" ? value : Number(value.replace(/,/g, ""));
}

/** Compares two cells; blanks go last whichever way the column is sorted. */
export function compareValues(
  a: SortValue,
  b: SortValue,
  kind: SortKind,
  order: SortOrder,
): number {
  const aNumber = kind === "number" && !blank(a) ? numberOf(a as string | number) : null;
  const bNumber = kind === "number" && !blank(b) ? numberOf(b as string | number) : null;
  const aBlank = kind === "number" ? aNumber === null || Number.isNaN(aNumber) : blank(a);
  const bBlank = kind === "number" ? bNumber === null || Number.isNaN(bNumber) : blank(b);
  if (aBlank || bBlank) return aBlank === bBlank ? 0 : aBlank ? 1 : -1;
  let result: number;
  if (kind === "number") result = (aNumber as number) - (bNumber as number);
  // ISO dates (and timestamps) sort as text in date order.
  else if (kind === "date") result = String(a) < String(b) ? -1 : String(a) > String(b) ? 1 : 0;
  else result = collator.compare(String(a), String(b));
  return order === "asc" ? result : -result;
}

/** The rows in `state`'s order; equal rows, and every row when `state` is null, keep the order
 * they came in. */
export function sortRows<T, K extends string>(
  rows: readonly T[],
  columns: Record<K, SortColumn<T>>,
  state: SortState<K>,
): T[] {
  if (!state) return [...rows];
  const column = columns[state.key];
  if (!column) return [...rows];
  return rows
    .map((row, index) => ({ row, index, value: column.value(row) }))
    .sort((a, b) => compareValues(a.value, b.value, column.kind, state.order) || a.index - b.index)
    .map((entry) => entry.row);
}

/** The sort in the page URL, as `sort` and `order` (with `prefix` when a page has more than one
 * sortable table); anything unknown reads as the default order. */
export function sortFromParams<K extends string>(
  params: URLSearchParams,
  keys: readonly K[],
  prefix = "",
): SortState<K> {
  const key = params.get(`${prefix}sort`) ?? "";
  const order = params.get(`${prefix}order`);
  if (!(keys as readonly string[]).includes(key)) return null;
  return { key: key as K, order: order === "desc" ? "desc" : "asc" };
}

/** Writes `state` into `params`; the default order leaves no trace in the URL. */
export function setSortParams(
  params: URLSearchParams,
  state: SortState,
  prefix = "",
): URLSearchParams {
  params.delete(`${prefix}sort`);
  params.delete(`${prefix}order`);
  if (state) {
    params.set(`${prefix}sort`, state.key);
    params.set(`${prefix}order`, state.order);
  }
  return params;
}

/** The `aria-sort` value of a column header. */
export function ariaSort(state: SortState, key: string): "ascending" | "descending" | "none" {
  if (!state || state.key !== key) return "none";
  return state.order === "asc" ? "ascending" : "descending";
}
