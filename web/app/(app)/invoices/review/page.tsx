import { Suspense } from "react";
import type { Metadata } from "next";

import { ReviewQueue } from "@/components/invoices/review-queue";
import { requireUser } from "@/lib/auth";

export const metadata: Metadata = { title: "Review · Invoice 360" };

export default function ReviewPage() {
  return (
    <Suspense>
      <Review />
    </Suspense>
  );
}

// The role decides whether "Reprocess with…" shows; the API checks it again.
async function Review() {
  const user = await requireUser();
  return <ReviewQueue isAdmin={user.role === "admin"} />;
}
