import { Suspense } from "react";
import type { Metadata } from "next";

import { ContractDetail } from "@/components/contracts/contract-detail";

export const metadata: Metadata = { title: "Contract · Invoice 360" };

// The contract id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function ContractPage() {
  return (
    <Suspense>
      <ContractDetail />
    </Suspense>
  );
}
