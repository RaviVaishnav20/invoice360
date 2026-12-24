import { describe, expect, it } from "vitest";

import {
  activeVersionLabel,
  canOverride,
  changedFields,
  diffLineKind,
  flatten,
  formatChange,
  formatPct,
  formatPoints,
  formatRatio,
  gateSummary,
  parseDiff,
  parseGate,
  parseSamples,
  parseSchemaInput,
  parseTestResult,
  parseTypeDetail,
  parseTypes,
  rollbackTarget,
  rolledBackLabel,
  showValue,
  testingGates,
  type TypeVersion,
} from "@/lib/invoice-types";

const row = {
  key: "amazon.ae.tax_invoice",
  display_name: "Amazon.ae tax invoice",
  family: "invoice",
  origin: "seed",
  status: "active",
  active_version: 1,
  documents_processed: 3,
  recent_documents: 2,
  needs_review_pct: 50,
  last_used_at: "2026-12-18T10:00:00Z",
};

describe("parseTypes", () => {
  it("reads rows and drops ones without a key", () => {
    const [t] = parseTypes([row, { display_name: "x" }, null]);
    expect(t).toMatchObject({
      key: "amazon.ae.tax_invoice",
      activeVersion: 1,
      documentsProcessed: 3,
      needsReviewPct: 50,
    });
    expect(parseTypes([row, {}])).toHaveLength(1);
    expect(parseTypes({})).toEqual([]);
  });

  it("keeps an unknown share as null", () => {
    const [t] = parseTypes([{ ...row, needs_review_pct: null, active_version: null }]);
    expect(t.needsReviewPct).toBeNull();
    expect(t.activeVersion).toBeNull();
  });
});

describe("parseTypeDetail", () => {
  it("sorts versions and reads aliases", () => {
    const detail = parseTypeDetail({
      ...row,
      country: "AE",
      category: "ecommerce",
      doc_kind: "tax_invoice",
      versions: [
        { id: "b", version: 2, prompt: "p2", schema_ext: null, is_active: false },
        { id: "a", version: 1, prompt: "p1", schema_ext: { type: "object" }, is_active: true },
        { version: 3 },
      ],
      aliases: [{ id: "x", alias: "Souq" }, { alias: "no id" }],
    });
    expect(detail?.versions.map((v) => v.version)).toEqual([1, 2]);
    expect(detail?.versions[0]).toMatchObject({ isActive: true, schemaExt: { type: "object" } });
    expect(detail?.aliases).toEqual([{ id: "x", alias: "Souq" }]);
  });

  it("is null for a bad answer", () => {
    expect(parseTypeDetail(null)).toBeNull();
    expect(parseTypeDetail({ versions: [] })).toBeNull();
  });
});

describe("parseDiff and diffLineKind", () => {
  it("reads lines and tells their kind", () => {
    const diff = parseDiff({ prompt: ["--- v1", "+++ v2", "@@ -1 +1 @@", "-a", "+b", " c", 3] });
    expect(diff.prompt.map(diffLineKind)).toEqual([
      "header",
      "header",
      "hunk",
      "remove",
      "add",
      "same",
    ]);
    expect(diff.schema).toEqual([]);
  });
});

describe("parseSamples", () => {
  it("reads samples", () => {
    const [s] = parseSamples([
      {
        document_id: "d1",
        merchant: "Amazon.ae",
        date: "2025-04-03",
        currency: "AED",
        grand_total: "200.00",
        type_key: "amazon.ae.tax_invoice",
        type_version: 1,
      },
      { merchant: "no id" },
    ]);
    expect(s).toMatchObject({ documentId: "d1", grandTotal: "200.00", typeVersion: 1 });
  });
});

describe("parseTestResult", () => {
  it("reads each status", () => {
    expect(parseTestResult({ status: "pending" })).toEqual({ status: "pending" });
    expect(parseTestResult({ status: "failed", error: "TimeoutError" })).toEqual({
      status: "failed",
      error: "TimeoutError",
    });
    const done = parseTestResult({
      status: "done",
      version: 2,
      prompt_version: "types/amazon.ae.tax_invoice/v2",
      repaired: false,
      output: { grand_total: "1.00" },
      current: { grand_total: "200.00" },
      validation: { passed: false, fields: { grand_total: [], subtotal: [] } },
    });
    expect(done).toMatchObject({
      status: "done",
      version: 2,
      validationPassed: false,
      failedFields: ["grand_total", "subtotal"],
    });
    expect(parseTestResult({ status: "done" })).toBeNull();
    expect(parseTestResult("x")).toBeNull();
  });
});

describe("formatPct", () => {
  it("shows a dash when nothing was counted", () => {
    expect(formatPct(null)).toBe("—");
    expect(formatPct(50)).toBe("50%");
    expect(formatPct(12.5)).toBe("12.5%");
  });
});

describe("parseSchemaInput", () => {
  it("accepts empty or an object and refuses the rest", () => {
    expect(parseSchemaInput("  ")).toEqual({ ok: true, value: null });
    expect(parseSchemaInput('{"type":"object"}')).toEqual({ ok: true, value: { type: "object" } });
    expect(parseSchemaInput("[1]")).toMatchObject({ ok: false });
    expect(parseSchemaInput("{oops")).toEqual({
      ok: false,
      message: "The extension schema isn't valid JSON.",
    });
  });
});

describe("flatten and changedFields", () => {
  it("flattens nested values to paths", () => {
    const flat = flatten({ a: 1, b: { c: [1, { d: null }] }, e: [] });
    expect([...flat.entries()]).toEqual([
      ["a", 1],
      ["b/c/0", 1],
      ["b/c/1/d", null],
      ["e", []],
    ]);
  });

  it("lists the fields that differ, in natural order", () => {
    const before = { grand_total: "200.00", line_items: [{ qty: 1 }, { qty: 2 }], merchant: "A" };
    const after = {
      grand_total: "1.00",
      line_items: [{ qty: 1 }, { qty: 3 }, { qty: 4 }],
      merchant: "A",
    };
    expect(changedFields(before, after)).toEqual([
      { path: "grand_total", before: "200.00", after: "1.00" },
      { path: "line_items/1/qty", before: 2, after: 3 },
      { path: "line_items/2/qty", before: null, after: 4 },
    ]);
    expect(changedFields(null, { a: 1 })).toEqual([{ path: "a", before: null, after: 1 }]);
  });

  it("shows values", () => {
    expect(showValue(null)).toBe("—");
    expect(showValue("x")).toBe("x");
    expect(showValue(2)).toBe("2");
  });
});

describe("rollback (S-11.4)", () => {
  const version = (n: number, extra: Partial<TypeVersion> = {}): TypeVersion => ({
    id: `v${n}`,
    version: n,
    prompt: "",
    schemaExt: null,
    source: null,
    evalScores: null,
    shadowResults: null,
    activation: null,
    isActive: false,
    activatedAt: null,
    rolledBackAt: null,
    rolledBackBy: null,
    createdAt: "",
    gate: null,
    ...extra,
  });
  const key = "spinneysae.ae.tax_invoice";

  it("goes back to the newest earlier version not rolled back", () => {
    const versions = [
      version(1),
      version(2, { rolledBackAt: "2026-12-18" }),
      version(3, { isActive: true }),
    ];
    expect(rollbackTarget({ key, versions })).toEqual({ from: 3, to: 1 });
  });

  it("goes back to generic when nothing is earlier, except for a generic type", () => {
    const versions = [version(1, { isActive: true })];
    expect(rollbackTarget({ key, versions })).toEqual({ from: 1, to: null });
    expect(rollbackTarget({ key: "generic.ae.grocery", versions })).toBeNull();
    expect(rollbackTarget({ key, versions: [version(1)] })).toBeNull();
  });

  it("labels the list and the history", () => {
    expect(activeVersionLabel({ key, activeVersion: 2 })).toBe("v2");
    expect(activeVersionLabel({ key, activeVersion: null })).toBe("Generic");
    expect(activeVersionLabel({ key: "generic.ae.grocery", activeVersion: null })).toBe("None");
    expect(rolledBackLabel("watchdog")).toBe("Rolled back by the watchdog");
    expect(rolledBackLabel("admin")).toBe("Rolled back");
    expect(rolledBackLabel(null)).toBe("Rolled back");
  });

  it("reads who rolled a version back", () => {
    const detail = parseTypeDetail({
      ...row,
      versions: [
        { id: "a", version: 1, rollback_reason: { by: "watchdog", bad: 6, window: 20 } },
        { id: "b", version: 2 },
      ],
    });
    expect(detail?.versions.map((v) => v.rolledBackBy)).toEqual(["watchdog", null]);
  });
});

const refusedGate = {
  id: "g1",
  status: "refused",
  baseline_version: 1,
  tolerance: "0.0200",
  scores: {
    documents: 4,
    failing: ["field_accuracy", "validators"],
    checks: [
      {
        name: "field_accuracy",
        label: "Field accuracy",
        baseline: 1,
        candidate: 0.8333,
        drop: 0.1667,
        failed: true,
      },
      {
        name: "line_items",
        label: "Line items",
        baseline: 1,
        candidate: 1,
        drop: 0,
        failed: false,
      },
      {
        name: "validators",
        label: "Validators passed",
        baseline: 1,
        candidate: 0.5,
        drop: 0.5,
        failed: true,
      },
      { name: "broken" },
    ],
  },
  error: null,
  override_reason: null,
  created_at: "2026-12-24T10:00:00Z",
  finished_at: "2026-12-24T10:01:00Z",
};

describe("regression gate (S-33.1)", () => {
  it("parses a gate and drops checks that don't fit", () => {
    const gate = parseGate(refusedGate);
    expect(gate).toMatchObject({
      status: "refused",
      baselineVersion: 1,
      tolerance: 0.02,
      documents: 4,
      failing: ["field_accuracy", "validators"],
    });
    expect(gate?.checks.map((c) => c.name)).toEqual(["field_accuracy", "line_items", "validators"]);
    expect(parseGate({ ...refusedGate, status: "odd" })).toBeNull();
    expect(parseGate(null)).toBeNull();
  });

  it("reads a version's gate", () => {
    const detail = parseTypeDetail({
      ...row,
      versions: [
        { id: "v2", version: 2, created_at: "x", gate: { ...refusedGate, status: "testing" } },
      ],
    });
    expect(detail?.versions[0].gate?.status).toBe("testing");
    expect(detail && testingGates(detail)).toEqual(["g1"]);
  });

  it("says what the test found", () => {
    const gate = parseGate(refusedGate)!;
    expect(gateSummary(gate)).toBe(
      "Not switched on: it scored lower on field accuracy, validators passed.",
    );
    expect(gateSummary({ ...gate, status: "passed" })).toBe(
      "Passed its test on 4 reviewed invoices.",
    );
    expect(
      gateSummary({
        ...gate,
        status: "untested",
        documents: 1,
        minDocuments: 3,
        untestedReason: "too_few_documents",
      }),
    ).toBe("Switched on untested: only 1 reviewed invoice, 3 needed.");
    expect(
      gateSummary({ ...gate, status: "untested", untestedReason: "not_an_invoice_type" }),
    ).toBe("Switched on untested: statement types aren't tested.");
    expect(gateSummary({ ...gate, status: "failed", error: "RuntimeError" })).toBe(
      "Not switched on: the test couldn't finish (RuntimeError).",
    );
    expect(gateSummary({ ...gate, status: "overridden", overrideReason: "v3 fixes it" })).toBe(
      "Switched on over its test: “v3 fixes it”.",
    );
  });

  it("formats ratios and changes", () => {
    expect(formatRatio(0.8333)).toBe("83.3%");
    expect(formatRatio(null)).toBe("—");
    expect(formatChange(0.1667)).toBe("−16.7 pts");
    expect(formatChange(-0.03)).toBe("+3.0 pts");
    expect(formatChange(0)).toBe("no change");
    expect(formatChange(null)).toBe("—");
    expect(formatPoints(0.02)).toBe("2 points");
    expect(formatPoints(0.015)).toBe("1.5 points");
    expect(formatPoints(0.01)).toBe("1 point");
  });

  it("offers an override only for a refused or failed version that isn't active", () => {
    const gate = parseGate(refusedGate);
    expect(canOverride({ gate, isActive: false })).toBe(true);
    expect(canOverride({ gate, isActive: true })).toBe(false);
    expect(canOverride({ gate: gate && { ...gate, status: "failed" }, isActive: false })).toBe(
      true,
    );
    expect(canOverride({ gate: gate && { ...gate, status: "passed" }, isActive: false })).toBe(
      false,
    );
    expect(canOverride({ gate: null, isActive: false })).toBe(false);
  });
});
