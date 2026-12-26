import type { Metadata } from "next";

import { LoansPage } from "@/components/loans/loans-page";

export const metadata: Metadata = { title: "Loans · Invoice 360" };

export default function LoansRoute() {
  return <LoansPage />;
}
