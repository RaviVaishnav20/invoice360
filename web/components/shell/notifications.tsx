"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { usePathname, useRouter } from "next/navigation";
import { Bell, CheckCheck } from "lucide-react";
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
import { callApi } from "@/lib/api";
import {
  POLL_MS,
  badgeLabel,
  bellLabel,
  parseFeed,
  safeLink,
  timeAgo,
  withAllRead,
  withRead,
  type AppNotification,
  type NotificationFeed,
} from "@/lib/notifications";

type Notifications = {
  /** Null until the first load. */
  feed: NotificationFeed | null;
  /** When the feed was loaded (ms), for "5 min ago". */
  loadedAt: number;
  markRead: (id: string) => void;
  markAllRead: () => void;
};

const NotificationsContext = createContext<Notifications | null>(null);

/**
 * Loads the signed-in user's notifications once for the whole shell (the sidebar and the phone
 * header each show a bell): on the first render, on each navigation, when the tab becomes visible
 * again, and every minute while it is visible. Not at all when `enabled` is false (an admin
 * viewing as a user, S-15.2).
 */
export function NotificationsProvider({
  children,
  enabled = true,
}: {
  children: ReactNode;
  enabled?: boolean;
}) {
  const pathname = usePathname();
  const [feed, setFeed] = useState<NotificationFeed | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);

  const load = useCallback(async () => {
    if (!enabled) return;
    const result = await callApi<unknown>("GET", "/notifications?limit=20");
    if (!result.ok) return; // keep what is shown; a signed-out user is sent to sign in
    setFeed(parseFeed(result.data));
    setLoadedAt(Date.now());
  }, [enabled]);

  useEffect(() => {
    // Load from the API; state is set once the request resolves.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void load();
  }, [load, pathname]);

  useEffect(() => {
    const refresh = () => {
      if (document.visibilityState === "visible") void load();
    };
    const timer = window.setInterval(refresh, POLL_MS);
    document.addEventListener("visibilitychange", refresh);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [load]);

  const markRead = useCallback(
    (id: string) => {
      setFeed((current) => current && withRead(current, id, new Date().toISOString()));
      void callApi("POST", `/notifications/${encodeURIComponent(id)}/read`).then((result) => {
        if (!result.ok) void load();
      });
    },
    [load],
  );

  const markAllRead = useCallback(() => {
    setFeed((current) => current && withAllRead(current, new Date().toISOString()));
    void callApi("POST", "/notifications/read-all").then(() => load());
  }, [load]);

  const value = useMemo(
    () => ({ feed, loadedAt, markRead, markAllRead }),
    [feed, loadedAt, markRead, markAllRead],
  );
  return <NotificationsContext value={value}>{children}</NotificationsContext>;
}

function useNotifications(): Notifications {
  const value = useContext(NotificationsContext);
  if (!value) throw new Error("NotificationBell must be inside NotificationsProvider.");
  return value;
}

/** The bell with the unread count; opens the list of notifications. */
export function NotificationBell({
  side = "bottom",
  align = "end",
}: {
  side?: "bottom" | "right";
  align?: "start" | "end";
}) {
  const { feed, loadedAt, markRead, markAllRead } = useNotifications();
  const router = useRouter();
  const count = feed?.unreadCount ?? 0;
  const badge = badgeLabel(count);

  function open(n: AppNotification) {
    if (!n.readAt) markRead(n.id);
    const link = safeLink(n.link);
    if (link) router.push(link);
  }

  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={bellLabel(count)}
        className="relative flex size-9 shrink-0 items-center justify-center rounded-lg text-foreground outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50"
      >
        <Bell className="size-5" aria-hidden />
        {badge && (
          <span
            aria-hidden
            data-testid="notification-badge"
            className="absolute top-0.5 right-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-destructive px-1 text-[10px] leading-none font-semibold text-white"
          >
            {badge}
          </span>
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent side={side} align={align} className="w-80 max-w-[calc(100vw-1rem)]">
        <DropdownMenuGroup>
          <DropdownMenuLabel className="text-sm text-foreground">Notifications</DropdownMenuLabel>
          {count > 0 && (
            <DropdownMenuItem closeOnClick={false} onClick={markAllRead}>
              <CheckCheck aria-hidden />
              Mark all as read
            </DropdownMenuItem>
          )}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        {feed === null ? (
          <p className="px-1.5 py-4 text-center text-sm text-muted-foreground">Loading…</p>
        ) : feed.items.length === 0 ? (
          <p className="px-1.5 py-4 text-center text-sm text-muted-foreground">No notifications</p>
        ) : (
          <DropdownMenuGroup>
            {feed.items.map((n) => {
              const unread = !n.readAt;
              return (
                <DropdownMenuItem
                  key={n.id}
                  data-testid="notification-item"
                  data-unread={unread || undefined}
                  // Stay open after marking one read, unless it leads somewhere.
                  closeOnClick={Boolean(safeLink(n.link))}
                  onClick={() => open(n)}
                  className="items-start gap-2 py-2"
                >
                  <span
                    aria-hidden
                    className={cn("mt-1.5 size-2 shrink-0 rounded-full", unread && "bg-primary")}
                  />
                  <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                    <span className={cn("text-sm break-words", unread && "font-semibold")}>
                      {n.title}
                      {unread && <span className="sr-only"> (unread)</span>}
                    </span>
                    {n.body && (
                      <span className="line-clamp-2 text-xs break-words text-muted-foreground">
                        {n.body}
                      </span>
                    )}
                    <span className="text-xs text-muted-foreground">
                      {timeAgo(n.createdAt, loadedAt)}
                    </span>
                  </span>
                </DropdownMenuItem>
              );
            })}
          </DropdownMenuGroup>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
