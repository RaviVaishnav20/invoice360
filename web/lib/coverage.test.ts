import { describe, expect, it } from "vitest";

import { gapLabel, gapMonths, monthLabel, parseCoverage, type CoverageGap } from "@/lib/coverage";

const gap = (
  start: string,
  end: string,
  status: CoverageGap["status"] = "missing",
): CoverageGap => ({
  start,
  end,
  status,
  months: 1,
});

describe("parseCoverage", () => {
  it("reads each account's months and gaps", () => {
    const [account] = parseCoverage([
      {
        account_id: "a1",
        months: [
          { month: "2026-01", status: "covered", days_covered: 31, days: 31 },
          { month: "2026-02", status: "partial", days_covered: 14, days: 28 },
          { month: "2026-13", status: "missing" },
          { month: "2026-03", status: "bogus" },
        ],
        gaps: [
          { start: "2026-02", end: "2026-02", status: "partial", months: 1 },
          { start: "2026-03", end: "2026-11", status: "missing", months: 9 },
          { start: "2026-01", end: "2026-01", status: "covered", months: 1 },
        ],
      },
    ]);
    expect(account.accountId).toBe("a1");
    expect(account.months).toEqual([
      { month: "2026-01", status: "covered", daysCovered: 31, days: 31 },
      { month: "2026-02", status: "partial", daysCovered: 14, days: 28 },
    ]);
    expect(account.gaps.map((g) => [g.start, g.end, g.status, g.months])).toEqual([
      ["2026-02", "2026-02", "partial", 1],
      ["2026-03", "2026-11", "missing", 9],
    ]);
  });

  it("skips anything that isn't an account's coverage", () => {
    expect(parseCoverage(null)).toEqual([]);
    expect(parseCoverage({ account_id: "a1" })).toEqual([]);
    expect(parseCoverage([{ months: [] }, { account_id: "a2" }])).toEqual([
      { accountId: "a2", months: [], gaps: [] },
    ]);
  });
});

describe("gaps in words", () => {
  it("names one month, a run in one year, and a run across years", () => {
    expect(monthLabel("2026-03")).toBe("Mar 2026");
    expect(gapMonths(gap("2026-03", "2026-03"))).toBe("Mar 2026");
    expect(gapMonths(gap("2026-03", "2026-11"))).toBe("Mar–Nov 2026");
    expect(gapMonths(gap("2025-12", "2026-02"))).toBe("Dec 2025 – Feb 2026");
  });

  it("says whether the months are missing or partly covered", () => {
    expect(gapLabel(gap("2026-03", "2026-11"))).toBe("Missing: Mar–Nov 2026");
    expect(gapLabel(gap("2026-01", "2026-01", "partial"))).toBe("Partly covered: Jan 2026");
  });
});
