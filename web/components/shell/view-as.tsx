"use client";

import { createContext, useContext, useEffect, useState, type ReactNode } from "react";
import { usePathname, useRouter } from "next/navigation";
import { Download, Eye } from "lucide-react";

import { Button, buttonVariants } from "@/components/ui/button";
import { endViewAs } from "@/lib/admin";
import { exportHref } from "@/lib/export";
import { HOME, allowedWhileViewing } from "@/lib/nav";
import type { ViewedUser } from "@/lib/user";
import { useHydrated } from "@/lib/use-hydrated";
import { cn } from "@/lib/utils";

const ViewAsContext = createContext<ViewedUser | null>(null);

/**
 * The user an admin is viewing as, read-only (S-15.2), for the pages inside: they hide anything
 * that changes data. The API refuses every change anyway.
 */
export function ViewAsProvider({
  viewAs,
  children,
}: {
  viewAs: ViewedUser | null;
  children: ReactNode;
}) {
  return <ViewAsContext value={viewAs}>{children}</ViewAsContext>;
}

/** The viewed user, or null when the signed-in user sees their own data. */
export function useViewAs(): ViewedUser | null {
  return useContext(ViewAsContext);
}

/**
 * "Viewing as Asha (read-only)" across the top of every page, with Exit, and an export of their
 * spending only (S-33.4): the API leaves out everything else and writes it to the audit log.
 */
export function ViewAsBanner({ viewAs }: { viewAs: ViewedUser }) {
  const [leaving, setLeaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Disabled until React has hydrated: before that a click does nothing.
  const hydrated = useHydrated();

  async function exit() {
    setLeaving(true);
    setError(null);
    const result = await endViewAs();
    if (!result.ok) {
      setLeaving(false);
      setError(result.message);
      return;
    }
    // A full load, not router.push and refresh: until the layout reloads it still says "viewing", so
    // ViewAsGuard would send /admin back to the Overview; and the query cache still holds the
    // viewed user's data.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- a full load
    window.location.assign("/admin");
  }

  return (
    <div
      role="status"
      data-testid="view-as-banner"
      className="sticky top-0 z-40 flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-sky-300 bg-sky-50 px-4 py-2 text-sm text-sky-950 dark:border-sky-800 dark:bg-sky-950 dark:text-sky-50"
    >
      <Eye className="size-4 shrink-0" aria-hidden />
      <span>
        Viewing as <span className="font-medium">{viewAs.displayName}</span> (read-only)
      </span>
      <a
        href={exportHref("xlsx")}
        download
        data-testid="view-as-export"
        className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
      >
        <Download aria-hidden />
        Export spending
      </a>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={leaving || !hydrated}
        onClick={() => void exit()}
        data-testid="view-as-exit"
      >
        {leaving ? "Exiting…" : "Exit"}
      </Button>
      {error && (
        <span role="alert" className="text-destructive">
          {error}
        </span>
      )}
    </div>
  );
}

/**
 * While viewing as a user, pages outside spending (Upload, Settings, Admin, the review queue)
 * aren't shown: they send the admin to the Overview instead.
 */
export function ViewAsGuard({ viewing, children }: { viewing: boolean; children: ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const blocked = viewing && !allowedWhileViewing(pathname);
  useEffect(() => {
    if (blocked) router.replace(HOME);
  }, [blocked, router]);
  if (blocked) return null;
  return children;
}
