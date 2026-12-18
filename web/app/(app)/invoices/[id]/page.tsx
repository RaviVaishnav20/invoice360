import { Suspense } from "react";
import type { Metadata } from "next";

import { InvoiceDetail } from "@/components/invoices/invoice-detail";

export const metadata: Metadata = { title: "Invoice · Invoice 360" };

export default async function InvoicePage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return (
    <Suspense>
      <InvoiceDetail invoiceId={id} />
    </Suspense>
  );
}
