import {
  Coins,
  FileText,
  Landmark,
  LayoutDashboard,
  Lightbulb,
  Mail,
  Package,
  Plane,
  Repeat,
  ScanLine,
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
  /** A spending tab: the only kind an admin sees while viewing as a user (S-15.2). */
  spending?: boolean;
  /** Shown on phones only, not in the desktop sidebar (S-16.2). */
  phoneOnly?: boolean;
};

export const TABS: readonly Tab[] = [
  {
    href: "/overview",
    label: "Overview",
    icon: LayoutDashboard,
    milestone: "M3",
    primary: true,
    spending: true,
  },
  {
    href: "/invoices",
    label: "Invoices",
    icon: FileText,
    milestone: "M1",
    primary: true,
    spending: true,
  },
  // Phones scan; the laptop uploads. Upload stays under "More" on phones (S-16.2).
  { href: "/scan", label: "Scan", icon: ScanLine, milestone: "M4", primary: true, phoneOnly: true },
  { href: "/upload", label: "Upload", icon: Upload, milestone: "M0" },
  // The user's own emails: never shown while an admin views as a user (S-31.4, architecture §13).
  { href: "/email", label: "Email", icon: Mail, milestone: "M7" },
  // Not a spending tab yet: its API doesn't answer during "view as" (S-20.2, backlog).
  { href: "/assets", label: "Assets", icon: Package, milestone: "M5" },
  { href: "/recurring", label: "Recurring", icon: Repeat, milestone: "M5", spending: true },
  {
    href: "/insights",
    label: "Insights",
    icon: Lightbulb,
    milestone: "M5",
    primary: true,
    spending: true,
  },
  // The user's own flights and travellers: never shown while an admin views as a user (S-34.20).
  { href: "/travel", label: "Travel", icon: Plane, milestone: "M9" },
  // The user's own money: never shown while an admin views as a user (S-24.1, architecture §13).
  { href: "/accounts", label: "Accounts and statements", icon: Landmark, milestone: "M6" },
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

/** The tabs a role may see, in display order; only the spending tabs while viewing as a user. */
export function tabsFor(role: Role, viewingAs = false): Tab[] {
  if (viewingAs) return TABS.filter((t) => t.spending);
  return TABS.filter((t) => role === "admin" || !t.adminOnly);
}

/** Pages below a spending tab that change data, so stay closed while viewing as a user. */
const NOT_WHILE_VIEWING = ["/invoices/review"];

/** True when `pathname` may be shown while an admin views as a user (S-15.2). */
export function allowedWhileViewing(pathname: string): boolean {
  if (NOT_WHILE_VIEWING.some((p) => pathname === p || pathname.startsWith(`${p}/`))) return false;
  return TABS.some((t) => t.spending && isActive(t, pathname));
}

/** The tabs for the desktop sidebar: all of `tabs` but the phone-only ones. */
export function desktopTabs(tabs: readonly Tab[]): Tab[] {
  return tabs.filter((t) => !t.phoneOnly);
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
