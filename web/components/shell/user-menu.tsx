"use client";

import { useState } from "react";
import { ChevronsUpDown, LogOut } from "lucide-react";
import { cn } from "cn";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { requestSignOut } from "@/lib/sign-out";
import { initials, roleLabel, type CurrentUser } from "@/lib/user";

/** Sign out, then a full page load of the sign-in page; the error to show when it failed. */
export async function signOut(): Promise<string | null> {
  const result = await requestSignOut();
  if (!result.ok) return result.message;
  // Deliberately a full page load, not router.push: it drops the client router cache, so no
  // page rendered for the signed-in user can be shown again after sign-out.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign("/sign-in");
  return null;
}

function Avatar({ name }: { name: string }) {
  return (
    <span
      aria-hidden
      className="flex size-8 shrink-0 items-center justify-center rounded-full bg-primary label-text text-primary-foreground"
    >
      {initials(name)}
    </span>
  );
}

/** Name, role and sign out. `compact` shows only the avatar (phone header). */
export function UserMenu({ user, compact = false }: { user: CurrentUser; compact?: boolean }) {
  const [signingOut, setSigningOut] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function leave() {
    setSigningOut(true);
    setError(null);
    const failed = await signOut();
    // On success the page is going away; on failure the menu stays open with the reason.
    if (failed) {
      setError(failed);
      setSigningOut(false);
    }
  }

  return (
    <DropdownMenu onOpenChange={(open) => open || setError(null)}>
      <DropdownMenuTrigger
        aria-label="User menu"
        className={cn(
          "flex items-center gap-2 rounded-lg p-2 text-left outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50",
          !compact && "w-full",
        )}
      >
        <Avatar name={user.displayName} />
        {!compact && (
          <>
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate text-sm font-semibold">{user.displayName}</span>
              <span className="truncate text-xs text-muted-foreground">{roleLabel(user.role)}</span>
            </span>
            <ChevronsUpDown className="size-4 text-muted-foreground" aria-hidden />
          </>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" side={compact ? "bottom" : "top"} className="w-56">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="flex flex-col gap-1">
            <span className="text-sm text-foreground" data-testid="user-menu-name">
              {user.displayName}
            </span>
            <span className="truncate">{user.email}</span>
            <span data-testid="user-menu-role">{roleLabel(user.role)}</span>
          </DropdownMenuLabel>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuItem disabled={signingOut} closeOnClick={false} onClick={() => void leave()}>
          <LogOut aria-hidden />
          {signingOut ? "Signing out…" : "Sign out"}
        </DropdownMenuItem>
        {error && (
          <p role="alert" className="px-2 py-1 text-xs text-destructive">
            {error}
          </p>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
