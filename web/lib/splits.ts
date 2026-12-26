// A document whose pages held several bills, cut into one document per bill (S-34.11), or whose
// photo or page held several receipts, each cropped into a part (S-34.12). The original is `split`
// and never counted; each part points at it with the pages it holds, and a crop with its box.

import { orderBoxes, parseBox, type Box } from "@/lib/receipt-boxes";

/** One part: its id, the pages of the original it holds (counted from 1), and its box when it
 * is a crop. */
export type SplitPart = { id: string; firstPage: number; lastPage: number; box?: Box | null };

/** What a document says about a split: the original it was cut from, the pages it holds, and
 * its box when it is a crop. */
export type SplitFields = {
  splitFrom?: string | null;
  splitFirstPage?: number | null;
  splitLastPage?: number | null;
  splitBox?: Box | null;
};

/** "page 2" or "pages 1-2". */
export function pagesLabel(part: Pick<SplitPart, "firstPage" | "lastPage">): string {
  return part.firstPage === part.lastPage
    ? `page ${part.firstPage}`
    : `pages ${part.firstPage}-${part.lastPage}`;
}

/** "Split into 4 invoices", on the original. */
export function splitIntoLabel(count: number): string {
  return `Split into ${count} ${count === 1 ? "invoice" : "invoices"}`;
}

/** What part `i` (from 0) of `parts` holds: "page 2" or "pages 1-2", or "receipt 2" for a crop. */
export function partName(parts: readonly SplitPart[], i: number): string {
  return parts[i].box ? `receipt ${i + 1}` : pagesLabel(parts[i]);
}

/** "Part 2 of 4 · page 2" on a part, "Receipt 2 of 3" on a crop; null when it isn't among
 * `parts`. */
export function partOfLabel(id: string, parts: readonly SplitPart[]): string | null {
  const i = parts.findIndex((p) => p.id === id);
  if (i < 0) return null;
  if (parts[i].box) return `Receipt ${i + 1} of ${parts.length}`;
  return `Part ${i + 1} of ${parts.length} · ${pagesLabel(parts[i])}`;
}

/** Parts in page order, and crops of one page in reading order. */
export function orderParts(parts: readonly SplitPart[]): SplitPart[] {
  const crops = orderBoxes(parts.flatMap((p) => (p.box ? [{ ...p.box, part: p }] : [])));
  const reading = new Map(crops.map((c, n) => [c.part.id, n]));
  return [...parts].sort(
    (a, b) => a.firstPage - b.firstPage || (reading.get(a.id) ?? 0) - (reading.get(b.id) ?? 0),
  );
}

/** The parts cut from `originalId` among `documents`, in page order (crops in reading order). */
export function partsOf(
  originalId: string,
  documents: readonly ({ id: string } & SplitFields)[],
): SplitPart[] {
  return orderParts(
    documents.flatMap((d): SplitPart[] =>
      d.splitFrom === originalId && d.splitFirstPage && d.splitLastPage
        ? [
            {
              id: d.id,
              firstPage: d.splitFirstPage,
              lastPage: d.splitLastPage,
              box: d.splitBox ?? null,
            },
          ]
        : [],
    ),
  );
}

/** The note under a batch row: "Split into 4 invoices" on the original, "Part 2 of 4 · page 2"
 * on a part, "Receipt 2 of 3" on a crop; null for any other document. */
export function splitNote(
  doc: { id: string; status: string } & SplitFields,
  documents: readonly ({ id: string } & SplitFields)[],
): string | null {
  if (doc.status === "split") return splitIntoLabel(partsOf(doc.id, documents).length);
  if (doc.splitFrom) return partOfLabel(doc.id, partsOf(doc.splitFrom, documents));
  return null;
}

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

const page = (value: unknown): number | null =>
  typeof value === "number" && Number.isInteger(value) && value >= 1 ? value : null;

/** The split columns of a document from the API. */
export function parseSplitFields(d: Record<string, unknown>): Required<SplitFields> {
  return {
    splitFrom: typeof d.split_from === "string" && d.split_from ? d.split_from : null,
    splitFirstPage: page(d.split_first_page),
    splitLastPage: page(d.split_last_page),
    splitBox: parseBox(d.split_box),
  };
}

/** `split_parts` of a document's detail, in page order (crops in reading order); rows that
 * don't fit are dropped. */
export function parseSplitParts(value: unknown): SplitPart[] {
  if (!Array.isArray(value)) return [];
  return orderParts(
    value.flatMap((row: unknown): SplitPart[] => {
      const p = record(row);
      const id = typeof p.id === "string" && p.id ? p.id : null;
      const firstPage = page(p.split_first_page);
      const lastPage = page(p.split_last_page);
      return id && firstPage && lastPage
        ? [{ id, firstPage, lastPage, box: parseBox(p.split_box) }]
        : [];
    }),
  );
}
