import type { Metadata } from "next";
import Link from "next/link";

import { buttonVariants } from "@/components/ui/button";
import { cn } from "@/lib/utils";

export const metadata: Metadata = { title: "Page not found · Invoice 360" };

/** An unknown address, or a page this user can't open (S-35.8): inside the app, with its menu,
 * and a way back to the Overview. */
export default function NotFound() {
  return (
    <section className="flex flex-col items-start gap-4" data-testid="not-found">
      <h1 className="page-title">Page not found</h1>
      <p className="text-sm text-muted-foreground">
        There&apos;s no page at this address. It may have moved, or the link may be wrong.
      </p>
      <Link href="/overview" className={cn(buttonVariants())}>
        Go to the Overview
      </Link>
    </section>
  );
}
