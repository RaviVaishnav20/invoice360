import { Suspense } from "react";
import type { Metadata } from "next";

import { AccountsSettings } from "@/components/settings/accounts";
import { ConnectedAccountsSettings } from "@/components/settings/connected-accounts";
import { ExportData } from "@/components/settings/export-data";
import { NotificationForm } from "@/components/settings/notification-form";
import { PasswordForm } from "@/components/settings/password-form";
import { PasswordsSettings } from "@/components/settings/passwords";
import { PayeesSettings } from "@/components/settings/payees";
import { ProfileForm } from "@/components/settings/profile-form";
import { UploadTokens } from "@/components/settings/upload-tokens";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { requireUser } from "@/lib/auth";

export const metadata: Metadata = { title: "Settings · Invoice 360" };

/** Each part of the page, in order, for the section menu (S-35.8). The ids are linked to from
 * elsewhere (`/settings#accounts`, `#payees`, `#connected-accounts`…): keep them. */
const SECTIONS: { id: string; label: string }[] = [
  { id: "profile", label: "Profile" },
  { id: "notifications", label: "Notifications" },
  { id: "accounts", label: "Accounts and cards" },
  { id: "payees", label: "Payees" },
  { id: "statement-passwords", label: "Statement passwords" },
  { id: "connected-accounts", label: "Connected accounts" },
  { id: "export", label: "Export" },
  { id: "password", label: "Password" },
  { id: "shortcut", label: "iPhone Shortcut" },
];

// Clears the phone header and the section menu, both sticky, when a link jumps to a section.
const SECTION = "scroll-mt-28 md:scroll-mt-20 lg:scroll-mt-6";

export default function SettingsPage() {
  return (
    <div className="flex flex-col gap-section lg:grid lg:max-w-4xl lg:grid-cols-[11rem_minmax(0,36rem)] lg:items-start lg:gap-x-8">
      <h1 className="page-title lg:col-span-2">Settings</h1>
      <nav
        aria-label="Settings sections"
        className="sticky top-12 z-20 -mx-4 surface-float px-4 py-2 md:top-0 md:mx-0 md:rounded-lg lg:top-6 lg:row-span-9 lg:p-2"
      >
        <ul className="flex gap-2 overflow-x-auto lg:flex-col lg:gap-1 lg:overflow-visible">
          {SECTIONS.map((section) => (
            <li key={section.id} className="shrink-0">
              <a
                href={`#${section.id}`}
                className="block rounded-full border px-4 py-1 text-sm whitespace-nowrap text-muted-foreground hover:bg-accent hover:text-foreground lg:rounded-md lg:border-0 lg:px-2"
              >
                {section.label}
              </a>
            </li>
          ))}
        </ul>
      </nav>
      <Card id="profile" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Profile</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          {/* Own boundary, so navigating here doesn't block on the user lookup. */}
          <Suspense
            fallback={<div aria-busy="true" className="h-56 animate-pulse rounded-lg bg-muted" />}
          >
            <Profile />
          </Suspense>
        </CardContent>
      </Card>
      <Card id="notifications" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Notifications</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Suspense
            fallback={<div aria-busy="true" className="h-28 animate-pulse rounded-lg bg-muted" />}
          >
            <Notifications />
          </Suspense>
        </CardContent>
      </Card>
      <Card id="accounts" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Accounts and cards</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <Suspense
            fallback={<div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />}
          >
            <Accounts />
          </Suspense>
        </CardContent>
      </Card>
      <Card id="payees" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Payees</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PayeesSettings />
        </CardContent>
      </Card>
      <Card id="statement-passwords" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Statement passwords</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PasswordsSettings />
        </CardContent>
      </Card>
      <Card id="connected-accounts" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Connected accounts</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ConnectedAccountsSettings />
        </CardContent>
      </Card>
      <Card id="export" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Export your data</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ExportData />
        </CardContent>
      </Card>
      <Card id="password" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>Password</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PasswordForm />
        </CardContent>
      </Card>
      <Card id="shortcut" className={SECTION}>
        <CardHeader>
          <CardTitle>
            <h2>iPhone Shortcut</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <UploadTokens />
        </CardContent>
      </Card>
    </div>
  );
}

async function Profile() {
  const user = await requireUser();
  return <ProfileForm user={user} />;
}

async function Notifications() {
  const user = await requireUser();
  return <NotificationForm user={user} />;
}

async function Accounts() {
  const user = await requireUser();
  return <AccountsSettings homeCountry={user.homeCountry} />;
}
