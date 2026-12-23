import { DisplayCurrencyBadge } from "@/components/invoices/display-currency-badge";
import { StatusChip } from "@/components/upload/status-chip";
import { FIELD_LABELS, type InvoiceDetail as Detail } from "@/lib/invoice-detail";
import { formatInvoiceDate, formatRate, formatTotal } from "@/lib/invoices";
import { paymentTypeLabel } from "@/lib/payments";

/** The header fields an admin sees while viewing as a user: spending only, no card digits. How
 * it was paid is the payment type alone (S-28.3), never the account. */
const FIELDS = [
  "invoice_no",
  "order_no",
  "date",
  "country",
  "currency",
  "subtotal",
  "tax_total",
  "discount",
  "shipping",
  "grand_total",
] as const;

/** Line columns shown read-only (no HSN code, which the admin spending views leave out). */
const LINE_COLUMNS = [
  "description",
  "qty",
  "unit",
  "unit_price",
  "line_total",
  "tax_rate",
  "tax_amount",
] as const;

const NUMERIC: ReadonlySet<string> = new Set([
  "qty",
  "unit_price",
  "line_total",
  "tax_rate",
  "tax_amount",
]);

/**
 * One invoice, read-only, for an admin viewing as its owner (S-15.2): its spending fields and line
 * items with their categories. No document, form or edit actions; the API refuses changes anyway.
 */
export function InvoiceSummary({ detail }: { detail: Detail }) {
  const header = detail.header;
  return (
    <section className="flex max-w-4xl flex-col gap-4" data-testid="invoice-summary">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="min-w-0 truncate text-lg font-semibold" data-testid="invoice-title">
          {header.merchant ?? "Unknown merchant"}
        </h1>
        <StatusChip status={detail.status} />
        {detail.reviewStatus === "reviewed" && (
          <span className="text-xs text-muted-foreground">Reviewed</span>
        )}
      </div>
      <p className="-mt-2 text-sm" data-testid="invoice-total">
        <span className="font-medium">
          {formatTotal(header.grand_total, header.currency, detail.grandTotalAed, {
            currency: detail.displayCurrency,
            amount: detail.grandTotalDisplay,
          })}
        </span>
        {detail.fxRate && header.currency && header.currency !== "AED" && (
          <span className="ml-2 text-xs text-muted-foreground">
            1 {header.currency} = {formatRate(detail.fxRate)} AED
          </span>
        )}
        <span className="ml-2 align-middle">
          <DisplayCurrencyBadge currency={detail.displayCurrency} />
        </span>
      </p>

      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        {FIELDS.map((field) => (
          <div key={field} className="flex justify-between gap-3 border-b py-1">
            <dt className="text-muted-foreground">{FIELD_LABELS[field]}</dt>
            <dd className="text-right tabular-nums">
              {field === "date" ? formatInvoiceDate(header.date) : (header[field] ?? "—")}
            </dd>
          </div>
        ))}
        <div className="flex justify-between gap-3 border-b py-1">
          <dt className="text-muted-foreground">Paid with</dt>
          <dd className="text-right" data-testid="invoice-payment-type">
            {paymentTypeLabel(detail.paymentType) ?? "—"}
          </dd>
        </div>
      </dl>

      <section aria-labelledby="summary-lines-title" className="flex flex-col gap-2">
        <h2 id="summary-lines-title" className="text-sm font-medium">
          Line items
        </h2>
        <div className="overflow-x-auto rounded-lg border">
          <table className="w-full text-sm">
            <thead className="bg-muted/50 text-left text-xs text-muted-foreground">
              <tr>
                {LINE_COLUMNS.map((field) => (
                  <th key={field} scope="col" className="px-2 py-1.5 font-medium whitespace-nowrap">
                    {FIELD_LABELS[field]}
                  </th>
                ))}
                <th scope="col" className="px-2 py-1.5 font-medium">
                  Category
                </th>
              </tr>
            </thead>
            <tbody>
              {detail.lines.map((line) => (
                <tr key={line.id} className="border-t">
                  {LINE_COLUMNS.map((field) => (
                    <td
                      key={field}
                      className={
                        NUMERIC.has(field) ? "px-2 py-1.5 text-right tabular-nums" : "px-2 py-1.5"
                      }
                    >
                      {line[field] ?? "—"}
                    </td>
                  ))}
                  <td className="px-2 py-1.5 text-muted-foreground">
                    {line.category ?? "Uncategorised"}
                  </td>
                </tr>
              ))}
              {detail.lines.length === 0 && (
                <tr>
                  <td
                    colSpan={LINE_COLUMNS.length + 1}
                    className="px-2 py-4 text-center text-muted-foreground"
                  >
                    No line items.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </section>
    </section>
  );
}
