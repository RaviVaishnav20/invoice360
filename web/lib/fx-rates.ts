// The admin's Exchange rates tab (S-12.1): parsing the API's answers and small helpers.

export type ManualRate = {
  id: string;
  currency: string;
  rateDate: string;
  /** AED per 1 unit of the currency, as the API sends it (a decimal string). */
  aedPerUnit: string;
  updatedAt: string;
};

export type FxOverview = {
  latestEcbDate: string | null;
  ecbCurrencies: string[];
  manual: ManualRate[];
};

export type ConvertedRate = {
  fromCurrency: string;
  toCurrency: string;
  on: string;
  rate: string;
  rateDate: string;
  source: string;
};

const str = (v: unknown): string =>
  typeof v === "string" || typeof v === "number" ? String(v) : "";

/** `GET /admin/fx-rates` → FxOverview; manual rows that don't fit are dropped. */
export function parseFxOverview(body: unknown): FxOverview {
  const b = (body ?? {}) as Record<string, unknown>;
  const manual = Array.isArray(b.manual) ? b.manual : [];
  return {
    latestEcbDate: typeof b.latest_ecb_date === "string" ? b.latest_ecb_date : null,
    ecbCurrencies: Array.isArray(b.ecb_currencies)
      ? b.ecb_currencies.filter((c): c is string => typeof c === "string")
      : [],
    manual: manual.flatMap((r: Record<string, unknown>) => {
      if (typeof r?.id !== "string" || typeof r.currency !== "string") return [];
      return [
        {
          id: r.id,
          currency: r.currency,
          rateDate: str(r.rate_date),
          aedPerUnit: str(r.aed_per_unit),
          updatedAt: str(r.updated_at),
        },
      ];
    }),
  };
}

/** `GET /admin/fx-rates/convert` → ConvertedRate, or null when the answer doesn't fit. */
export function parseConvertedRate(body: unknown): ConvertedRate | null {
  const b = (body ?? {}) as Record<string, unknown>;
  if (typeof b.from_currency !== "string" || typeof b.to_currency !== "string") return null;
  return {
    fromCurrency: b.from_currency,
    toCurrency: b.to_currency,
    on: str(b.on),
    rate: str(b.rate),
    rateDate: str(b.rate_date),
    source: str(b.source),
  };
}

/** "0.0132000000" → "0.0132": the stored scale without its trailing zeros. */
export function trimRate(value: string): string {
  if (!/^\d+\.\d+$/.test(value)) return value;
  return value.replace(/0+$/, "").replace(/\.$/, "");
}

/** "2024-03-08" → "8 Mar 2024" (a business date: no time zone shift). */
export function formatDay(iso: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(iso);
  if (!match) return iso;
  const date = new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3])));
  return date.toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
}

const SOURCES: Record<string, string> = {
  ecb: "ECB",
  manual: "entered by hand",
  peg: "fixed peg",
  "ecb+manual": "ECB and entered by hand",
};

/** "1 INR = 0.0443843655944 AED · rate of 8 Mar 2024 (ECB)". */
export function describeRate(r: ConvertedRate): string {
  const when = r.rateDate && r.rateDate !== r.on ? ` · rate of ${formatDay(r.rateDate)}` : "";
  return `1 ${r.fromCurrency} = ${trimRate(r.rate)} ${r.toCurrency}${when} (${SOURCES[r.source] ?? r.source})`;
}

/** True for a three-letter currency code, in any case. */
export function isCurrencyCode(value: string): boolean {
  return /^[A-Za-z]{3}$/.test(value.trim());
}
