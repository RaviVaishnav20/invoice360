import { Suspense } from "react";
import type { Metadata } from "next";

import { TransactionList } from "@/components/transactions/transaction-list";

export const metadata: Metadata = { title: "Transactions · Invoice 360" };

export default function TransactionsPage() {
  return (
    <Suspense>
      <TransactionList />
    </Suspense>
  );
}
