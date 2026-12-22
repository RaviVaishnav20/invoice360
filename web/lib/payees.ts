// Payees (S-27.3): the people and businesses the user sends money to, and whether money sent to
// them counts as spending under "Transfers to others". Parsing the API's answers, labels and the
// form checks.

export const PAYEES_PATH = "/payees";
export const MAX_NAME = 100;
export const MAX_PATTERN = 255;

export const PAYEE_KINDS = ["friend", "family", "own", "merchant"] as const;
export type PayeeKind = (typeof PAYEE_KINDS)[number];

export const PAYEE_KIND_LABELS: Record<PayeeKind, string> = {
  friend: "Friend",
  family: "Family",
  own: "My own account",
  merchant: "Business",
};

export type Payee = {
  id: string;
  name: string;
  pattern: string;
  kind: PayeeKind;
  countsAsSpend: boolean;
};

const isKind = (value: unknown): value is PayeeKind =>
  typeof value === "string" && (PAYEE_KINDS as readonly string[]).includes(value);

export function parsePayee(raw: unknown): Payee | null {
  const r = (raw ?? {}) as Record<string, unknown>;
  if (typeof r.id !== "string" || typeof r.name !== "string" || !isKind(r.kind)) return null;
  return {
    id: r.id,
    name: r.name,
    pattern: typeof r.pattern === "string" ? r.pattern : "",
    kind: r.kind,
    countsAsSpend: r.counts_as_spend === true,
  };
}

export function parsePayees(raw: unknown): Payee[] {
  return Array.isArray(raw) ? raw.map(parsePayee).filter((p): p is Payee => p !== null) : [];
}

/** Money to the user's own account isn't spending; to anyone else it is, unless switched off. */
export const countsByDefault = (kind: PayeeKind): boolean => kind !== "own";

/** The line under a payee's name: "Friend · Counted as spending". */
export function payeeDetails(p: Payee): string {
  return `${PAYEE_KIND_LABELS[p.kind]} · ${p.countsAsSpend ? "Counted as spending" : "Not counted"}`;
}

export type PayeeForm = {
  name: string;
  pattern: string;
  kind: PayeeKind;
  countsAsSpend: boolean;
};

export const emptyPayeeForm = (): PayeeForm => ({
  name: "",
  pattern: "",
  kind: "friend",
  countsAsSpend: true,
});

export const payeeForm = (p: Payee): PayeeForm => ({
  name: p.name,
  pattern: p.pattern,
  kind: p.kind,
  countsAsSpend: p.countsAsSpend,
});

export function payeeFormError(f: PayeeForm): string | null {
  if (!f.name.trim()) return "Enter a name.";
  if (!/[\p{L}\p{N}]/u.test(f.pattern.trim() || f.name)) {
    return "Enter a name or pattern with letters or numbers.";
  }
  return null;
}

export const toPayeeBody = (f: PayeeForm) => ({
  name: f.name.trim(),
  pattern: f.pattern.trim() || null,
  kind: f.kind,
  counts_as_spend: f.countsAsSpend,
});
