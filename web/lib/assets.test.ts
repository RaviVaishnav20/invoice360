import { describe, expect, it } from "vitest";

import {
  assetChip,
  assetFiltersFromParams,
  assetFiltersToParams,
  assetHref,
  assetPrice,
  assetsBackHref,
  brandModel,
  filterAssets,
  parseAssetDetail,
  parseAssetList,
  periodLabel,
  photoErrorMessage,
  sourceLabel,
  warrantyBody,
  warrantyForm,
  warrantyFormProblem,
  type AssetRow,
} from "@/lib/assets";

const ROW = {
  id: "line-1",
  invoice_id: "inv-1",
  document_id: "doc-1",
  item: "MACBOOK AIR 13 M3 16GB",
  brand: null,
  model: null,
  product: "MacBook Air 13 M3",
  category: "Laptop",
  merchant: "Sharaf DG",
  date: "2026-05-02",
  currency: "AED",
  price: "4999.00",
  price_aed: "4999.00",
  status: "owned",
  status_on: null,
  warranty_status: "active",
  warranty_ends_on: "2027-05-02",
  warranty_source: "default",
  warranty_kind: "standard",
  serial_no: null,
  return_by: null,
  paid_with: null,
};

function row(overrides: Partial<AssetRow>): AssetRow {
  return { ...parseAssetList({ items: [ROW] }).items[0], ...overrides };
}

describe("parsing", () => {
  it("reads the list, keeping amounts as strings", () => {
    const list = parseAssetList({
      items: [ROW],
      counts: { active: 1, expiring: 0, expired: 2, none: 3 },
      expiring_days: 60,
    });
    expect(list.items[0]).toMatchObject({
      id: "line-1",
      documentId: "doc-1",
      priceAed: "4999.00",
      warrantyStatus: "active",
      warrantyKind: "standard",
      paidWith: null,
    });
    expect(list.counts).toEqual({ active: 1, expiring: 0, expired: 2, none: 3 });
    expect(list.expiringDays).toBe(60);
  });

  it("reads what paid for the item (S-28.3)", () => {
    const [item] = parseAssetList({
      items: [{ ...ROW, paid_with: [{ account: "Travel card ••4821", on: "2026-11-03" }] }],
    }).items;
    expect(item.paidWith).toBe("Travel card ••4821 on 3 Nov 2026");
  });

  it("falls back on unknown values", () => {
    const [item] = parseAssetList({
      items: [{ ...ROW, status: "lost", warranty_status: "??", warranty_kind: null }],
    }).items;
    expect(item.status).toBe("owned");
    expect(item.warrantyStatus).toBe("none");
    expect(item.warrantyKind).toBeNull();
    expect(parseAssetList(null).items).toEqual([]);
  });

  it("reads the detail with warranties and photos", () => {
    const detail = parseAssetDetail({
      ...ROW,
      invoice_no: "DEMO-00012",
      qty: "1",
      document_filename: "demo-invoice.pdf",
      warranties: [
        {
          kind: "standard",
          source: "user",
          period_months: 24,
          starts_on: "2026-05-02",
          ends_on: "2028-05-02",
          provider: "Apple",
          serial_no: "C02X",
          return_by: null,
        },
      ],
      photos: [{ id: "p1", filename: "card.jpg", width: 800, height: 600 }],
    });
    expect(detail.warranties[0]).toMatchObject({ periodMonths: 24, source: "user" });
    expect(detail.photos).toEqual([{ id: "p1", filename: "card.jpg", width: 800, height: 600 }]);
    expect(detail.documentFilename).toBe("demo-invoice.pdf");
  });
});

describe("labels", () => {
  it("shows the warranty status, or sold and disposed instead", () => {
    expect(assetChip(row({ warrantyStatus: "expiring" }))).toEqual({
      label: "Expiring soon",
      tone: "warn",
    });
    expect(assetChip(row({ warrantyStatus: "expired" })).tone).toBe("error");
    expect(assetChip(row({ warrantyStatus: "none" })).label).toBe("No warranty");
    expect(assetChip(row({ status: "sold" })).label).toBe("Sold");
    expect(assetChip(row({ status: "disposed" })).label).toBe("Disposed");
  });

  it("names the source", () => {
    expect(sourceLabel("invoice")).toBe("From invoice");
    expect(sourceLabel("default")).toBe("Category default");
    expect(sourceLabel("user")).toBe("Set by you");
    expect(sourceLabel(null)).toBe("-");
  });

  it("prefers brand and model, then the product", () => {
    const item = "MBA 13 M3";
    expect(brandModel({ item, brand: "Apple", model: "A3113", product: "MacBook" })).toBe(
      "Apple A3113",
    );
    expect(brandModel({ item, brand: null, model: null, product: "MacBook Air" })).toBe(
      "MacBook Air",
    );
    expect(brandModel({ item, brand: null, model: null, product: null })).toBe("");
  });

  it("leaves out a product name that only repeats the item", () => {
    expect(
      brandModel({ item: "IPHONE 16 128GB", brand: null, model: null, product: "Iphone 16 128Gb" }),
    ).toBe("");
  });

  it("says periods in years when they are whole", () => {
    expect(periodLabel(12)).toBe("1 year");
    expect(periodLabel(24)).toBe("2 years");
    expect(periodLabel(18)).toBe("18 months");
    expect(periodLabel(1)).toBe("1 month");
  });
});

describe("price", () => {
  it("shows AED first and the original next to it (S-34.3)", () => {
    expect(assetPrice(row({ currency: "INR", price: "45502.00", priceAed: "2019.53" }))).toBe(
      "AED 2,019.53 · ₹45,502",
    );
    expect(assetPrice(row({}))).toBe("AED 4,999.00");
  });

  it("shows the original amount when there is no AED rate yet, and a dash with no price", () => {
    expect(assetPrice(row({ currency: "INR", price: "45502.00", priceAed: null }))).toBe(
      "INR 45,502.00",
    );
    expect(assetPrice(row({ currency: "INR", price: null, priceAed: null }))).toBe("—");
  });
});

describe("filters", () => {
  const items = [
    row({ id: "a" }),
    row({ id: "b", warrantyStatus: "expired" }),
    row({ id: "c", status: "sold", warrantyStatus: "expired" }),
  ];

  it("shows owned items unless asked for all", () => {
    expect(filterAssets(items, { view: "owned", warranty: "" }).map((r) => r.id)).toEqual([
      "a",
      "b",
    ]);
    expect(filterAssets(items, { view: "all", warranty: "" })).toHaveLength(3);
  });

  it("filters by warranty status among owned items", () => {
    expect(filterAssets(items, { view: "all", warranty: "expired" }).map((r) => r.id)).toEqual([
      "b",
    ]);
  });

  it("round-trips through the URL and ignores junk", () => {
    const filters = { view: "all" as const, warranty: "expiring" as const };
    expect(assetFiltersFromParams(assetFiltersToParams(filters))).toEqual(filters);
    expect(assetFiltersFromParams(new URLSearchParams("view=x&warranty=bad"))).toEqual({
      view: "owned",
      warranty: "",
    });
    expect(assetFiltersToParams({ view: "owned", warranty: "" }).toString()).toBe("");
  });

  it("links to the detail and back to the same list", () => {
    expect(assetHref("line 1", "view=all")).toBe("/assets/line%201?from=view%3Dall");
    expect(assetsBackHref("view=all&warranty=expired")).toBe("/assets?view=all&warranty=expired");
    expect(assetsBackHref("//evil.example")).toBe("/assets");
    expect(assetsBackHref(null)).toBe("/assets");
  });
});

describe("warranty form", () => {
  it("starts from the warranty, or 12 months from the purchase date", () => {
    expect(warrantyForm(undefined, "2026-05-02")).toEqual({
      periodMonths: "12",
      startsOn: "2026-05-02",
      provider: "",
      serialNo: "",
      returnBy: "",
    });
  });

  it("finds problems before saving", () => {
    const ok = warrantyForm(undefined, "2026-05-02");
    expect(warrantyFormProblem(ok)).toBeNull();
    expect(warrantyFormProblem({ ...ok, periodMonths: "0" })).toMatch(/1 to 600/);
    expect(warrantyFormProblem({ ...ok, periodMonths: "601" })).toMatch(/1 to 600/);
    expect(warrantyFormProblem({ ...ok, periodMonths: "1.5" })).toMatch(/1 to 600/);
    expect(warrantyFormProblem({ ...ok, startsOn: "" })).toBe("Enter the start date.");
    expect(warrantyFormProblem({ ...ok, provider: "x".repeat(201) })).toMatch(/200/);
  });

  it("sends trimmed values and nulls for empty ones", () => {
    expect(
      warrantyBody({
        periodMonths: "24",
        startsOn: "2026-05-02",
        provider: "  Apple ",
        serialNo: "",
        returnBy: "",
      }),
    ).toEqual({
      period_months: 24,
      starts_on: "2026-05-02",
      provider: "Apple",
      serial_no: null,
      return_by: null,
    });
  });
});

describe("photo errors", () => {
  it("shows the API's reason for a refused photo", () => {
    expect(photoErrorMessage(422, { detail: "An item can have up to 10 photos." })).toBe(
      "An item can have up to 10 photos.",
    );
    expect(photoErrorMessage(422, { detail: [{ msg: "field required" }] })).toMatch(/couldn't/);
    expect(photoErrorMessage(500, { detail: "Internal" })).toMatch(/couldn't/);
  });
});
