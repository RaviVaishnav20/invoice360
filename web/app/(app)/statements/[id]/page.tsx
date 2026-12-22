import { Suspense } from "react";
import type { Metadata } from "next";

import { StatementReview } from "@/components/statements/statement-review";

export const metadata: Metadata = { title: "Statement · Invoice 360" };

// The statement id is read from the URL inside the boundary (`useParams`), so the page shell stays
// instant.
export default function StatementPage() {
  return (
    <Suspense>
      <StatementReview />
    </Suspense>
  );
}
