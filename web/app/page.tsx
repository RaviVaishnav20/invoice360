import { redirect } from "next/navigation";

import { HOME } from "@/lib/nav";

export default function Root() {
  redirect(HOME);
}
