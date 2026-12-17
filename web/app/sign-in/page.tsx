import { Suspense } from "react";
import type { Metadata } from "next";
import { redirect } from "next/navigation";

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { getCurrentUser } from "@/lib/auth";
import { HOME } from "@/lib/nav";

import { SignInForm } from "./sign-in-form";

export const metadata: Metadata = { title: "Sign in · Invoice 360" };

/** Someone already signed in doesn't need this page. */
async function RedirectIfSignedIn() {
  if (await getCurrentUser()) redirect(HOME);
  return null;
}

export default function SignInPage() {
  return (
    <main className="flex flex-1 items-center justify-center p-4">
      <Suspense>
        <RedirectIfSignedIn />
      </Suspense>
      <Card className="w-full max-w-sm">
        <CardHeader>
          <CardTitle>Invoice 360</CardTitle>
          <CardDescription>Sign in to see your spending</CardDescription>
        </CardHeader>
        <CardContent>
          <Suspense>
            <SignInForm />
          </Suspense>
        </CardContent>
      </Card>
    </main>
  );
}
