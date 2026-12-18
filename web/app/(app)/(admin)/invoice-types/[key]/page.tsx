import { Suspense } from "react";
import type { Metadata } from "next";

import { TypeDetailView } from "@/components/invoice-types/type-detail";

export const metadata: Metadata = { title: "Invoice type · Invoice 360" };

// The type key is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function InvoiceTypePage() {
  return (
    <Suspense>
      <TypeDetailView />
    </Suspense>
  );
}
