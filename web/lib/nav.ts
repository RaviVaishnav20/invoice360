import {
  Coins,
  FileText,
  LayoutDashboard,
  Lightbulb,
  Package,
  Repeat,
  Settings,
  Shapes,
  Tags,
  ShieldCheck,
  Upload,
  type LucideIcon,
} from "lucide-react";

import type { Role } from "@/lib/user";

export type Tab = {
  href: string;
  label: string;
  icon: LucideIcon;
  /** Milestone that builds the tab; shown as "Coming in Mx" until then. */
  milestone: string;
  adminOnly?: boolean;
  /** Shown in the phone bottom bar; the rest go under "More". */
  primary?: boolean;
};

export const TABS: readonly Tab[] = [
  { href: "/overview", label: "Overview", icon: LayoutDashboard, milestone: "M3", primary: true },
  { href: "/invoices", label: "Invoices", icon: FileText, milestone: "M1", primary: true },
  { href: "/upload", label: "Upload", icon: Upload, milestone: "M0", primary: true },
  { href: "/assets", label: "Assets", icon: Package, milestone: "M5" },
  { href: "/recurring", label: "Recurring", icon: Repeat, milestone: "M5" },
  { href: "/insights", label: "Insights", icon: Lightbulb, milestone: "M5", primary: true },
  { href: "/settings", label: "Settings", icon: Settings, milestone: "M0" },
  {
    href: "/invoice-types",
    label: "Invoice types",
    icon: Shapes,
    milestone: "M2",
    adminOnly: true,
  },
  {
    href: "/exchange-rates",
    label: "Exchange rates",
    icon: Coins,
    milestone: "M3",
    adminOnly: true,
  },
  {
    href: "/categories",
    label: "Categories",
    icon: Tags,
    milestone: "M3",
    adminOnly: true,
  },
  { href: "/admin", label: "Admin", icon: ShieldCheck, milestone: "M0", adminOnly: true },
];

/** The tabs a role may see, in display order. */
export function tabsFor(role: Role): Tab[] {
  return TABS.filter((t) => role === "admin" || !t.adminOnly);
}

export function tabByHref(href: string): Tab {
  const tab = TABS.find((t) => t.href === href);
  if (!tab) throw new Error(`Unknown tab ${href}`);
  return tab;
}

/** True when `pathname` is the tab's page or one below it. */
export function isActive(tab: Tab, pathname: string): boolean {
  return pathname === tab.href || pathname.startsWith(`${tab.href}/`);
}

export const HOME = "/overview";
