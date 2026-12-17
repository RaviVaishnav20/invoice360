import type { Metadata } from "next";

import { AdminConsole } from "@/components/admin/admin-console";
import { requireAdmin } from "@/lib/auth";

export const metadata: Metadata = { title: "Admin · Invoice 360" };

export default async function AdminPage() {
  const admin = await requireAdmin();
  return <AdminConsole selfId={admin.id} />;
}
