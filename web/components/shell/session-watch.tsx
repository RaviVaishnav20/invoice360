"use client";

import { useEffect } from "react";
import { usePathname } from "next/navigation";

import { onViewAsChange } from "@/lib/tab-sync";

/**
 * Checks the session on each navigation and when the tab regains focus. The shell layout isn't
 * rendered again on client-side navigation, so without this a user whose session an admin ended
 * (disabled, password reset) could keep clicking around until a full reload. When another tab
 * starts or ends "view as", this tab reloads, so it doesn't show one user's data as another's.
 */
export function SessionWatch() {
  const pathname = usePathname();

  useEffect(() => {
    // Marks the page as interactive; end-to-end tests wait for it before clicking.
    document.documentElement.dataset.hydrated = "true";
  }, []);

  useEffect(() => onViewAsChange(() => window.location.reload()), []);

  useEffect(() => {
    let cancelled = false;
    async function check() {
      try {
        const res = await fetch("/api/auth/me", { cache: "no-store" });
        if (res.status === 401 && !cancelled) {
          // eslint-disable-next-line @next/next/no-location-assign-relative-destination
          window.location.assign("/sign-in");
        }
      } catch {
        // Offline or API down: leave the page as it is.
      }
    }
    void check();
    const onVisible = () => {
      if (document.visibilityState === "visible") void check();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [pathname]);

  return null;
}
