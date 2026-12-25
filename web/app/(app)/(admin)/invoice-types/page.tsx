import { Suspense } from "react";
import type { Metadata } from "next";

import { TypeList } from "@/components/invoice-types/type-list";

export const metadata: Metadata = { title: "Invoice types · Invoice 360" };

export default function InvoiceTypesPage() {
  return (
    <Suspense>
      <TypeList />
    </Suspense>
  );
}
