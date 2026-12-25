"use client";

import type { ComponentProps } from "react";
import Link from "next/link";
import { usePathname, useSearchParams } from "next/navigation";
import { ChevronLeft } from "lucide-react";
import { cn } from "cn";

import { backTarget, markReturn, withFrom, type BackTarget } from "@/lib/origin";

/** The page being shown, path and query: what links out of it carry as `from` (S-34.10). */
export function useOrigin(): string {
  const pathname = usePathname();
  const query = useSearchParams().toString();
  return query ? `${pathname}?${query}` : pathname;
}

/** Where this detail page's Back goes: the page it came from, else `home`. */
export function useBackTarget(home: string, legacy?: (query: string) => string): BackTarget {
  const from = useSearchParams().get("from");
  return backTarget(from, home, legacy);
}

/** Marks `href` as a return, so that page opens where it was left. */
export function markGoingBack(href: string): void {
  if (typeof window !== "undefined") markReturn(window.sessionStorage, href);
}

/** A detail page's "Back to …" link (S-34.10). */
export function BackLink({ target, className }: { target: BackTarget; className?: string }) {
  return (
    <Link
      href={target.href}
      onClick={() => markGoingBack(target.href)}
      className={cn(
        "inline-flex w-fit items-center gap-1 text-sm text-muted-foreground hover:text-foreground",
        className,
      )}
      data-testid="back-link"
    >
      <ChevronLeft className="size-4" aria-hidden />
      {target.label}
    </Link>
  );
}

/** A link into a detail page that carries this page as `from`, so its Back returns here. */
export function FromLink({ href, ...props }: ComponentProps<typeof Link> & { href: string }) {
  const origin = useOrigin();
  return <Link href={withFrom(href, origin)} {...props} />;
}
