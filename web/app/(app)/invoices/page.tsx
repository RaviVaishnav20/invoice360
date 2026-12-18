import { Suspense } from "react";
import type { Metadata } from "next";

import { InvoiceList } from "@/components/invoices/invoice-list";

export const metadata: Metadata = { title: "Invoices · Invoice 360" };

export default function InvoicesPage() {
  return (
    <Suspense>
      <InvoiceList />
    </Suspense>
  );
}
