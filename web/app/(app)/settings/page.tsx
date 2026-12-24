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

export default function SettingsPage() {
  return (
    <div className="flex max-w-xl flex-col gap-6">
      <h1 className="text-xl font-semibold">Settings</h1>
      <Card>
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
      <Card>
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
      <Card id="accounts" className="scroll-mt-6">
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
      <Card id="payees" className="scroll-mt-6">
        <CardHeader>
          <CardTitle>
            <h2>Payees</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PayeesSettings />
        </CardContent>
      </Card>
      <Card id="statement-passwords" className="scroll-mt-6">
        <CardHeader>
          <CardTitle>
            <h2>Statement passwords</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PasswordsSettings />
        </CardContent>
      </Card>
      <Card id="connected-accounts" className="scroll-mt-6">
        <CardHeader>
          <CardTitle>
            <h2>Connected accounts</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ConnectedAccountsSettings />
        </CardContent>
      </Card>
      <Card id="export" className="scroll-mt-6">
        <CardHeader>
          <CardTitle>
            <h2>Export your data</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <ExportData />
        </CardContent>
      </Card>
      <Card>
        <CardHeader>
          <CardTitle>
            <h2>Password</h2>
          </CardTitle>
        </CardHeader>
        <CardContent>
          <PasswordForm />
        </CardContent>
      </Card>
      <Card>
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
