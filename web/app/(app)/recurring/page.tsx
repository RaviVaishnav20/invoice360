import { Suspense } from "react";
import type { Metadata } from "next";

import { RecurringSpend } from "@/components/recurring/recurring-spend";

export const metadata: Metadata = { title: "Recurring · Invoice 360" };

export default function RecurringPage() {
  return (
    <Suspense>
      <RecurringSpend />
    </Suspense>
  );
}
