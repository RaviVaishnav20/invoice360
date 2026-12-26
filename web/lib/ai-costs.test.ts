import { describe, expect, it } from "vitest";

import {
  budgetUsedPercent,
  failureReason,
  formatAiCost,
  monthLabel,
  monthParam,
  parseAiCosts,
  parseBudgetInput,
  stageName,
} from "./ai-costs";

const body = {
  month: "2026-12-01",
  cost_aed: "12.000000",
  cost_usd: "3.267529",
  calls: 8,
  failed_calls: 1,
  unpriced_calls: 1,
  documents: 3,
  avg_per_document_aed: "2.583333",
  users: [
    {
      user_id: "u1",
      display_name: "Asha",
      email: "asha@example.com",
      cost_aed: "5.000000",
      calls: 5,
      documents: 2,
      avg_per_document_aed: "2.375000",
      budget_aed: "4.00",
      budget_reached: true,
      paused_documents: 7,
    },
    {
      user_id: null,
      display_name: "System",
      email: null,
      cost_aed: "4.000000",
      calls: 1,
      documents: 0,
      avg_per_document_aed: null,
      budget_aed: null,
      budget_reached: false,
      paused_documents: 0,
    },
  ],
  stages: [{ stage: "extract", cost_aed: "6.500000", calls: 3 }, { cost_aed: "1" }],
  providers: [{ provider: "gpt", model: "gpt-6.1-terra", cost_aed: "10.000000", calls: 6 }],
  months: [{ month: "2026-11-01", cost_aed: "1.000000", calls: 1 }],
  failures: [
    {
      stage: "statement_extract",
      provider: "gpt",
      model: "gpt-6.1-terra",
      status: "refused",
      http_status: 400,
      error_code: "invalid_prompt",
      calls: 2,
      last_at: "2026-12-26T09:00:00Z",
    },
    { provider: "gpt", calls: 1 },
  ],
};

describe("parseAiCosts", () => {
  it("maps the API's figures, keeping amounts as exact strings", () => {
    const costs = parseAiCosts(body);
    expect(costs).toMatchObject({
      month: "2026-12-01",
      costAed: "12.000000",
      calls: 8,
      failedCalls: 1,
      unpricedCalls: 1,
      documents: 3,
      avgPerDocumentAed: "2.583333",
    });
    expect(costs?.users[0]).toEqual({
      userId: "u1",
      displayName: "Asha",
      email: "asha@example.com",
      costAed: "5.000000",
      calls: 5,
      documents: 2,
      avgPerDocumentAed: "2.375000",
      budgetAed: "4.00",
      budgetReached: true,
      pausedDocuments: 7,
    });
    expect(costs?.users[1]).toMatchObject({ userId: null, budgetAed: null });
    // A stage row without its name is dropped.
    expect(costs?.stages).toEqual([{ stage: "extract", costAed: "6.500000", calls: 3 }]);
    expect(costs?.providers[0]).toMatchObject({ provider: "gpt", model: "gpt-6.1-terra" });
    expect(costs?.months).toEqual([{ month: "2026-11-01", costAed: "1.000000", calls: 1 }]);
    // A failure row without its stage is dropped.
    expect(costs?.failures).toEqual([
      {
        stage: "statement_extract",
        provider: "gpt",
        model: "gpt-6.1-terra",
        status: "refused",
        httpStatus: 400,
        errorCode: "invalid_prompt",
        calls: 2,
        lastAt: "2026-12-26T09:00:00Z",
      },
    ]);
  });

  it("returns null for a body that isn't one, and zeros for missing figures", () => {
    expect(parseAiCosts(null)).toBeNull();
    expect(parseAiCosts({ calls: 3 })).toBeNull();
    expect(parseAiCosts({ month: "2026-12-01", cost_aed: 4.5 })).toMatchObject({
      costAed: "0",
      calls: 0,
      users: [],
      avgPerDocumentAed: null,
    });
  });
});

describe("failureReason", () => {
  it("names the provider's code and HTTP status, else the call's status", () => {
    expect(failureReason({ status: "refused", httpStatus: 400, errorCode: "content_filter" })).toBe(
      "content_filter · HTTP 400",
    );
    expect(failureReason({ status: "error", httpStatus: 503, errorCode: null })).toBe("HTTP 503");
    expect(failureReason({ status: "invalid_output", httpStatus: null, errorCode: null })).toBe(
      "invalid output",
    );
  });
});

describe("formatAiCost", () => {
  it.each([
    ["12.000000", "AED 12.00"],
    ["1234.5", "AED 1,234.50"],
    ["0.001924", "AED 0.0019"],
    ["0", "AED 0"],
    [null, "—"],
  ])("%s → %s", (value, text) => {
    expect(formatAiCost(value)).toBe(text);
  });
});

describe("budgetUsedPercent", () => {
  it("is the share of the budget spent, or null with no budget", () => {
    expect(budgetUsedPercent({ costAed: "3", budgetAed: "4.00" })).toBe(75);
    expect(budgetUsedPercent({ costAed: "5", budgetAed: "4" })).toBe(125);
    expect(budgetUsedPercent({ costAed: "5", budgetAed: null })).toBeNull();
  });
});

describe("parseBudgetInput", () => {
  it.each([
    ["25", "25"],
    [" 25.50 ", "25.50"],
    ["1,000", "1000"],
  ])("accepts %j", (value, budget) => {
    expect(parseBudgetInput(value)).toEqual({ ok: true, budget });
  });

  it("treats an empty field as no cap", () => {
    expect(parseBudgetInput("  ")).toEqual({ ok: true, budget: null });
  });

  it.each(["0", "-5", "abc", "1.234", "12345678901"])("refuses %j", (value) => {
    expect(parseBudgetInput(value).ok).toBe(false);
  });
});

describe("labels", () => {
  it("names months and stages", () => {
    expect(monthLabel("2026-12-01")).toBe("December 2026");
    expect(monthParam("2026-12-01")).toBe("2026-12");
    expect(stageName("extract")).toBe("Reading invoices");
    expect(stageName("something_new")).toBe("something_new");
  });
});
