// What the user says a file is (S-34.21): picked on the Upload and Scan screens for the whole
// batch, remembered on this device, and changeable later with "Read again as…" in the document's
// panel. The API's `app.documents.kinds` has the same list.

export type UserKind = "invoice" | "statement" | "investment" | "travel" | "contract" | "other";

/** A choice on the picker: a kind, or "Detect automatically". */
export type KindChoice = UserKind | "auto";

export const KIND_STORAGE_KEY = "invoice360.upload-kind";

const LABELS: Record<UserKind, string> = {
  invoice: "Invoice or receipt",
  statement: "Bank or card statement",
  investment: "Investment statement",
  travel: "Flight or travel document",
  contract: "Contract",
  other: "Other",
};

const ALL: readonly UserKind[] = [
  "invoice",
  "statement",
  "investment",
  "travel",
  "contract",
  "other",
];

/** The kinds the user can pick, in order. Investment joins with S-34.22. */
const OFFERED: readonly UserKind[] = ["invoice", "statement", "travel", "contract", "other"];

/** The picker's options: "Detect automatically" first, then each kind offered. */
export const KIND_CHOICES: readonly { value: KindChoice; label: string }[] = [
  { value: "auto", label: "Detect automatically" },
  ...OFFERED.map((value) => ({ value, label: LABELS[value] })),
];

/** A kind as the API gives it, or null for "Detect automatically" or anything unknown. */
export function parseUserKind(value: unknown): UserKind | null {
  return typeof value === "string" && (ALL as readonly string[]).includes(value)
    ? (value as UserKind)
    : null;
}

/** A choice the picker offers, or "auto" for anything else (an old or hidden one). */
export function parseKindChoice(value: unknown): KindChoice {
  return typeof value === "string" && KIND_CHOICES.some((c) => c.value === value)
    ? (value as KindChoice)
    : "auto";
}

/** What the document panel says a kind is. */
export function kindLabel(kind: UserKind | null): string {
  return kind ? LABELS[kind] : "Detect automatically";
}

/** The kind to send with an upload: none for "Detect automatically". */
export function uploadKind(choice: KindChoice): UserKind | null {
  return choice === "auto" ? null : choice;
}

type Store = Pick<Storage, "getItem" | "setItem">;

/** The last choice made on this device; "auto" when none, or when storage is off. */
export function rememberedKind(store: Store | null): KindChoice {
  try {
    return parseKindChoice(store?.getItem(KIND_STORAGE_KEY));
  } catch {
    return "auto"; // storage can be off (private mode)
  }
}

/** Remember `choice` on this device for the next upload. Never fails. */
export function rememberKind(store: Store | null, choice: KindChoice): void {
  try {
    store?.setItem(KIND_STORAGE_KEY, choice);
  } catch {
    // storage can be off (private mode): the choice lasts until the page is left
  }
}
