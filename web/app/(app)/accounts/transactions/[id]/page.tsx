import { Suspense } from "react";
import type { Metadata } from "next";

import { TransactionDetail } from "@/components/transactions/transaction-detail";

export const metadata: Metadata = { title: "Transaction · Invoice 360" };

// The transaction id is read from the URL inside the boundary (`useParams`), so the page shell
// stays instant.
export default function TransactionPage() {
  return (
    <Suspense>
      <TransactionDetail />
    </Suspense>
  );
}
