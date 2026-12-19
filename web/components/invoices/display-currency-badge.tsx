import Link from "next/link";

/** Shows which display currency totals are in, when it isn't AED (S-12.3). Stored amounts stay in
 * AED; the badge links to Settings, where the currency is chosen. */
export function DisplayCurrencyBadge({ currency }: { currency: string }) {
  if (currency === "AED") return null;
  return (
    <Link
      href="/settings"
      data-testid="display-currency-badge"
      title="Totals are converted for display. Stored amounts stay in AED."
      className="rounded-full bg-sky-100 px-2.5 py-0.5 text-xs font-medium text-sky-800 hover:bg-sky-200 dark:bg-sky-950 dark:text-sky-200"
    >
      Shown in {currency}
    </Link>
  );
}
