import { Suspense } from "react";
import type { Metadata } from "next";

import { InvoiceDetail } from "@/components/invoices/invoice-detail";

export const metadata: Metadata = { title: "Invoice · Invoice 360" };

// The invoice id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function InvoicePage() {
  return (
    <Suspense>
      <InvoiceDetail />
    </Suspense>
  );
}
