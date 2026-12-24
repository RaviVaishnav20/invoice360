import { Suspense } from "react";
import type { Metadata } from "next";

import { EmailReview } from "@/components/email/email-review";

export const metadata: Metadata = { title: "Email · Invoice 360" };

// The Email tab reads its view from the address (`?view=new`, S-32.3).
export default function EmailPage() {
  return (
    <Suspense>
      <EmailReview />
    </Suspense>
  );
}
