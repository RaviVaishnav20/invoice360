import { expect, type Page } from "@playwright/test";

// Documents `make e2e` seeds (api/app/cli.py `seed-e2e`), and narrowing the Upload tab to one of
// their batches. Lists are newest first and the other tests keep uploading as the same user, so a
// seeded document or batch can be anywhere in them: both are looked for page by page, never on the
// first page only (S-36.11).

export type SeededDocument = {
  id: string;
  status: string;
  original_filename: string;
  batch_id: string;
};

const PAGE = 100; // the API's largest page

/** The seeded document with this file name (and status, if given), or undefined. */
export async function findSeeded(
  page: Page,
  filename: string,
  status?: string,
): Promise<SeededDocument | undefined> {
  for (let offset = 0; ; offset += PAGE) {
    const query = new URLSearchParams({ limit: String(PAGE), offset: String(offset) });
    if (status) query.set("status", status);
    const res = await page.request.get(`/api/documents?${query}`);
    expect(res.ok(), `GET /api/documents: ${res.status()}`).toBe(true);
    const { items } = (await res.json()) as { items: SeededDocument[] };
    const found = items.find((d) => d.original_filename === filename);
    if (found || items.length < PAGE) return found;
  }
}

/** Like `findSeeded`, failing the test with `what` when it isn't there. */
export async function seeded(
  page: Page,
  filename: string,
  what: string,
  status?: string,
): Promise<SeededDocument> {
  const found = await findSeeded(page, filename, status);
  expect(found, `make e2e seeds ${what}`).toBeDefined();
  return found!;
}

/**
 * Show only this batch on the Upload tab, so the other tests' uploads don't push it out of view.
 * The rows and the panel still come from the real API.
 */
export async function onlyBatch(page: Page, batchId: string): Promise<void> {
  await page.route(
    (url) => url.pathname === "/api/batches",
    async (route) => {
      // The Upload tab polls: a request still in flight when the test ends throws here, and
      // would fail this test or the next. A list that is wrong fails the test's own checks.
      try {
        const url = new URL(route.request().url());
        url.searchParams.set("limit", String(PAGE));
        for (let offset = 0; ; offset += PAGE) {
          url.searchParams.set("offset", String(offset));
          const response = await route.fetch({ url: url.toString() });
          const body = (await response.json()) as { items: { id: string }[]; total: number };
          const kept = body.items.filter((b) => b.id === batchId);
          if (kept.length > 0 || body.items.length < PAGE) {
            await route.fulfill({
              response,
              json: { ...body, items: kept, total: kept.length, offset: 0 },
            });
            return;
          }
        }
      } catch {
        // The test ended while this request was in flight.
      }
    },
  );
}
