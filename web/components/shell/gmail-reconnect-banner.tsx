"use client";

import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { usePathname } from "next/navigation";
import { MailWarning } from "lucide-react";

import { buttonVariants } from "@/components/ui/button";
import { callApi } from "@/lib/api";
import {
  CHANGED_EVENT,
  CONNECTED_ACCOUNTS_PATH,
  SETTINGS_SECTION,
  parseConnectedAccounts,
  reconnectBannerText,
} from "@/lib/connected-accounts";

/**
 * "Gmail needs reconnecting: you@gmail.com" across the top of every page while Google refuses an
 * account's access (S-30.3), with a link to Settings → Connected accounts. Loads on each page
 * change and when an account is disconnected; never shown while an admin views as a user.
 */
export function GmailReconnectBanner() {
  const [text, setText] = useState<string | null>(null);
  const pathname = usePathname();

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", CONNECTED_ACCOUNTS_PATH);
    setText(result.ok ? reconnectBannerText(parseConnectedAccounts(result.data)) : null);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads on each page change
    void load();
  }, [load, pathname]);

  useEffect(() => {
    const reload = () => void load();
    window.addEventListener(CHANGED_EVENT, reload);
    return () => window.removeEventListener(CHANGED_EVENT, reload);
  }, [load]);

  if (!text) return null;
  return (
    <div
      role="status"
      data-testid="gmail-reconnect-banner"
      className="flex flex-wrap items-center justify-center gap-x-3 gap-y-1 border-b border-amber-300 bg-amber-50 px-4 py-2 text-sm text-amber-950 dark:border-amber-800 dark:bg-amber-950 dark:text-amber-50"
    >
      <MailWarning className="size-4 shrink-0" aria-hidden />
      <span>{text}</span>
      <Link href={SETTINGS_SECTION} className={buttonVariants({ size: "sm", variant: "outline" })}>
        Reconnect
      </Link>
    </div>
  );
}
