import { Suspense } from "react";
import type { Metadata } from "next";

import { AccountsTab } from "@/components/accounts/accounts-tab";

export const metadata: Metadata = { title: "Accounts · Invoice 360" };

export default function AccountsPage() {
  return (
    <Suspense>
      <AccountsTab />
    </Suspense>
  );
}
