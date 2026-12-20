import { formatWhen, type UserOverview } from "@/lib/admin";
import { formatMoney } from "@/lib/invoices";

/**
 * Each user's invoices (last 12 months), spend this month in AED, invoices to review and last
 * upload: the same figures as their own Overview (S-15.1). Spending only, never balances or
 * documents (architecture §13).
 */
export function UsersOverview({ rows }: { rows: UserOverview[] | null }) {
  return (
    <section aria-labelledby="overview-heading" className="flex flex-col gap-2">
      <h2 id="overview-heading" className="text-base font-medium">
        Users overview
      </h2>
      <div className="overflow-x-auto rounded-xl border">
        <table className="w-full text-sm" aria-busy={rows === null} data-testid="users-overview">
          <thead className="bg-muted/50 text-left">
            <tr>
              <th className="px-3 py-2 font-medium">User</th>
              <th className="px-3 py-2 text-right font-medium">Invoices</th>
              <th className="px-3 py-2 text-right font-medium">This month</th>
              <th className="px-3 py-2 text-right font-medium">Needs review</th>
              <th className="px-3 py-2 font-medium">Last upload</th>
            </tr>
          </thead>
          <tbody>
            {rows?.map((r) => (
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
              </tr>
            ))}
            {rows?.length === 0 && (
              <tr>
                <td colSpan={5} className="px-3 py-6 text-center text-muted-foreground">
                  No users yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <p className="text-xs text-muted-foreground">
        Invoices from the last 12 months, as on each user&apos;s Overview.
      </p>
    </section>
  );
}
