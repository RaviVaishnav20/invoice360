"use client";

import { useState, type FormEvent } from "react";
import { useRouter } from "next/navigation";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import { COUNTRIES, CURRENCIES } from "@/lib/profile";
import type { CurrentUser } from "@/lib/user";
import { useHydrated } from "@/lib/use-hydrated";

export function ProfileForm({ user }: { user: CurrentUser }) {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [pending, setPending] = useState(false);
  const hydrated = useHydrated();

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const name = String(form.get("name") ?? "").trim();
    setSaved(false);
    if (!name) {
      setError("Enter your name.");
      return;
    }
    setPending(true);
    setError(null);
    const result = await callApi("PATCH", "/auth/me", {
      display_name: name,
      display_currency: form.get("currency"),
      home_country: form.get("country") || null,
    });
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    setSaved(true);
    router.refresh(); // the shell shows the new name
  }

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4" noValidate>
      <div className="flex flex-col gap-2">
        <Label htmlFor="profile-email">Email</Label>
        <Input id="profile-email" value={user.email} disabled readOnly />
      </div>
      <div className="flex flex-col gap-2">
        <Label htmlFor="profile-name">Name</Label>
        <Input
          id="profile-name"
          name="name"
          defaultValue={user.displayName}
          autoComplete="name"
          maxLength={200}
        />
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-2">
          <Label htmlFor="profile-currency">Display currency</Label>
          <NativeSelect id="profile-currency" name="currency" defaultValue={user.displayCurrency}>
            {CURRENCIES.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-2">
          <Label htmlFor="profile-country">Home country</Label>
          <NativeSelect id="profile-country" name="country" defaultValue={user.homeCountry ?? ""}>
            <option value="">Not set</option>
            {COUNTRIES.map((c) => (
              <option key={c.code} value={c.code}>
                {c.label}
              </option>
            ))}
          </NativeSelect>
        </div>
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {saved && (
        <p role="status" className="text-sm text-muted-foreground">
          Profile saved.
        </p>
      )}
      <Button type="submit" disabled={pending || !hydrated} className="self-start">
        {pending && <Loader2 className="animate-spin" aria-hidden />}
        Save profile
      </Button>
    </form>
  );
}
