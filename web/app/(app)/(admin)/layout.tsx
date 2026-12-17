import type { ReactNode } from "react";

import { requireAdmin } from "@/lib/auth";

/** Admin-only pages: a plain user gets "not found". */
export default async function AdminLayout({ children }: { children: ReactNode }) {
  await requireAdmin();
  return children;
}
