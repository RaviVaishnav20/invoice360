import { Suspense, type ReactNode } from "react";

import { ChangePasswordRequired } from "@/components/settings/change-password-required";
import { BottomNav } from "@/components/shell/bottom-nav";
import { GmailReconnectBanner } from "@/components/shell/gmail-reconnect-banner";
import { NotificationBell, NotificationsProvider } from "@/components/shell/notifications";
import { SessionWatch } from "@/components/shell/session-watch";
import { Sidebar } from "@/components/shell/sidebar";
import { UserMenu } from "@/components/shell/user-menu";
import { ViewAsBanner, ViewAsGuard, ViewAsProvider } from "@/components/shell/view-as";
import { requireUser } from "@/lib/auth";

/**
 * Every signed-in page: sidebar on desktop, header and bottom bar on phones. While an admin views
 * as a user (S-15.2): a banner, the spending tabs only, and no notifications. Otherwise a banner
 * while a Gmail account needs reconnecting (S-30.3).
 */
export default function AppLayout({ children }: { children: ReactNode }) {
  return (
    <Suspense fallback={<ShellLoading />}>
      <Shell>{children}</Shell>
    </Suspense>
  );
}

async function Shell({ children }: { children: ReactNode }) {
  const user = await requireUser();
  const viewing = user.viewAs !== null;
  return (
    <ViewAsProvider viewAs={user.viewAs}>
      <NotificationsProvider enabled={!viewing && !user.mustChangePassword}>
        <div className="flex min-h-dvh flex-1" data-testid="app-shell">
          <Sidebar user={user} />
          <div className="flex min-w-0 flex-1 flex-col">
            {user.viewAs && <ViewAsBanner viewAs={user.viewAs} />}
            {!viewing && !user.mustChangePassword && <GmailReconnectBanner />}
            <header className="sticky top-0 z-30 flex items-center justify-between border-b bg-background px-4 py-2 md:hidden">
              <span className="text-base font-semibold">Invoice 360</span>
              <div className="flex items-center gap-1">
                {!viewing && <NotificationBell />}
                <UserMenu user={user} compact />
              </div>
            </header>
            <main className="flex-1 p-page pb-24 md:pb-page">
              {user.mustChangePassword && <ChangePasswordRequired />}
              {/* The page is always rendered (Next.js validates every segment for instant
                  navigation), but stays hidden until a temporary password has been replaced. */}
              <div hidden={user.mustChangePassword}>
                <ViewAsGuard viewing={viewing}>{children}</ViewAsGuard>
              </div>
            </main>
          </div>
          <BottomNav role={user.role} viewingAs={viewing} />
          <SessionWatch />
        </div>
      </NotificationsProvider>
    </ViewAsProvider>
  );
}

function ShellLoading() {
  return (
    <div className="flex min-h-dvh flex-1">
      <div className="hidden w-60 shrink-0 border-r bg-sidebar md:block" />
      <div className="flex-1" />
    </div>
  );
}
