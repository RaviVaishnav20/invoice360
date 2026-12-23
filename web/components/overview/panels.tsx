import type { ReactNode } from "react";
import { cn } from "cn";

import { shownAmount, type Amount } from "@/lib/overview";

/** A headline amount: in the display currency, with AED below it when that differs. */
export function NumberCard({
  label,
  value,
  currency,
  note,
  testId,
  className,
}: {
  label: string;
  value: Amount;
  currency: string;
  note?: ReactNode;
  testId?: string;
  className?: string;
}) {
  const shown = shownAmount(value, currency);
  const aed = shownAmount(value, "AED");
  return (
    <div className={cn("rounded-xl border p-4", className)} data-testid={testId}>
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="mt-1 text-xl font-semibold whitespace-nowrap tabular-nums sm:text-2xl">
        {shown}
      </p>
      {shown !== aed && <p className="text-xs text-muted-foreground tabular-nums">{aed}</p>}
      {note && <p className="mt-1 text-xs text-muted-foreground">{note}</p>}
    </div>
  );
}

/** A titled, bordered section of a dashboard tab. */
export function Panel({
  title,
  children,
  testId,
  className,
}: {
  title: ReactNode;
  children: ReactNode;
  testId?: string;
  className?: string;
}) {
  return (
    <section
      className={cn("flex flex-col gap-3 rounded-xl border p-4", className)}
      data-testid={testId}
    >
      <h2 className="text-sm font-medium">{title}</h2>
      {children}
    </section>
  );
}
