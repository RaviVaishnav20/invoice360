import { Suspense } from "react";
import type { Metadata } from "next";

import { AdminConsole } from "@/components/admin/admin-console";
import { requireAdmin } from "@/lib/auth";

export const metadata: Metadata = { title: "Admin · Invoice 360" };

/**
 * The user lookup has its own Suspense boundary: navigating here from Invoice types reuses the
 * admin layout, so without it the navigation would block on the server.
 */
export default function AdminPage() {
  return (
    <Suspense
      fallback={<div aria-busy="true" className="h-40 animate-pulse rounded-xl bg-muted" />}
    >
      <Console />
    </Suspense>
  );
}

async function Console() {
  const admin = await requireAdmin();
  return <AdminConsole selfId={admin.id} />;
}
