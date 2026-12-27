import { Eye } from "lucide-react";

import { Button } from "@/components/ui/button";
import { SortableHeader } from "@/components/ui/sortable-header";
import { formatWhen, type UserOverview } from "@/lib/admin";
import { formatMoney } from "@/lib/invoices";
import { sortRows, type SortColumn } from "@/lib/sort";
import { useUrlSort } from "@/lib/use-url-sort";

const SORT_KEYS = ["user", "invoices", "month", "review", "upload"] as const;
type SortKey = (typeof SORT_KEYS)[number];

const SORT: Record<SortKey, SortColumn<UserOverview>> = {
  user: { kind: "text", value: (r) => r.displayName },
  invoices: { kind: "number", value: (r) => r.invoiceCount },
  month: { kind: "number", value: (r) => r.spendThisMonthAed },
  review: { kind: "number", value: (r) => r.needsReview },
  upload: { kind: "date", value: (r) => r.lastUploadAt },
};

const COLUMNS: { key: SortKey; label: string; numeric?: boolean }[] = [
  { key: "user", label: "User" },
  { key: "invoices", label: "Invoices", numeric: true },
  { key: "month", label: "This month", numeric: true },
  { key: "review", label: "Needs review", numeric: true },
  { key: "upload", label: "Last upload" },
];

/**
 * Each user's invoices (last 12 months), spend this month in AED, invoices to review and last
 * upload: the same figures as their own Overview (S-15.1), less money sent to others (S-34.27).
 * Spending only, never balances or documents (architecture §13). "View as" opens a user's dashboard read-only (S-15.2).
 */
export function UsersOverview({
  rows,
  selfId,
  busyId,
  onViewAs,
}: {
  rows: UserOverview[] | null;
  selfId: string;
  busyId: string | null;
  onViewAs: (row: UserOverview) => void;
}) {
  const [sort, sortBy] = useUrlSort(SORT_KEYS, "users-");
  return (
    <section aria-labelledby="overview-heading" className="flex flex-col gap-2">
      <h2 id="overview-heading" className="text-base font-medium">
        Users overview
      </h2>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" aria-busy={rows === null} data-testid="users-overview">
          <thead className="bg-muted/50 text-left">
            <tr>
              {COLUMNS.map((col) => (
                <SortableHeader
                  key={col.key}
                  label={col.label}
                  sortKey={col.key}
                  state={sort}
                  onSort={sortBy}
                  numeric={col.numeric}
                  className="px-3 py-2 font-medium"
                />
              ))}
              <th className="px-3 py-2">
                <span className="sr-only">View as</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {sortRows(rows ?? [], SORT, sort).map((r) => (
              <tr key={r.id} className="border-t" data-testid="users-overview-row">
                <td className="px-3 py-2">
                  <span className="font-medium">{r.displayName}</span>
                  {r.isDemo && <span className="ml-2 text-xs text-muted-foreground">Demo</span>}
                  {r.status === "disabled" && (
                    <span className="ml-2 text-xs text-destructive">Disabled</span>
                  )}
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{r.invoiceCount}</td>
                <td className="px-3 py-2 text-right whitespace-nowrap tabular-nums">
                  {formatMoney(r.spendThisMonthAed, "AED")}
                </td>
                <td className="px-3 py-2 text-right tabular-nums">{r.needsReview}</td>
                <td className="px-3 py-2 whitespace-nowrap text-muted-foreground">
                  {r.lastUploadAt ? formatWhen(r.lastUploadAt) : "Never"}
                </td>
                <td className="px-3 py-1.5 text-right">
                  {r.id !== selfId && (
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={busyId !== null}
                      aria-label={`View as ${r.displayName}`}
                      onClick={() => onViewAs(r)}
                      data-testid="view-as"
                    >
                      <Eye aria-hidden />
                      View as
                    </Button>
                  )}
                </td>
              </tr>
            ))}
            {rows?.length === 0 && (
              <tr>
                <td colSpan={6} className="px-3 py-6 text-center text-muted-foreground">
                  No users yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Invoices from the last 12 months, as on each user&apos;s Overview. Money sent to others
        isn&apos;t included.
      </p>
    </section>
  );
}
