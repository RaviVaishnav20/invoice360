// The admin's AI cost page and per-user budgets (S-33.2): `GET /admin/ai-costs` and
// `PUT /admin/users/{id}/ai-budget`. Amounts stay strings (exact decimals from the API).

import { callApi, type ApiResult } from "@/lib/api";

export type CostSlice = { costAed: string; calls: number };

export type UserCost = CostSlice & {
  /** null: system calls, made for no user (such as type generation). */
  userId: string | null;
  displayName: string;
  email: string | null;
  documents: number;
  avgPerDocumentAed: string | null;
  budgetAed: string | null;
  budgetReached: boolean;
  pausedDocuments: number;
};

/** Failed calls of one kind in the month, with the provider's error code only (S-34.23). */
export type FailedCalls = {
  stage: string;
  provider: string;
  model: string;
  status: string;
  httpStatus: number | null;
  errorCode: string | null;
  calls: number;
  lastAt: string;
};

export type AiCosts = {
  /** The month's first day, `YYYY-MM-DD`. */
  month: string;
  costAed: string;
  costUsd: string;
  calls: number;
  failedCalls: number;
  /** Calls whose deployment has no price: counted, with no cost. */
  unpricedCalls: number;
  documents: number;
  avgPerDocumentAed: string | null;
  users: UserCost[];
  stages: (CostSlice & { stage: string })[];
  providers: (CostSlice & { provider: string; model: string })[];
  months: (CostSlice & { month: string })[];
  failures: FailedCalls[];
};

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};

const text = (value: unknown): string | null => (typeof value === "string" && value ? value : null);

const count = (value: unknown): number =>
  typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : 0;

const amount = (value: unknown): string =>
  typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value) ? value : "0";

const optionalAmount = (value: unknown): string | null =>
  typeof value === "string" && /^-?\d+(\.\d+)?$/.test(value) ? value : null;

const rows = (value: unknown): Record<string, unknown>[] =>
  Array.isArray(value) ? value.map(record) : [];

function slice(row: Record<string, unknown>): CostSlice {
  return { costAed: amount(row.cost_aed), calls: count(row.calls) };
}

/** `GET /admin/ai-costs` → AiCosts, or null when the body isn't one. */
export function parseAiCosts(body: unknown): AiCosts | null {
  const b = record(body);
  const month = text(b.month);
  if (!month) return null;
  return {
    month,
    costAed: amount(b.cost_aed),
    costUsd: amount(b.cost_usd),
    calls: count(b.calls),
    failedCalls: count(b.failed_calls),
    unpricedCalls: count(b.unpriced_calls),
    documents: count(b.documents),
    avgPerDocumentAed: optionalAmount(b.avg_per_document_aed),
    users: rows(b.users).map((u) => ({
      ...slice(u),
      userId: text(u.user_id),
      displayName: text(u.display_name) ?? "Unknown",
      email: text(u.email),
      documents: count(u.documents),
      avgPerDocumentAed: optionalAmount(u.avg_per_document_aed),
      budgetAed: optionalAmount(u.budget_aed),
      budgetReached: u.budget_reached === true,
      pausedDocuments: count(u.paused_documents),
    })),
    stages: rows(b.stages).flatMap((s) => {
      const stage = text(s.stage);
      return stage ? [{ ...slice(s), stage }] : [];
    }),
    providers: rows(b.providers).flatMap((p) => {
      const provider = text(p.provider);
      return provider ? [{ ...slice(p), provider, model: text(p.model) ?? "" }] : [];
    }),
    months: rows(b.months).flatMap((m) => {
      const first = text(m.month);
      return first ? [{ ...slice(m), month: first }] : [];
    }),
    failures: rows(b.failures).flatMap((f) => {
      const stage = text(f.stage);
      const lastAt = text(f.last_at);
      if (!stage || !lastAt) return [];
      return [
        {
          stage,
          provider: text(f.provider) ?? "",
          model: text(f.model) ?? "",
          status: text(f.status) ?? "error",
          httpStatus: typeof f.http_status === "number" ? f.http_status : null,
          errorCode: text(f.error_code),
          calls: count(f.calls),
          lastAt,
        },
      ];
    }),
  };
}

/** Why calls failed, in a few words: the provider's code, else the HTTP status, else the status. */
export function failureReason(
  failure: Pick<FailedCalls, "status" | "httpStatus" | "errorCode">,
): string {
  const parts = [
    failure.errorCode,
    failure.httpStatus !== null ? `HTTP ${failure.httpStatus}` : null,
  ];
  const known = parts.filter((p): p is string => p !== null);
  return known.length ? known.join(" · ") : failure.status.replace(/_/g, " ");
}

/**
 * An AI cost in AED, rounded for reading: two decimals from AED 1 up, four below (a call costs a
 * fraction of a fils), "AED 0" for nothing.
 */
export function formatAiCost(aed: string | null): string {
  if (aed === null) return "—";
  const value = Number(aed);
  if (!Number.isFinite(value)) return `AED ${aed}`;
  if (value === 0) return "AED 0";
  const digits = Math.abs(value) >= 1 ? 2 : 4;
  return `AED ${value.toLocaleString("en-US", {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  })}`;
}

/** How much of the budget is used, 0 to 100 and more; null with no budget. */
export function budgetUsedPercent(user: Pick<UserCost, "costAed" | "budgetAed">): number | null {
  if (user.budgetAed === null) return null;
  const budget = Number(user.budgetAed);
  if (!(budget > 0)) return null;
  return Math.round((Number(user.costAed) / budget) * 100);
}

/** "December 2026" for `2026-12-01`. */
export function monthLabel(month: string): string {
  const [year, number] = month.split("-").map(Number);
  if (!year || !number) return month;
  return new Date(Date.UTC(year, number - 1, 1)).toLocaleString("en-GB", {
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
}

/** `YYYY-MM` of a month's first day `YYYY-MM-DD`. */
export function monthParam(month: string): string {
  return month.slice(0, 7);
}

/** The pipeline stage as the admin reads it. */
const STAGE_NAMES: Readonly<Record<string, string>> = {
  triage: "Classifying",
  extract: "Reading invoices",
  email_label: "Gmail quick read",
  item_category: "Item categories",
  product_match: "Product matching",
  merchant: "Merchant names",
  txn_type: "Transaction types",
  statement_identify: "Statement accounts",
  statement_extract: "Reading statements",
  statement_columns: "Statement columns",
  generate_type: "New invoice types",
};

export function stageName(stage: string): string {
  return STAGE_NAMES[stage] ?? stage;
}

/**
 * The budget field's value → what to send: a positive amount with at most two decimals, null to
 * remove the cap (an empty field), or an error to show.
 */
export function parseBudgetInput(
  value: string,
): { ok: true; budget: string | null } | { ok: false; message: string } {
  const trimmed = value.trim().replace(/,/g, "");
  if (!trimmed) return { ok: true, budget: null };
  if (!/^\d{1,10}(\.\d{1,2})?$/.test(trimmed) || Number(trimmed) <= 0) {
    return { ok: false, message: "Enter an amount in AED above 0, or leave it empty for no cap." };
  }
  return { ok: true, budget: trimmed };
}

export function getAiCosts(month: string | null): Promise<ApiResult<unknown>> {
  const query = month ? `?month=${encodeURIComponent(month)}` : "";
  return callApi<unknown>("GET", `/admin/ai-costs${query}`);
}

export function setAiBudget(userId: string, budget: string | null): Promise<ApiResult<unknown>> {
  return callApi<unknown>("PUT", `/admin/users/${encodeURIComponent(userId)}/ai-budget`, {
    budget_aed: budget,
  });
}
