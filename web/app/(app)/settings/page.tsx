import { Suspense } from "react";
import type { Metadata } from "next";

import { NotificationForm } from "@/components/settings/notification-form";
import { PasswordForm } from "@/components/settings/password-form";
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
