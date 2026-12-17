import { Suspense, type ReactNode } from "react";

import { requireAdmin } from "@/lib/auth";

/**
 * Admin-only pages: a plain user gets "not found". The check has its own Suspense boundary:
 * on a navigation from another tab the shell is already rendered, so without it the
 * navigation would block on the server until the check finished.
 */
export default function AdminLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={<PageLoading />}>
      <AdminOnly>{children}</AdminOnly>
    </Suspense>
  );
}

async function AdminOnly({ children }: { children: ReactNode }) {
  await requireAdmin();
  return children;
}

function PageLoading() {
  return <div aria-busy="true" className="h-8 w-40 animate-pulse rounded-lg bg-muted" />;
}
