import { Download } from "lucide-react";

import { buttonVariants } from "@/components/ui/button";
import { EXPORT_OPTIONS, exportHref } from "@/lib/export";
import { cn } from "@/lib/utils";

/** Download everything as Excel or CSV (S-33.4). The files are built by the API. */
export function ExportData() {
  return (
    <div className="flex flex-col gap-3">
      <p className="text-sm text-muted-foreground">
        A sheet each for your monthly summary, invoices, line items, transactions, spend ledger,
        warranties and trips. Account numbers show the last 4 digits only.
      </p>
      <div className="flex flex-wrap gap-2">
        {EXPORT_OPTIONS.map((option) => (
          <a
            key={option.format}
            href={exportHref(option.format)}
            download
            title={option.hint}
            data-testid={`export-${option.format}`}
            className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
          >
            <Download aria-hidden />
            {option.label}
          </a>
        ))}
      </div>
    </div>
  );
}
