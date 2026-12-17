"use client";

import { useState, type FormEvent } from "react";
import { Loader2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { callApi } from "@/lib/api";
import { newPasswordProblem } from "@/lib/profile";
import { useHydrated } from "@/lib/use-hydrated";

/** Change your own password. `onChanged` runs after a successful change. */
export function PasswordForm({
  onChanged,
  currentLabel = "Current password",
}: {
  onChanged?: () => void;
  currentLabel?: string;
}) {
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const [pending, setPending] = useState(false);
  const hydrated = useHydrated();

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formEl = event.currentTarget;
    const form = new FormData(formEl);
    const current = String(form.get("current") ?? "");
    const next = String(form.get("new") ?? "");
    setDone(false);
    const problem = !current
      ? "Enter your current password."
      : newPasswordProblem(next, String(form.get("confirm") ?? ""));
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const result = await callApi("POST", "/auth/password", {
      current_password: current,
      new_password: next,
    });
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    formEl.reset();
    setDone(true);
    onChanged?.();
  }

  return (
    <form onSubmit={onSubmit} className="flex flex-col gap-4" noValidate>
      <div className="flex flex-col gap-2">
        <Label htmlFor="current-password">{currentLabel}</Label>
        <Input
          id="current-password"
          name="current"
          type="password"
          autoComplete="current-password"
        />
      </div>
      <div className="flex flex-col gap-2">
        <Label htmlFor="new-password">New password</Label>
        <Input id="new-password" name="new" type="password" autoComplete="new-password" />
      </div>
      <div className="flex flex-col gap-2">
        <Label htmlFor="confirm-password">Repeat new password</Label>
        <Input id="confirm-password" name="confirm" type="password" autoComplete="new-password" />
      </div>
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {done && (
        <p role="status" className="text-sm text-muted-foreground">
          Password changed.
        </p>
      )}
      <Button type="submit" disabled={pending || !hydrated} className="self-start">
        {pending && <Loader2 className="animate-spin" aria-hidden />}
        Change password
      </Button>
    </form>
  );
}
