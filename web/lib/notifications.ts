/** One in-app notification (S-2.4). Named so it doesn't clash with the browser's `Notification`. */
export type AppNotification = {
  id: string;
  type: string;
  title: string;
  body: string | null;
  link: string | null;
  readAt: string | null;
  createdAt: string;
};

/** The newest notifications and how many are unread in total. */
export type NotificationFeed = { items: AppNotification[]; unreadCount: number };

/** How often the bell checks for new notifications while the tab is visible. */
export const POLL_MS = 60_000;

const text = (value: unknown): string | null => (typeof value === "string" ? value : null);

/** `GET /notifications` → NotificationFeed; items that don't fit are dropped. */
export function parseFeed(body: unknown): NotificationFeed {
  const b = (typeof body === "object" && body !== null ? body : {}) as Record<string, unknown>;
  const rows = Array.isArray(b.items) ? b.items : [];
  const items = rows.flatMap((row: unknown): AppNotification[] => {
    if (typeof row !== "object" || row === null) return [];
    const n = row as Record<string, unknown>;
    const id = text(n.id);
    const title = text(n.title);
    if (!id || !title) return [];
    return [
      {
        id,
        type: text(n.type) ?? "info",
        title,
        body: text(n.body),
        link: text(n.link),
        readAt: text(n.read_at),
        createdAt: text(n.created_at) ?? "",
      },
    ];
  });
  const count = typeof b.unread_count === "number" && b.unread_count > 0 ? b.unread_count : 0;
  return { items, unreadCount: Math.floor(count) };
}

/** The badge on the bell: nothing at 0, "9+" above 9. */
export function badgeLabel(count: number): string | null {
  if (count <= 0) return null;
  return count > 9 ? "9+" : String(count);
}

/** Accessible name of the bell, e.g. "Notifications, 2 unread". */
export function bellLabel(count: number): string {
  return count > 0 ? `Notifications, ${count} unread` : "Notifications";
}

/**
 * The link if it is an in-app path such as `/invoices/1`, otherwise null. The API refuses any
 * other link too; this keeps a full or `javascript:` URL from ever becoming a navigation.
 */
export function safeLink(link: string | null | undefined): string | null {
  if (!link || !link.startsWith("/") || link.startsWith("//")) return null;
  if (/[\s\\]/.test(link) || /[\u0000-\u001f\u007f]/.test(link)) return null;
  return link;
}

/** "Just now", "5 min ago", "3 h ago", "2 days ago", then the date, e.g. "17 Dec 2026". */
export function timeAgo(iso: string, now: number): string {
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const minutes = Math.floor(Math.max(0, now - then) / 60_000);
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.floor(hours / 24);
  if (days < 7) return days === 1 ? "1 day ago" : `${days} days ago`;
  return new Date(then).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
  });
}

/** The feed with one notification marked read (shown at once, before the API answers). */
export function withRead(feed: NotificationFeed, id: string, at: string): NotificationFeed {
  const target = feed.items.find((n) => n.id === id);
  if (!target || target.readAt) return feed;
  return {
    items: feed.items.map((n) => (n.id === id ? { ...n, readAt: at } : n)),
    unreadCount: Math.max(0, feed.unreadCount - 1),
  };
}

/** The feed with everything marked read. */
export function withAllRead(feed: NotificationFeed, at: string): NotificationFeed {
  return { items: feed.items.map((n) => (n.readAt ? n : { ...n, readAt: at })), unreadCount: 0 };
}
