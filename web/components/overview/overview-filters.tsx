"use client";

import { useMemo, useState, type ReactNode } from "react";

import { Button } from "@/components/ui/button";
import { FiltersButton } from "@/components/ui/filter-sheet";
import { Input } from "@/components/ui/input";
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  NO_EXCLUSIONS,
  categoryTree,
  exclusionSummary,
  hasExclusions,
  shownAmount,
  withDescendants,
  type Exclusions,
  type OverviewOptions,
} from "@/lib/overview";

const NONE = "none"; // uncategorised
const CASH = "cash"; // unaccounted cash
const NAME_PREFIX = "name:";

/**
 * What the Overview counts (S-34.4): leave out transfers, accounts and cards, categories and
 * merchants. Everything is ticked (counted) until the user leaves it out; each change applies at
 * once and goes into the URL. While viewing as a user only categories and merchants are offered
 * (§13).
 */
export function OverviewFilterBar({
  filters,
  options,
  optionsFailed,
  currency,
  viewing,
  onChange,
  range,
  rangeCount = 0,
}: {
  filters: Exclusions;
  options: OverviewOptions | null;
  optionsFailed: boolean;
  currency: string;
  viewing: boolean;
  onChange: (next: Exclusions) => void;
  /** The date range and country, shown in the panel on a phone only (S-35.8). */
  range?: ReactNode;
  rangeCount?: number;
}) {
  // The URL is the source of truth, but it updates after a navigation: show each change at once,
  // and take the URL's filters again whenever they change (a reload, Back, Clear filters).
  const [draft, setDraft] = useState(filters);
  const [seen, setSeen] = useState(filters);
  if (exclusionKey(filters) !== exclusionKey(seen)) {
    setSeen(filters);
    setDraft(filters);
  }
  const change = (next: Exclusions) => {
    setDraft(next);
    onChange(next);
  };
  const summary = exclusionSummary(draft);
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="overview-filters">
      <Sheet>
        <FilterSheet
          filters={draft}
          options={options}
          failed={optionsFailed}
          currency={currency}
          viewing={viewing}
          onChange={change}
          range={range}
          count={rangeCount + summary.length}
        />
      </Sheet>
      {summary.map((text) => (
        <span
          key={text}
          className="rounded-full bg-muted px-2 py-1 text-xs text-muted-foreground"
          data-testid="filter-chip"
        >
          {text}
        </span>
      ))}
      {hasExclusions(draft) && (
        <Button type="button" variant="ghost" onClick={() => change(NO_EXCLUSIONS)}>
          Clear filters
        </Button>
      )}
    </div>
  );
}

function FilterSheet({
  filters,
  options,
  failed,
  currency,
  viewing,
  onChange,
  range,
  count,
}: {
  filters: Exclusions;
  options: OverviewOptions | null;
  failed: boolean;
  currency: string;
  viewing: boolean;
  onChange: (next: Exclusions) => void;
  range?: ReactNode;
  count: number;
}) {
  return (
    <>
      <FiltersButton count={count} />
      <SheetContent className="sm:max-w-md" aria-describedby="overview-filters-description">
        <div className="border-b p-4 pr-12">
          <SheetTitle>What to count</SheetTitle>
          <SheetDescription id="overview-filters-description">
            Untick what the Overview should leave out.
          </SheetDescription>
        </div>
        <div className="flex flex-1 flex-col gap-6 overflow-y-auto p-4">
          {range && (
            <div className="sm:hidden" data-testid="filters-range">
              <Section title="Range">{range}</Section>
            </div>
          )}
          {failed && options === null ? (
            <p role="alert" className="text-sm text-destructive">
              Couldn&apos;t load the filters. Try again in a moment.
            </p>
          ) : options === null ? (
            <div aria-busy="true" className="h-24 animate-pulse rounded-md bg-muted" />
          ) : (
            <div className="flex flex-col gap-6">
              {!viewing && (
                <Section title="Transfers">
                  <CheckRow
                    label="Count transfers"
                    hint="Money sent to others, wallet top-ups and transfer costs"
                    checked={!filters.excludeTransfers}
                    onToggle={() =>
                      onChange({ ...filters, excludeTransfers: !filters.excludeTransfers })
                    }
                    testId="filter-transfers"
                  />
                </Section>
              )}
              {!viewing && options.accounts && (
                <Section title="Accounts and cards">
                  {options.accounts.map((a) => (
                    <CheckRow
                      key={a.key}
                      label={a.name}
                      checked={!filters.excludeAccounts.includes(a.key)}
                      onToggle={() =>
                        onChange({
                          ...filters,
                          excludeAccounts: toggled(filters.excludeAccounts, a.key),
                        })
                      }
                      testId="filter-account"
                    />
                  ))}
                </Section>
              )}
              <CategorySection options={options} filters={filters} onChange={onChange} />
              <MerchantSection
                options={options}
                filters={filters}
                currency={currency}
                onChange={onChange}
              />
            </div>
          )}
        </div>
        <div className="flex items-center justify-between gap-2 border-t p-4">
          <Button
            type="button"
            variant="ghost"
            disabled={!hasExclusions(filters)}
            onClick={() => onChange(NO_EXCLUSIONS)}
          >
            Clear filters
          </Button>
          <SheetClose render={<Button type="button">Done</Button>} />
        </div>
      </SheetContent>
    </>
  );
}

function CategorySection({
  options,
  filters,
  onChange,
}: {
  options: OverviewOptions;
  filters: Exclusions;
  onChange: (next: Exclusions) => void;
}) {
  const [query, setQuery] = useState("");
  const tree = useMemo(() => categoryTree(options.categories), [options.categories]);
  // A category under a left-out one is left out with it.
  const covered = useMemo(() => {
    const out = new Set<string>();
    for (const id of filters.excludeCategories) {
      for (const under of withDescendants(id, options.categories)) if (under !== id) out.add(under);
    }
    return out;
  }, [filters.excludeCategories, options.categories]);
  const q = query.trim().toLowerCase();
  const rows = [
    ...tree,
    { id: NONE, name: "Uncategorised", depth: 0 },
    { id: CASH, name: "Cash (unaccounted)", depth: 0 },
  ].filter((row) => !q || row.name.toLowerCase().includes(q));
  return (
    <Section title="Categories">
      <Input
        type="search"
        placeholder="Search categories"
        aria-label="Search categories"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        className="mb-1"
      />
      {rows.map((row) => {
        const under = covered.has(row.id);
        return (
          <CheckRow
            key={row.id}
            label={row.name}
            depth={q ? 0 : row.depth}
            checked={!under && !filters.excludeCategories.includes(row.id)}
            disabled={under}
            onToggle={() =>
              onChange({
                ...filters,
                // Leaving out a parent covers its children: they needn't be listed too.
                excludeCategories: toggled(filters.excludeCategories, row.id).filter(
                  (id) =>
                    id === row.id || !withDescendants(row.id, options.categories).includes(id),
                ),
              })
            }
            testId="filter-category"
          />
        );
      })}
      {rows.length === 0 && <NoMatch />}
    </Section>
  );
}

function MerchantSection({
  options,
  filters,
  currency,
  onChange,
}: {
  options: OverviewOptions;
  filters: Exclusions;
  currency: string;
  onChange: (next: Exclusions) => void;
}) {
  const [query, setQuery] = useState("");
  const known = new Set(options.merchants.map((m) => m.key));
  // A merchant left out that has no spend in this range still shows, so it can be ticked back.
  const others = filters.excludeMerchants
    .filter((key) => !known.has(key))
    .map((key) => ({
      key,
      name: key.startsWith(NAME_PREFIX) ? key.slice(NAME_PREFIX.length) : "Merchant not in range",
      amount: null,
    }));
  const all = [
    ...options.merchants.map((m) => ({
      key: m.key,
      name: m.name ?? "Unknown merchant",
      amount: m.amount,
    })),
    ...others,
  ];
  const q = query.trim().toLowerCase();
  const rows = all.filter((m) => !q || m.name.toLowerCase().includes(q));
  return (
    <Section title="Merchants">
      <Input
        type="search"
        placeholder="Search merchants"
        aria-label="Search merchants"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
        className="mb-1"
      />
      {rows.map((m) => (
        <CheckRow
          key={m.key}
          label={m.name}
          hint={m.amount ? shownAmount(m.amount, currency) : undefined}
          checked={!filters.excludeMerchants.includes(m.key)}
          onToggle={() =>
            onChange({ ...filters, excludeMerchants: toggled(filters.excludeMerchants, m.key) })
          }
          testId="filter-merchant"
        />
      ))}
      {rows.length === 0 && (all.length ? <NoMatch /> : <NoMatch text="No merchants in range." />)}
    </Section>
  );
}

function exclusionKey(filters: Exclusions): string {
  return JSON.stringify([
    filters.excludeTransfers,
    filters.excludeAccounts,
    filters.excludeCategories,
    filters.excludeMerchants,
  ]);
}

function toggled(list: string[], key: string): string[] {
  return list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <fieldset className="flex flex-col gap-1">
      <legend className="mb-2 text-sm font-semibold">{title}</legend>
      {children}
    </fieldset>
  );
}

function CheckRow({
  label,
  hint,
  checked,
  disabled = false,
  depth = 0,
  onToggle,
  testId,
}: {
  label: string;
  hint?: string;
  checked: boolean;
  disabled?: boolean;
  depth?: number;
  onToggle: () => void;
  testId: string;
}) {
  return (
    <label
      className="flex cursor-pointer items-start gap-2 rounded-md px-1 py-2 text-sm hover:bg-muted/50 has-disabled:cursor-default has-disabled:opacity-60"
      style={{ paddingLeft: `${0.25 + depth * 1.5}rem` }}
      data-testid={testId}
    >
      <input
        type="checkbox"
        className="mt-1 size-4 shrink-0"
        checked={checked}
        disabled={disabled}
        onChange={onToggle}
      />
      <span className="flex min-w-0 flex-1 items-baseline justify-between gap-2">
        <span className="truncate">{label}</span>
        {hint && <span className="shrink-0 text-xs text-muted-foreground">{hint}</span>}
      </span>
    </label>
  );
}

function NoMatch({ text = "Nothing matches." }: { text?: string }) {
  return <p className="px-1 text-sm text-muted-foreground">{text}</p>;
}
