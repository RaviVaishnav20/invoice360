import { describe, expect, it } from "vitest";

import {
  describeRate,
  formatDay,
  isCurrencyCode,
  parseConvertedRate,
  parseFxOverview,
  trimRate,
} from "./fx-rates";

describe("parseFxOverview", () => {
  it("maps the API answer and drops rows that don't fit", () => {
    expect(
      parseFxOverview({
        latest_ecb_date: "2024-03-11",
        ecb_currencies: ["INR", 7, "USD"],
        manual: [
          {
            id: "r1",
            currency: "PKR",
            rate_date: "2024-03-08",
            aed_per_unit: "0.0132000000",
            updated_at: "2026-12-19T10:00:00Z",
          },
          { id: 2, currency: "XXX" },
        ],
      }),
    ).toEqual({
      latestEcbDate: "2024-03-11",
      ecbCurrencies: ["INR", "USD"],
      manual: [
        {
          id: "r1",
          currency: "PKR",
          rateDate: "2024-03-08",
          aedPerUnit: "0.0132000000",
          updatedAt: "2026-12-19T10:00:00Z",
        },
      ],
    });
  });

  it("copes with an empty or broken answer", () => {
    expect(parseFxOverview(null)).toEqual({ latestEcbDate: null, ecbCurrencies: [], manual: [] });
  });
});

describe("describeRate", () => {
  const rate = parseConvertedRate({
    from_currency: "INR",
    to_currency: "AED",
    on: "2024-03-09",
    rate: "0.0443843655944",
    rate_date: "2024-03-08",
    source: "ecb",
  });

  it("names the earlier day a weekend rate came from", () => {
    expect(rate && describeRate(rate)).toBe(
      "1 INR = 0.0443843655944 AED · rate of 8 Mar 2024 (ECB)",
    );
  });

  it("leaves out the date when the rate is the day's own", () => {
    expect(rate && describeRate({ ...rate, on: "2024-03-08", source: "manual" })).toBe(
      "1 INR = 0.0443843655944 AED (entered by hand)",
    );
  });

  it("returns null for an answer that doesn't fit", () => {
    expect(parseConvertedRate({ detail: "No rate" })).toBeNull();
  });
});

describe("helpers", () => {
  it("trims trailing zeros of a stored rate", () => {
    expect(trimRate("0.0132000000")).toBe("0.0132");
    expect(trimRate("4.0000000000")).toBe("4");
    expect(trimRate("12")).toBe("12");
  });

  it("formats a business date without shifting it", () => {
    expect(formatDay("2024-03-08")).toBe("8 Mar 2024");
    expect(formatDay("nope")).toBe("nope");
  });

  it("accepts three-letter currency codes only", () => {
    expect(isCurrencyCode("pkr")).toBe(true);
    expect(isCurrencyCode(" INR ")).toBe(true);
    expect(isCurrencyCode("RUPEE")).toBe(false);
    expect(isCurrencyCode("PK1")).toBe(false);
  });
});
