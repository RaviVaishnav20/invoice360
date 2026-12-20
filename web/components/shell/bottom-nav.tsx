"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { Ellipsis } from "lucide-react";
import { cn } from "cn";

import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { isActive, tabsFor } from "@/lib/nav";
import type { Role } from "@/lib/user";

const ITEM =
  "flex min-w-0 flex-1 flex-col items-center justify-center gap-0.5 py-2 text-[11px] text-muted-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50";

/** Phone navigation: the main tabs, and the rest under "More". */
export function BottomNav({ role, viewingAs = false }: { role: Role; viewingAs?: boolean }) {
  const pathname = usePathname();
  const tabs = tabsFor(role, viewingAs);
  const primary = tabs.filter((t) => t.primary);
  const more = tabs.filter((t) => !t.primary);
  const moreActive = more.some((t) => isActive(t, pathname));

  return (
    <nav
      aria-label="Main"
      className="fixed inset-x-0 bottom-0 z-40 flex border-t bg-background pb-[env(safe-area-inset-bottom)] md:hidden"
    >
      {primary.map((tab) => {
        const active = isActive(tab, pathname);
        return (
          <Link
            key={tab.href}
            href={tab.href}
            aria-current={active ? "page" : undefined}
            className={cn(ITEM, active && "font-medium text-foreground")}
          >
            <tab.icon className="size-5" aria-hidden />
            <span className="truncate">{tab.label}</span>
          </Link>
        );
      })}
      <DropdownMenu>
        <DropdownMenuTrigger className={cn(ITEM, moreActive && "font-medium text-foreground")}>
          <Ellipsis className="size-5" aria-hidden />
          <span>More</span>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" side="top" className="w-48">
          {more.map((tab) => (
            <DropdownMenuItem
              key={tab.href}
              render={<Link href={tab.href} />}
              aria-current={isActive(tab, pathname) ? "page" : undefined}
            >
              <tab.icon aria-hidden />
              {tab.label}
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </nav>
  );
}
