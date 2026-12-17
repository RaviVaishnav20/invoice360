import { describe, expect, it } from "vitest";

import {
  badgeLabel,
  bellLabel,
  parseFeed,
  safeLink,
  timeAgo,
  withAllRead,
  withRead,
  type NotificationFeed,
} from "./notifications";

const NOW = Date.parse("2026-12-17T12:00:00Z");

const feed: NotificationFeed = {
  items: [
    {
      id: "n2",
      type: "info",
      title: "Second",
      body: null,
      link: null,
      readAt: null,
      createdAt: "2026-12-17T11:00:00Z",
    },
    {
      id: "n1",
      type: "info",
      title: "First",
      body: "Body",
      link: "/invoices",
      readAt: "2026-12-17T10:30:00Z",
      createdAt: "2026-12-17T10:00:00Z",
    },
  ],
  unreadCount: 1,
};

describe("parseFeed", () => {
  it("maps the API body and drops items that don't fit", () => {
    const body = {
      items: [
        {
          id: "n2",
          type: "info",
          title: "Second",
          body: null,
          link: null,
          read_at: null,
          created_at: "2026-12-17T11:00:00Z",
        },
        {
          id: "n1",
          type: "info",
          title: "First",
          body: "Body",
          link: "/invoices",
          read_at: "2026-12-17T10:30:00Z",
          created_at: "2026-12-17T10:00:00Z",
        },
        { id: "n0" },
        null,
      ],
      unread_count: 1,
    };
    expect(parseFeed(body)).toEqual(feed);
  });

  it("is empty for anything else", () => {
    expect(parseFeed(null)).toEqual({ items: [], unreadCount: 0 });
    expect(parseFeed({ detail: "x", unread_count: -3 })).toEqual({ items: [], unreadCount: 0 });
  });
});

describe("badgeLabel and bellLabel", () => {
  it("shows nothing at zero and caps at 9+", () => {
    expect(badgeLabel(0)).toBeNull();
    expect(badgeLabel(1)).toBe("1");
    expect(badgeLabel(9)).toBe("9");
    expect(badgeLabel(10)).toBe("9+");
  });

  it("names the unread count", () => {
    expect(bellLabel(0)).toBe("Notifications");
    expect(bellLabel(2)).toBe("Notifications, 2 unread");
  });
});

describe("safeLink", () => {
  it("keeps in-app paths", () => {
    expect(safeLink("/invoices")).toBe("/invoices");
    expect(safeLink("/invoices/1?tab=items#top")).toBe("/invoices/1?tab=items#top");
  });

  it("drops everything else", () => {
    for (const link of [
      null,
      undefined,
      "",
      "https://evil.example",
      "//evil.example",
      "/\\evil.example",
      "javascript:alert(1)",
      "invoices",
      "/a b",
      "/a\nb",
    ]) {
      expect(safeLink(link)).toBeNull();
    }
  });
});

describe("timeAgo", () => {
  it("is relative for the last week, then a date", () => {
    expect(timeAgo("2026-12-17T11:59:30Z", NOW)).toBe("Just now");
    expect(timeAgo("2026-12-17T11:55:00Z", NOW)).toBe("5 min ago");
    expect(timeAgo("2026-12-17T09:00:00Z", NOW)).toBe("3 h ago");
    expect(timeAgo("2026-12-16T11:00:00Z", NOW)).toBe("1 day ago");
    expect(timeAgo("2026-12-14T12:00:00Z", NOW)).toBe("3 days ago");
    expect(timeAgo("2026-12-01T12:00:00Z", NOW)).toBe("1 Dec 2026");
    expect(timeAgo("not a date", NOW)).toBe("");
  });

  it("treats a time slightly in the future as now", () => {
    expect(timeAgo("2026-12-17T12:00:05Z", NOW)).toBe("Just now");
  });
});

describe("withRead and withAllRead", () => {
  const at = "2026-12-17T12:00:00Z";

  it("marks one unread notification and lowers the count", () => {
    const next = withRead(feed, "n2", at);
    expect(next.unreadCount).toBe(0);
    expect(next.items[0].readAt).toBe(at);
    expect(next.items[1]).toBe(feed.items[1]);
  });

  it("leaves read or unknown notifications alone", () => {
    expect(withRead(feed, "n1", at)).toBe(feed);
    expect(withRead(feed, "missing", at)).toBe(feed);
  });

  it("marks everything read and keeps earlier read times", () => {
    const next = withAllRead(feed, at);
    expect(next.unreadCount).toBe(0);
    expect(next.items.map((n) => n.readAt)).toEqual([at, "2026-12-17T10:30:00Z"]);
  });
});
