"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import { Landmark } from "lucide-react";
import { cn } from "cn";

import { buttonVariants } from "@/components/ui/button";
import {
  ACCOUNTS_PATH,
  accountDetail,
  accountName,
  parseAccounts,
  typeLabel,
  type Account,
} from "@/lib/accounts";
import { callApi } from "@/lib/api";

/**
 * The Accounts and statements tab (S-24.1). For now it lists the user's active accounts and cards;
 * statements, balances and coverage join it later in M6 (S-29.2). Never shown during "view as".
 */
export function AccountsTab() {
  const [accounts, setAccounts] = useState<Account[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let live = true;
    void callApi<unknown>("GET", ACCOUNTS_PATH).then((result) => {
      if (!live) return;
      if (result.ok) setAccounts(parseAccounts(result.data).filter((a) => a.status === "active"));
      else setError(result.message);
    });
    return () => {
      live = false;
    };
  }, []);

  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Accounts and statements</h1>
        <Link
          href="/settings#accounts"
          className={cn(buttonVariants({ variant: "outline", size: "sm" }))}
        >
          Manage accounts
        </Link>
      </div>

      {error ? (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      ) : accounts === null ? (
        <div aria-busy="true" className="h-24 animate-pulse rounded-xl bg-muted" />
      ) : accounts.length === 0 ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed p-10 text-center">
          <Landmark className="size-8 text-muted-foreground" aria-hidden />
          <p className="text-sm font-medium">No accounts yet</p>
          <p className="text-sm text-muted-foreground">
            Add your bank accounts and cards in{" "}
            <Link href="/settings#accounts" className="underline underline-offset-4">
              Settings
            </Link>
            .
          </p>
        </div>
      ) : (
        <ul aria-label="Accounts" className="grid gap-3 sm:grid-cols-2">
          {accounts.map((a) => (
            <li key={a.id} className="flex flex-col gap-1 rounded-xl border p-4">
              <p className="truncate font-medium">{accountName(a)}</p>
              <p className="truncate text-sm text-muted-foreground">
                {a.bank} · {typeLabel(a.type)}
              </p>
              <p className="text-sm tabular-nums">{accountDetail(a)}</p>
            </li>
          ))}
        </ul>
      )}

      <p className="text-sm text-muted-foreground">
        Statements, balances and transactions will show here once statement reading is ready.
      </p>
    </div>
  );
}
