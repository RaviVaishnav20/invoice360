// A document whose pages held several bills, cut into one document per bill (S-34.11). The
// original is `split` and never counted; each part points at it with the pages it holds.

/** One part: its id and the pages of the original it holds, counted from 1. */
export type SplitPart = { id: string; firstPage: number; lastPage: number };

/** What a document says about a split: the original it was cut from, and the pages it holds. */
export type SplitFields = {
  splitFrom?: string | null;
  splitFirstPage?: number | null;
  splitLastPage?: number | null;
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

/** "Part 2 of 4 · page 2", on a part; null when it isn't among `parts`. */
export function partOfLabel(id: string, parts: readonly SplitPart[]): string | null {
  const i = parts.findIndex((p) => p.id === id);
  if (i < 0) return null;
  return `Part ${i + 1} of ${parts.length} · ${pagesLabel(parts[i])}`;
}

/** The parts cut from `originalId` among `documents`, in page order. */
export function partsOf(
  originalId: string,
  documents: readonly ({ id: string } & SplitFields)[],
): SplitPart[] {
  return documents
    .flatMap((d): SplitPart[] =>
      d.splitFrom === originalId && d.splitFirstPage && d.splitLastPage
        ? [{ id: d.id, firstPage: d.splitFirstPage, lastPage: d.splitLastPage }]
        : [],
    )
    .sort((a, b) => a.firstPage - b.firstPage);
}

/** The note under a batch row: "Split into 4 invoices" on the original, "Part 2 of 4 · page 2"
 * on a part; null for any other document. */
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
  };
}

/** `split_parts` of a document's detail, in page order; rows that don't fit are dropped. */
export function parseSplitParts(value: unknown): SplitPart[] {
  if (!Array.isArray(value)) return [];
  return value
    .flatMap((row: unknown): SplitPart[] => {
      const p = record(row);
      const id = typeof p.id === "string" && p.id ? p.id : null;
      const firstPage = page(p.split_first_page);
      const lastPage = page(p.split_last_page);
      return id && firstPage && lastPage ? [{ id, firstPage, lastPage }] : [];
    })
    .sort((a, b) => a.firstPage - b.firstPage);
}
