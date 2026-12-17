"use client";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";

import { PasswordForm } from "./password-form";

/** Shown instead of any page until a user given a temporary password chooses their own. */
export function ChangePasswordRequired() {
  return (
    <div className="mx-auto w-full max-w-md">
      <Card>
        <CardHeader>
          <CardTitle>
            <h1>Choose a new password</h1>
          </CardTitle>
          <CardDescription>
            Your admin gave you a temporary password. Choose your own to continue.
          </CardDescription>
        </CardHeader>
        <CardContent>
          <PasswordForm
            currentLabel="Temporary password"
            // A full page load, so the shell is rendered again without this screen.
            onChanged={() => window.location.reload()}
          />
        </CardContent>
      </Card>
    </div>
  );
}
