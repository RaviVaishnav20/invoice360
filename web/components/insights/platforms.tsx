"use client";

import { Panel } from "@/components/overview/panels";
import { countryLabel, shownAmount } from "@/lib/overview";
import { isComparison, originalLabel, visitsLabel, type Merchants } from "@/lib/insights";

/**
 * Platforms in Insights (S-23.1): spend on each platform (Amazon, Uber…) country by country, so
 * Amazon UAE and Amazon India sit side by side. Platforms in several countries come first.
 */
export function PlatformsPanel({ data, className }: { data: Merchants; className?: string }) {
  const currency = data.displayCurrency;
  return (
    <Panel title="Platforms" testId="insights-platforms" className={className}>
      {data.platforms.length === 0 ? (
        <p className="text-sm text-muted-foreground">
          No platform spending in this range. Amazon, Noon or Uber show here.
        </p>
      ) : (
        <ul className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto text-sm">
          {data.platforms.map((platform) => {
            const largest = Math.max(...platform.countries.map((c) => Number(c.spend.aed)), 0);
            return (
              <li key={platform.name} data-testid="platform">
                <div className="flex items-baseline justify-between gap-2">
                  <p className="min-w-0 truncate font-semibold">{platform.name}</p>
                  <p className="shrink-0 text-sm font-semibold whitespace-nowrap tabular-nums">
                    {shownAmount(platform.spend, currency)}
                  </p>
                </div>
                {isComparison(platform) || platform.countries.length === 0 ? null : (
                  <p className="text-xs text-muted-foreground">
                    {countryLabel(platform.countries[0].country)} ·{" "}
                    {visitsLabel(platform.visits, "order")}
                    {platform.average && ` · ${shownAmount(platform.average, currency)} average`}
                  </p>
                )}
                {isComparison(platform) && (
                  <ul className="mt-2 flex flex-col gap-row text-sm">
                    {platform.countries.map((row) => {
                      const width = largest > 0 ? (Number(row.spend.aed) / largest) * 100 : 0;
                      const original = originalLabel(row, currency);
                      return (
                        <li key={row.country ?? "unknown"} data-testid="platform-country">
                          <div className="flex items-baseline justify-between gap-2">
                            <span className="min-w-0 truncate">{countryLabel(row.country)}</span>
                            <span className="shrink-0 text-right whitespace-nowrap tabular-nums">
                              {shownAmount(row.spend, currency)}
                              {original && (
                                <span className="text-muted-foreground"> · {original}</span>
                              )}
                            </span>
                          </div>
                          <span className="mt-1 block h-2 rounded-full bg-muted" aria-hidden>
                            <span
                              className="block h-2 rounded-full bg-(--chart-2)"
                              style={{ width: `${Math.max(width, 1)}%` }}
                            />
                          </span>
                          <p className="mt-1 text-xs text-muted-foreground">
                            {visitsLabel(row.visits, "order")}
                            {row.average && ` · ${shownAmount(row.average, currency)} average`}
                          </p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}
