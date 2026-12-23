import type { Metadata } from "next";

import { EmailReview } from "@/components/email/email-review";

export const metadata: Metadata = { title: "Email · Invoice 360" };

export default function EmailPage() {
  return <EmailReview />;
}
