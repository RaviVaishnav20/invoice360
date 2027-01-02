"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "cn";

import { desktopTabs, isActive, tabsFor } from "@/lib/nav";
import type { CurrentUser } from "@/lib/user";

import { NotificationBell } from "./notifications";
import { UserMenu } from "./user-menu";

/** Desktop navigation: every tab the user may see, with the user menu at the bottom. */
export function Sidebar({ user }: { user: CurrentUser }) {
  const pathname = usePathname();
  return (
    <aside className="sticky top-0 hidden h-dvh w-60 shrink-0 flex-col border-r surface-float text-sidebar-foreground md:flex">
      <div className="flex items-center justify-between py-4 pr-2 pl-4">
        <span className="section-title">Invoice 360</span>
        {!user.viewAs && <NotificationBell align="start" />}
      </div>
      <nav aria-label="Main" className="flex flex-1 flex-col gap-1 overflow-y-auto px-2">
        {desktopTabs(tabsFor(user.role, user.viewAs !== null)).map((tab) => {
          const active = isActive(tab, pathname);
          return (
            <Link
              key={tab.href}
              href={tab.href}
              aria-current={active ? "page" : undefined}
              className={cn(
                "flex items-center gap-2 rounded-lg px-4 py-2 text-sm",
                active
                  ? "bg-sidebar-accent font-semibold text-sidebar-accent-foreground"
                  : "text-muted-foreground hover:bg-muted hover:text-foreground",
              )}
            >
              <tab.icon className="size-4" aria-hidden />
              {tab.label}
            </Link>
          );
        })}
      </nav>
      <div className="border-t p-2">
        <UserMenu user={user} />
      </div>
    </aside>
  );
}
