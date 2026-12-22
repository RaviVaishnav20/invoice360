// Which months each account's statements cover (S-25.5): parsing `GET /accounts/coverage` and
// putting the gaps into words.

export type MonthStatus = "covered" | "partial" | "missing";

export type CoverageMonth = {
  /** YYYY-MM */
  month: string;
  status: MonthStatus;
  daysCovered: number;
  days: number;
};

export type CoverageGap = {
  /** YYYY-MM, the first month of the run */
  start: string;
  /** YYYY-MM, the last month of the run */
  end: string;
  status: Exclude<MonthStatus, "covered">;
  months: number;
};

export type AccountCoverage = {
  accountId: string;
  months: CoverageMonth[];
  gaps: CoverageGap[];
};

export const COVERAGE_PATH = "/accounts/coverage";

const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;

const record = (value: unknown): Record<string, unknown> =>
  typeof value === "object" && value !== null ? (value as Record<string, unknown>) : {};
const month = (value: unknown): string | null =>
  typeof value === "string" && MONTH.test(value) ? value : null;
const status = (value: unknown): MonthStatus | null =>
  value === "covered" || value === "partial" || value === "missing" ? value : null;
const count = (value: unknown): number =>
  typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : 0;

function parseMonth(value: unknown): CoverageMonth | null {
  const r = record(value);
  const m = month(r.month);
  const s = status(r.status);
  if (!m || !s) return null;
  return { month: m, status: s, daysCovered: count(r.days_covered), days: count(r.days) };
}

function parseGap(value: unknown): CoverageGap | null {
  const r = record(value);
  const start = month(r.start);
  const end = month(r.end);
  const s = status(r.status);
  if (!start || !end || !s || s === "covered") return null;
  return { start, end, status: s, months: count(r.months) };
}

/** `GET /accounts/coverage` → one entry per account with a statement; anything else is skipped. */
export function parseCoverage(body: unknown): AccountCoverage[] {
  if (!Array.isArray(body)) return [];
  return body.flatMap((item) => {
    const r = record(item);
    if (typeof r.account_id !== "string" || !r.account_id) return [];
    const months = Array.isArray(r.months) ? r.months.map(parseMonth) : [];
    const gaps = Array.isArray(r.gaps) ? r.gaps.map(parseGap) : [];
    return [
      {
        accountId: r.account_id,
        months: months.filter((m): m is CoverageMonth => m !== null),
        gaps: gaps.filter((g): g is CoverageGap => g !== null),
      },
    ];
  });
}

function parts(value: string): [number, number] {
  const [year, m] = value.split("-").map(Number);
  return [year, m];
}

function name(value: string, withYear: boolean): string {
  const [year, m] = parts(value);
  return new Date(Date.UTC(year, m - 1, 1)).toLocaleDateString("en-GB", {
    month: "short",
    ...(withYear ? { year: "numeric" } : {}),
    timeZone: "UTC",
  });
}

/** "2026-03" → "Mar 2026". */
export function monthLabel(value: string): string {
  return name(value, true);
}

/** The months of a gap: "Mar 2026", "Mar–Nov 2026" or "Dec 2025 – Feb 2026". */
export function gapMonths(gap: CoverageGap): string {
  if (gap.start === gap.end) return monthLabel(gap.start);
  const sameYear = parts(gap.start)[0] === parts(gap.end)[0];
  return sameYear
    ? `${name(gap.start, false)}–${monthLabel(gap.end)}`
    : `${monthLabel(gap.start)} – ${monthLabel(gap.end)}`;
}

/** One gap in words: "Missing: Mar–Nov 2026" or "Partly covered: Jan 2026". */
export function gapLabel(gap: CoverageGap): string {
  return `${gap.status === "missing" ? "Missing" : "Partly covered"}: ${gapMonths(gap)}`;
}

export const STATUS_LABELS: Record<MonthStatus, string> = {
  covered: "Covered",
  partial: "Partly covered",
  missing: "Missing",
};
