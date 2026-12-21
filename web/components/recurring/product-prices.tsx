"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { ChevronLeft } from "lucide-react";

import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { NumberCard, Panel } from "@/components/overview/panels";
import { PriceChart } from "@/components/recurring/price-chart";
import { callApi } from "@/lib/api";
import { formatInvoiceDate } from "@/lib/invoices";
import { shownAmount } from "@/lib/overview";
import {
  parseProductPrices,
  perUnit,
  priceExtremes,
  productPricesPath,
  purchasesLabel,
  storeLabel,
  unitWord,
  vsCheapestLabel,
  type PricePoint,
  type ProductPrices as Prices,
} from "@/lib/recurring";

/**
 * One product's prices (S-21.2): the price per litre, kg or piece over the last 12 months, and
 * which store sold it cheaper over the last 90 days. Every price is worked out by the API.
 */
export function ProductPrices() {
  const { id } = useParams<{ id: string }>();
  const [data, setData] = useState<Prices | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", productPricesPath(id)).then((result) => {
      if (!live) return;
      if (result.ok) {
        setData(parseProductPrices(result.data));
        setError(null);
      } else {
        setError(result.message);
      }
    });
    return () => {
      live = false;
    };
  }, [id]);

  return (
    <div className="flex flex-col gap-4" aria-busy={data === null && error === null}>
      <Link
        href="/recurring"
        className="inline-flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground"
      >
        <ChevronLeft className="size-4" aria-hidden />
        Back to recurring
      </Link>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {!data && !error && <p className="text-sm text-muted-foreground">Loading…</p>}
      {data && <PricesView data={data} />}
    </div>
  );
}

function PricesView({ data }: { data: Prices }) {
  const currency = data.displayCurrency;
  const unit = data.unit;
  const extremes = priceExtremes(data.points);
  const note = (p: PricePoint) => `${storeLabel(p.merchant)} · ${formatInvoiceDate(p.date)}`;

  return (
    <>
      <div className="flex flex-col gap-1">
        <div className="flex flex-wrap items-center gap-3">
          <h1 className="text-xl font-semibold">{data.name}</h1>
          <DisplayCurrencyBadge currency={currency} />
        </div>
        <p className="text-sm text-muted-foreground">Price per {unitWord(unit)}</p>
      </div>

      {extremes && (
        <div className="grid grid-cols-2 gap-3 lg:grid-cols-3">
          <NumberCard
            label={`Latest, per ${unitWord(unit)}`}
            value={extremes.latest.unitPrice}
            currency={currency}
            note={note(extremes.latest)}
            testId="card-latest"
            className="col-span-2 lg:col-span-1"
          />
          <NumberCard
            label="Lowest in 12 months"
            value={extremes.lowest.unitPrice}
            currency={currency}
            note={note(extremes.lowest)}
            testId="card-lowest"
          />
          <NumberCard
            label="Highest in 12 months"
            value={extremes.highest.unitPrice}
            currency={currency}
            note={note(extremes.highest)}
            testId="card-highest"
          />
        </div>
      )}

      <Panel title="Price over the last 12 months" testId="price-trend">
        {data.points.length === 0 ? (
          <p className="text-sm text-muted-foreground">
            No purchases in the last 12 months with a size we can compare.
          </p>
        ) : (
          <PriceChart points={data.points} unit={unit} currency={currency} />
        )}
      </Panel>

      <Panel title="Stores, last 90 days" testId="stores">
        {data.stores.length === 0 ? (
          <p className="text-sm text-muted-foreground">Not bought in the last 90 days.</p>
        ) : (
          <ol className="divide-y text-sm">
            {data.stores.map((s, i) => (
              <li
                key={s.merchantId ?? "none"}
                className="flex items-center justify-between gap-3 py-2"
                data-testid="store"
              >
                <span className="flex min-w-0 items-center gap-3">
                  <span className="w-4 shrink-0 text-xs text-muted-foreground tabular-nums">
                    {i + 1}
                  </span>
                  <span className="min-w-0">
                    <span className="block truncate font-medium">{storeLabel(s.merchant)}</span>
                    <span className="text-xs text-muted-foreground">
                      {purchasesLabel(s.purchases)}
                    </span>
                  </span>
                </span>
                <span className="shrink-0 text-right">
                  <span className="block tabular-nums">
                    {perUnit(shownAmount(s.unitPrice, currency), unit)}
                  </span>
                  <span
                    className={
                      s.vsCheapestPct > 0
                        ? "text-xs text-muted-foreground"
                        : "text-xs font-medium text-green-700 dark:text-green-400"
                    }
                  >
                    {vsCheapestLabel(s.vsCheapestPct)}
                  </span>
                </span>
              </li>
            ))}
          </ol>
        )}
      </Panel>
    </>
  );
}
