// The review queue (S-8.3): which invoices to go through, and where to go after one leaves.

import { DEFAULT_FILTERS, invoiceListPath, parseInvoicePage } from "@/lib/invoices";

/** Everything waiting for review, oldest first, so the queue is worked from the back. */
export const REVIEW_QUEUE_PATH = invoiceListPath({
  ...DEFAULT_FILTERS,
  status: "needs_review",
  order: "asc",
});

export const REVIEW_HREF = "/invoices/review";

/** Providers an admin can pick in "Reprocess with…"; values match the API's `provider`. */
export const PROVIDERS = [
  { value: "claude", label: "Claude" },
  { value: "gpt", label: "GPT" },
] as const;
export type ProviderValue = (typeof PROVIDERS)[number]["value"];

export function providerLabel(value: string): string {
  return PROVIDERS.find((p) => p.value === value)?.label ?? value;
}

export type Queue = { ids: string[]; index: number; total: number };

/** The queue from a `GET /invoices` answer (one page of it); `total` counts the rest too. When
 * the page runs out, the component loads the queue again. */
export function queueFromPage(body: unknown): Queue {
  const page = parseInvoicePage(body);
  const ids = page.items.map((row) => row.id);
  return { ids, index: ids.length > 0 ? 0 : -1, total: Math.max(page.total, ids.length) };
}

/** The queue once `id` has left it: the item after it takes its place (or the one before, at
 * the end). `index` is -1 when nothing is left. */
export function withoutItem(queue: Queue, id: string): Queue {
  const at = queue.ids.indexOf(id);
  if (at === -1) return queue;
  const ids = queue.ids.filter((x) => x !== id);
  const shifted = at < queue.index ? queue.index - 1 : queue.index;
  const index = ids.length === 0 ? -1 : Math.min(Math.max(shifted, 0), ids.length - 1);
  return { ids, index, total: Math.max(queue.total - 1, ids.length) };
}

export function step(queue: Queue, by: 1 | -1): Queue {
  const index = queue.index + by;
  if (index < 0 || index >= queue.ids.length) return queue;
  return { ...queue, index };
}

/** "2 of 5" */
export function positionLabel(queue: Queue): string {
  return queue.index < 0 ? "" : `${queue.index + 1} of ${queue.total}`;
}
