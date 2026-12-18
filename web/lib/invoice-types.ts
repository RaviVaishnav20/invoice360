// The admin's Invoice types tab (S-10.3): parsing the API's answers and small helpers for the
// list, the detail page, the diff view and "Test on sample".

export type TypeRow = {
  key: string;
  displayName: string;
  family: string;
  origin: string;
  status: string;
  activeVersion: number | null;
  documentsProcessed: number;
  recentDocuments: number;
  needsReviewPct: number | null;
  lastUsedAt: string | null;
};

export type TypeVersion = {
  id: string;
  version: number;
  prompt: string;
  schemaExt: Record<string, unknown> | null;
  source: string | null;
  evalScores: Record<string, unknown> | null;
  shadowResults: Record<string, unknown> | null;
  activation: string | null;
  isActive: boolean;
  activatedAt: string | null;
  rolledBackAt: string | null;
  /** Who rolled it back: "admin" or "watchdog" (S-11.4); null for older rollbacks. */
  rolledBackBy: string | null;
  createdAt: string;
};

export type TypeAlias = { id: string; alias: string };

export type TypeDetail = TypeRow & {
  country: string;
  category: string | null;
  docKind: string | null;
  versions: TypeVersion[];
  aliases: TypeAlias[];
};

export type VersionDiff = { prompt: string[]; schema: string[] };

export type Sample = {
  documentId: string;
  merchant: string | null;
  date: string | null;
  currency: string | null;
  grandTotal: string | null;
  typeKey: string | null;
  typeVersion: number | null;
};

export type TestResult =
  | { status: "pending" }
  | { status: "failed"; error: string }
  | {
      status: "done";
      version: number;
      promptVersion: string;
      repaired: boolean;
      output: Record<string, unknown>;
      current: Record<string, unknown> | null;
      currentPromptVersion: string | null;
      validationPassed: boolean | null;
      failedFields: string[];
    };

type Obj = Record<string, unknown>;

const isObj = (v: unknown): v is Obj => typeof v === "object" && v !== null && !Array.isArray(v);
const str = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const objOrNull = (v: unknown): Obj | null => (isObj(v) ? v : null);

function toRow(t: Obj): TypeRow | null {
  if (typeof t.key !== "string" || !t.key) return null;
  return {
    key: t.key,
    displayName: String(t.display_name ?? t.key),
    family: String(t.family ?? ""),
    origin: String(t.origin ?? ""),
    status: String(t.status ?? ""),
    activeVersion: num(t.active_version),
    documentsProcessed: num(t.documents_processed) ?? 0,
    recentDocuments: num(t.recent_documents) ?? 0,
    needsReviewPct: num(t.needs_review_pct),
    lastUsedAt: str(t.last_used_at),
  };
}

/** `GET /admin/types` → TypeRow[]; rows that don't fit are dropped. */
export function parseTypes(body: unknown): TypeRow[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((t) => {
    const row = isObj(t) ? toRow(t) : null;
    return row ? [row] : [];
  });
}

function toVersion(v: unknown): TypeVersion[] {
  if (!isObj(v) || typeof v.id !== "string" || num(v.version) === null) return [];
  return [
    {
      id: v.id,
      version: v.version as number,
      prompt: String(v.prompt ?? ""),
      schemaExt: objOrNull(v.schema_ext),
      source: str(v.source),
      evalScores: objOrNull(v.eval_scores),
      shadowResults: objOrNull(v.shadow_results),
      activation: str(v.activation),
      isActive: v.is_active === true,
      activatedAt: str(v.activated_at),
      rolledBackAt: str(v.rolled_back_at),
      rolledBackBy: isObj(v.rollback_reason) ? str(v.rollback_reason.by) : null,
      createdAt: String(v.created_at ?? ""),
    },
  ];
}

/** `GET /admin/types/{key}` → TypeDetail, or null when the answer doesn't fit. */
export function parseTypeDetail(body: unknown): TypeDetail | null {
  if (!isObj(body)) return null;
  const row = toRow(body);
  if (!row) return null;
  const versions = Array.isArray(body.versions) ? body.versions.flatMap(toVersion) : [];
  const aliases = Array.isArray(body.aliases)
    ? body.aliases.flatMap((a) =>
        isObj(a) && typeof a.id === "string" && typeof a.alias === "string"
          ? [{ id: a.id, alias: a.alias }]
          : [],
      )
    : [];
  return {
    ...row,
    country: String(body.country ?? ""),
    category: str(body.category),
    docKind: str(body.doc_kind),
    versions: versions.sort((a, b) => a.version - b.version),
    aliases,
  };
}

const lines = (v: unknown): string[] =>
  Array.isArray(v) ? v.filter((l): l is string => typeof l === "string") : [];

/** `GET /admin/types/{key}/diff` → VersionDiff. */
export function parseDiff(body: unknown): VersionDiff {
  return isObj(body)
    ? { prompt: lines(body.prompt), schema: lines(body.schema) }
    : { prompt: [], schema: [] };
}

/** `GET /admin/types/samples` → Sample[]. */
export function parseSamples(body: unknown): Sample[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((s) => {
    if (!isObj(s) || typeof s.document_id !== "string") return [];
    const total = s.grand_total;
    return [
      {
        documentId: s.document_id,
        merchant: str(s.merchant),
        date: str(s.date),
        currency: str(s.currency),
        grandTotal: typeof total === "string" || typeof total === "number" ? String(total) : null,
        typeKey: str(s.type_key),
        typeVersion: num(s.type_version),
      },
    ];
  });
}

/** `GET /admin/type-tests/{id}` → TestResult, or null when the answer doesn't fit. */
export function parseTestResult(body: unknown): TestResult | null {
  if (!isObj(body)) return null;
  if (body.status === "pending") return { status: "pending" };
  if (body.status === "failed") return { status: "failed", error: String(body.error ?? "Error") };
  if (body.status !== "done" || !isObj(body.output)) return null;
  const validation = objOrNull(body.validation);
  const fields = validation && isObj(validation.fields) ? Object.keys(validation.fields) : [];
  return {
    status: "done",
    version: num(body.version) ?? 0,
    promptVersion: String(body.prompt_version ?? ""),
    repaired: body.repaired === true,
    output: body.output,
    current: objOrNull(body.current),
    currentPromptVersion: str(body.current_prompt_version),
    validationPassed:
      validation && typeof validation.passed === "boolean" ? validation.passed : null,
    failedFields: fields.sort(),
  };
}

/** "12.5%", or "—" when there were no documents to count. */
export function formatPct(pct: number | null): string {
  if (pct === null) return "—";
  return `${Number.isInteger(pct) ? pct : pct.toFixed(1)}%`;
}

const ORIGIN_LABELS: Record<string, string> = {
  seed: "Seeded",
  generated: "Generated",
  manual: "Manual",
};

/** A generic fallback type (`generic.ae.grocery`): it always keeps an active version. */
export function isGenericType(key: string): boolean {
  return key.startsWith("generic.");
}

/** The list's "Active" column: a merchant type with no active version uses the generic one. */
export function activeVersionLabel(row: Pick<TypeRow, "key" | "activeVersion">): string {
  if (row.activeVersion !== null) return `v${row.activeVersion}`;
  return isGenericType(row.key) ? "None" : "Generic";
}

/** What a version's rollback looks like after it: "Rolled back" or "Rolled back by the watchdog". */
export function rolledBackLabel(by: string | null): string {
  return by === "watchdog" ? "Rolled back by the watchdog" : "Rolled back";
}

/** Whether the detail page offers Roll back, and what it goes back to. */
export function rollbackTarget(
  detail: Pick<TypeDetail, "key" | "versions">,
): { from: number; to: number | null } | null {
  const active = detail.versions.find((v) => v.isActive);
  if (!active) return null;
  const earlier = detail.versions.filter(
    (v) => v.version < active.version && v.rolledBackAt === null,
  );
  const to = earlier.at(-1)?.version ?? null;
  if (to === null && isGenericType(detail.key)) return null;
  return { from: active.version, to };
}

export function originLabel(origin: string): string {
  return ORIGIN_LABELS[origin] ?? origin;
}

const ACTIVATION_LABELS: Record<string, string> = {
  seed: "seeded",
  auto: "automatic",
  manual: "by an admin",
  rollback: "by rollback",
};

export function activationLabel(activation: string | null): string {
  return activation ? (ACTIVATION_LABELS[activation] ?? activation) : "";
}

export type DiffLineKind = "add" | "remove" | "hunk" | "header" | "same";

/** How to show one line of a unified diff. */
export function diffLineKind(line: string): DiffLineKind {
  if (line.startsWith("+++") || line.startsWith("---")) return "header";
  if (line.startsWith("@@")) return "hunk";
  if (line.startsWith("+")) return "add";
  if (line.startsWith("-")) return "remove";
  return "same";
}

/**
 * The extension schema typed in the editor: empty means none; anything else must be a JSON object.
 */
export function parseSchemaInput(
  text: string,
): { ok: true; value: Obj | null } | { ok: false; message: string } {
  if (!text.trim()) return { ok: true, value: null };
  try {
    const value: unknown = JSON.parse(text);
    if (!isObj(value)) return { ok: false, message: "The extension schema must be a JSON object." };
    return { ok: true, value };
  } catch {
    return { ok: false, message: "The extension schema isn't valid JSON." };
  }
}

/** A value flattened to `path → value` pairs: `line_items/0/qty`. Empty objects and lists count. */
export function flatten(value: unknown, prefix = ""): Map<string, unknown> {
  const out = new Map<string, unknown>();
  const walk = (v: unknown, path: string) => {
    if (Array.isArray(v) && v.length)
      v.forEach((item, i) => walk(item, path ? `${path}/${i}` : `${i}`));
    else if (isObj(v) && Object.keys(v).length)
      Object.entries(v).forEach(([k, item]) => walk(item, path ? `${path}/${k}` : k));
    else if (path) out.set(path, v); // an empty top-level value has no fields
  };
  walk(value, prefix);
  return out;
}

export type FieldChange = { path: string; before: unknown; after: unknown };

/** Fields whose value differs between the current extraction and a test's output, in path order. */
export function changedFields(current: unknown, output: unknown): FieldChange[] {
  const a = flatten(current ?? {});
  const b = flatten(output ?? {});
  const paths = new Set([...a.keys(), ...b.keys()]);
  return [...paths]
    .filter((p) => JSON.stringify(a.get(p) ?? null) !== JSON.stringify(b.get(p) ?? null))
    .sort((x, y) => x.localeCompare(y, undefined, { numeric: true }))
    .map((path) => ({ path, before: a.get(path) ?? null, after: b.get(path) ?? null }));
}

/** A field value for the comparison table: "—" for none. */
export function showValue(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}
