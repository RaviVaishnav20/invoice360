"use client";

import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ChevronLeft, ChevronRight, Loader2 } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { SortableHeader } from "@/components/ui/sortable-header";
import {
  budgetUsedPercent,
  failureReason,
  formatAiCost,
  getAiCosts,
  monthLabel,
  monthParam,
  parseAiCosts,
  parseBudgetInput,
  setAiBudget,
  stageName,
  type AiCosts,
  type FailedCalls,
  type UserCost,
} from "@/lib/ai-costs";
import { sortRows, type SortColumn, type SortKind } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

type CostRow = { key: string; name: string; costAed: string; calls: number };
const COST_KEYS = ["name", "calls", "cost"] as const;

const FAILURE_KEYS = ["stage", "model", "reason", "calls"] as const;
const FAILURE_SORT: Record<(typeof FAILURE_KEYS)[number], SortColumn<FailedCalls>> = {
  stage: { kind: "text", value: (f) => stageName(f.stage) },
  model: { kind: "text", value: (f) => f.model },
  reason: { kind: "text", value: (f) => failureReason(f) },
  calls: { kind: "number", value: (f) => f.calls },
};

const USER_KEYS = ["user", "cost", "documents", "average", "budget"] as const;
const USER_SORT: Record<(typeof USER_KEYS)[number], SortColumn<UserCost>> = {
  user: { kind: "text", value: (u) => u.displayName },
  cost: { kind: "number", value: (u) => u.costAed },
  documents: { kind: "number", value: (u) => u.documents },
  average: { kind: "number", value: (u) => u.avgPerDocumentAed },
  budget: { kind: "number", value: (u) => u.budgetAed },
};

/** `YYYY-MM` of the month `delta` months from `month` (`YYYY-MM-DD` or `YYYY-MM`). */
function shiftMonth(month: string, delta: number): string {
  const [year, number] = month.split("-").map(Number);
  const index = year * 12 + (number - 1) + delta;
  return `${Math.floor(index / 12)}-${String((index % 12) + 1).padStart(2, "0")}`;
}

/**
 * What AI costs (S-33.2): by user, stage, provider and month, the average per document, and each
 * user's monthly budget. Every figure is a sum of the AI call log. Once a user's budget is
 * reached their bulk and Gmail imports pause; single uploads go on.
 */
export function AiCostsSection({ onChanged }: { onChanged?: () => void }) {
  const [costs, setCosts] = useState<AiCosts | null>(null);
  const [month, setMonth] = useState<string | null>(null);
  const [latest, setLatest] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async (wanted: string | null) => {
    const result = await getAiCosts(wanted);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const parsed = parseAiCosts(result.data);
    setError(parsed ? null : "Couldn't read the AI costs.");
    setCosts(parsed);
    if (parsed && wanted === null) setLatest(monthParam(parsed.month));
  }, []);

  useEffect(() => {
    // Initial load from the API; state is set once the request resolves.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load(month);
  }, [load, month]);

  const shown = costs ? monthParam(costs.month) : null;
  const atLatest = shown !== null && shown === latest;

  return (
    <section
      id="ai-cost"
      aria-labelledby="ai-cost-heading"
      className="flex scroll-mt-20 flex-col gap-3"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="ai-cost-heading" className="text-base font-medium">
          AI cost
        </h2>
        <div className="flex items-center gap-1">
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label="Previous month"
            disabled={!shown}
            onClick={() => shown && setMonth(shiftMonth(shown, -1))}
          >
            <ChevronLeft aria-hidden />
          </Button>
          <span className="min-w-32 text-center text-sm tabular-nums" data-testid="ai-cost-month">
            {costs ? monthLabel(costs.month) : "…"}
          </span>
          <Button
            type="button"
            size="icon-sm"
            variant="ghost"
            aria-label="Next month"
            disabled={!shown || atLatest}
            onClick={() => shown && setMonth(shiftMonth(shown, 1))}
          >
            <ChevronRight aria-hidden />
          </Button>
        </div>
      </div>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}

      {costs === null ? (
        !error && <div aria-busy="true" className="h-40 animate-pulse rounded-xl bg-muted" />
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-2 sm:grid-cols-4" data-testid="ai-cost-totals">
            <Tile label="Total" value={formatAiCost(costs.costAed)}>
              USD {Number(costs.costUsd).toFixed(2)}
            </Tile>
            <Tile label="AI calls" value={costs.calls.toLocaleString("en-US")}>
              {costs.failedCalls > 0 ? `${costs.failedCalls} failed` : "None failed"}
            </Tile>
            <Tile label="Documents" value={costs.documents.toLocaleString("en-US")}>
              with AI calls
            </Tile>
            <Tile label="Per document" value={formatAiCost(costs.avgPerDocumentAed)}>
              on average
            </Tile>
          </dl>
          {costs.unpricedCalls > 0 && (
            <p className="text-xs text-muted-foreground" data-testid="ai-cost-unpriced">
              {costs.unpricedCalls} {costs.unpricedCalls === 1 ? "call has" : "calls have"} no
              price, so {costs.unpricedCalls === 1 ? "it isn't" : "they aren't"} counted. Add the
              model to LLM_PRICES.
            </p>
          )}

          <UserCosts
            users={costs.users}
            current={atLatest}
            onSaved={async () => {
              await load(month);
              onChanged?.();
            }}
          />

          <div className="grid gap-3 md:grid-cols-2">
            <CostTable
              caption="By stage"
              label="Stage"
              testId="ai-cost-stages"
              sortPrefix="stages-"
              rows={costs.stages.map((s) => ({ key: s.stage, name: stageName(s.stage), ...s }))}
            />
            <CostTable
              caption="By provider"
              label="Model"
              testId="ai-cost-providers"
              sortPrefix="models-"
              rows={costs.providers.map((p) => ({
                key: `${p.provider}/${p.model}`,
                name: `${p.model} (${p.provider === "gpt" ? "GPT" : "Claude"})`,
                ...p,
              }))}
            />
          </div>

          <CostTable
            caption="By month"
            label="Month"
            testId="ai-cost-months"
            sortPrefix="months-"
            nameKind="date"
            rows={[...costs.months].reverse().map((m) => ({
              key: m.month,
              name: monthLabel(m.month),
              ...m,
            }))}
          />

          {costs.failures.length > 0 && <FailedCallsTable failures={costs.failures} />}
        </>
      )}
    </section>
  );
}

function Tile({
  label,
  value,
  children,
}: {
  label: string;
  value: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-col gap-0.5 rounded-xl px-3 py-2.5 ring-1 ring-foreground/10">
      <dt className="text-xs text-muted-foreground">{label}</dt>
      <dd className="text-lg font-semibold tabular-nums">{value}</dd>
      <dd className="text-xs text-muted-foreground">{children}</dd>
    </div>
  );
}

function CostTable({
  caption,
  label,
  rows,
  testId,
  sortPrefix,
  nameKind = "text",
}: {
  caption: string;
  label: string;
  rows: CostRow[];
  testId: string;
  /** Keeps this table's sort apart from the others' in the URL. */
  sortPrefix: string;
  /** "date": the name column sorts by the row's key, a `YYYY-MM` month. */
  nameKind?: SortKind;
}) {
  const [sort, sortBy] = useUrlSort(COST_KEYS, sortPrefix);
  const header = { state: sort, onSort: sortBy };
  const columns: Record<(typeof COST_KEYS)[number], SortColumn<CostRow>> = {
    name: { kind: nameKind, value: (r) => (nameKind === "date" ? r.key : r.name) },
    calls: { kind: "number", value: (r) => r.calls },
    cost: { kind: "number", value: (r) => r.costAed },
  };
  return (
    <div className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">{caption}</h3>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" data-testid={testId}>
          <thead className="bg-muted/50 text-left">
            <tr>
              <SortableHeader
                {...header}
                label={label}
                sortKey="name"
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Calls"
                sortKey="calls"
                numeric
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Cost"
                sortKey="cost"
                numeric
                className="px-3 py-2 font-medium"
              />
            </tr>
          </thead>
          <tbody>
            {sortRows(rows, columns, sort).map((row) => (
              <tr key={row.key} className="border-t">
                <td className="px-3 py-2">{row.name}</td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {row.calls.toLocaleString("en-US")}
                </td>
                <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                  {formatAiCost(row.costAed)}
                </td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td colSpan={3} className="px-3 py-4 text-center text-muted-foreground">
                  No AI calls.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** Why the month's calls failed (S-34.23): the provider's error code, never its message. */
function FailedCallsTable({ failures }: { failures: FailedCalls[] }) {
  const [sort, sortBy] = useUrlSort(FAILURE_KEYS, "failures-");
  const header = { state: sort, onSort: sortBy };
  return (
    <div className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">Failed calls</h3>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" data-testid="ai-cost-failures">
          <thead className="bg-muted/50 text-left">
            <tr>
              <SortableHeader
                {...header}
                label="Stage"
                sortKey="stage"
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Model"
                sortKey="model"
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Reason"
                sortKey="reason"
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Calls"
                sortKey="calls"
                numeric
                className="px-3 py-2 font-medium"
              />
            </tr>
          </thead>
          <tbody>
            {sortRows(failures, FAILURE_SORT, sort).map((f) => (
              <tr
                key={`${f.stage}/${f.provider}/${f.model}/${f.status}/${f.httpStatus}/${f.errorCode}`}
                className="border-t"
              >
                <td className="px-3 py-2">{stageName(f.stage)}</td>
                <td className="px-3 py-2">{f.model}</td>
                <td className="px-3 py-2 font-mono text-xs">{failureReason(f)}</td>
                <td className="px-3 py-2 text-right tabular-nums">
                  {f.calls.toLocaleString("en-US")}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

function UserCosts({
  users,
  current,
  onSaved,
}: {
  users: UserCost[];
  current: boolean;
  onSaved: () => Promise<void>;
}) {
  const [sort, sortBy] = useUrlSort(USER_KEYS, "spenders-");
  const header = { state: sort, onSort: sortBy };
  return (
    <div className="flex flex-col gap-1.5">
      <h3 className="text-sm font-medium">By user</h3>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" data-testid="ai-cost-users">
          <thead className="bg-muted/50 text-left">
            <tr>
              <SortableHeader
                {...header}
                label="User"
                sortKey="user"
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Cost"
                sortKey="cost"
                numeric
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Documents"
                sortKey="documents"
                numeric
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Per document"
                sortKey="average"
                numeric
                className="px-3 py-2 font-medium"
              />
              <SortableHeader
                {...header}
                label="Monthly budget"
                sortKey="budget"
                className="px-3 py-2 font-medium"
              />
            </tr>
          </thead>
          <tbody>
            {sortRows(users, USER_SORT, sort).map((user) => (
              <tr
                key={user.userId ?? "system"}
                className="border-t align-top"
                data-testid="ai-cost-user"
              >
                <td className="px-3 py-2">
                  <span className="font-medium">{user.displayName}</span>
                  {user.pausedDocuments > 0 && (
                    <span className="block text-xs text-amber-700 dark:text-amber-400">
                      {user.pausedDocuments} paused
                    </span>
                  )}
                </td>
                <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                  {formatAiCost(user.costAed)}
                  <span className="block text-xs text-muted-foreground">
                    {user.calls.toLocaleString("en-US")} calls
                  </span>
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{user.documents}</td>
                <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                  {formatAiCost(user.avgPerDocumentAed)}
                </td>
                <td className="px-3 py-1.5">
                  {user.userId === null ? (
                    <span className="text-xs text-muted-foreground">Not a user</span>
                  ) : (
                    <BudgetField user={user} current={current} onSaved={onSaved} />
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        When a user reaches their budget, their bulk and Gmail imports pause until next month or
        until you raise it. Single uploads go on.
      </p>
    </div>
  );
}

function BudgetField({
  user,
  current,
  onSaved,
}: {
  user: UserCost;
  current: boolean;
  onSaved: () => Promise<void>;
}) {
  const saved = user.budgetAed ?? "";
  const [value, setValue] = useState(saved);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const used = budgetUsedPercent(user);

  useEffect(() => {
    // Show the saved value again after a reload.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setValue(saved);
  }, [saved]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const parsed = parseBudgetInput(value);
    if (!parsed.ok) {
      setProblem(parsed.message);
      return;
    }
    setBusy(true);
    setProblem(null);
    const result = await setAiBudget(user.userId ?? "", parsed.budget);
    setBusy(false);
    if (!result.ok) {
      setProblem(result.message);
      return;
    }
    await onSaved();
  }

  const changed = value.trim() !== saved;
  return (
    <form className="flex flex-col gap-1" onSubmit={(e) => void submit(e)}>
      <div className="flex items-center gap-1.5">
        <span className="text-xs text-muted-foreground">AED</span>
        <Input
          value={value}
          onChange={(e) => setValue(e.target.value)}
          inputMode="decimal"
          placeholder="No cap"
          aria-label={`Monthly AI budget for ${user.displayName}, in AED`}
          aria-invalid={problem !== null}
          className="h-7 w-24 tabular-nums"
          data-testid="ai-budget-input"
        />
        <Button
          type="submit"
          size="sm"
          variant="outline"
          disabled={busy || !changed}
          data-testid="ai-budget-save"
        >
          {busy && <Loader2 className="animate-spin" aria-hidden />}
          Save
        </Button>
      </div>
      {problem ? (
        <span role="alert" className="text-xs text-destructive">
          {problem}
        </span>
      ) : (
        used !== null &&
        current && (
          <span
            className={cn(
              "text-xs",
              user.budgetReached
                ? "font-medium text-destructive"
                : used >= 80
                  ? "text-amber-700 dark:text-amber-400"
                  : "text-muted-foreground",
            )}
            data-testid="ai-budget-used"
          >
            {user.budgetReached ? "Reached: imports paused" : `${used}% used`}
          </span>
        )
      )}
    </form>
  );
}
