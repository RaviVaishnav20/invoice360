"use client";

import { useCallback, useEffect, useState, useSyncExternalStore, type FormEvent } from "react";
import { Check, Copy, Loader2, Trash2 } from "lucide-react";

import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { callApi } from "@/lib/api";
import { timeAgo } from "@/lib/notifications";
import {
  MAX_LABEL,
  labelProblem,
  parseNewToken,
  parseTokenList,
  shortcutUploadUrl,
  type NewUploadToken,
  type UploadToken,
} from "@/lib/upload-tokens";
import { useHydrated } from "@/lib/use-hydrated";

const noSubscription = () => () => {};
const browserOrigin = () => window.location.origin;
const serverOrigin = () => "";

/**
 * Personal upload tokens for the iOS Shortcut (S-16.4). A new token is shown once, with the
 * address to post to; after that only its name and when it was last used.
 */
export function UploadTokens() {
  const [tokens, setTokens] = useState<UploadToken[] | null>(null);
  const [made, setMade] = useState<NewUploadToken | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [copied, setCopied] = useState<"token" | "url" | null>(null);
  const [loadedAt, setLoadedAt] = useState(0);
  const origin = useSyncExternalStore(noSubscription, browserOrigin, serverOrigin);
  const hydrated = useHydrated();

  const load = useCallback(async () => {
    const result = await callApi<unknown>("GET", "/upload-tokens");
    if (result.ok) {
      setTokens(parseTokenList(result.data));
      setLoadedAt(Date.now());
    } else setError(result.message);
  }, []);

  useEffect(() => {
    // eslint-disable-next-line react-hooks/set-state-in-effect -- loads once on mount
    void load();
  }, [load]);

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const formEl = event.currentTarget;
    const label = String(new FormData(formEl).get("label") ?? "");
    const problem = labelProblem(label);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const result = await callApi<unknown>("POST", "/upload-tokens", { label: label.trim() });
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    formEl.reset();
    setMade(parseNewToken(result.data));
    setCopied(null);
    void load();
  }

  async function revoke(token: UploadToken) {
    if (!window.confirm(`Revoke "${token.label}"? The Shortcut using it stops working.`)) return;
    setError(null);
    const result = await callApi("DELETE", `/upload-tokens/${token.id}`);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    if (made?.id === token.id) setMade(null);
    void load();
  }

  async function copy(what: "token" | "url", value: string) {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(what);
    } catch {
      setCopied(null);
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <p className="text-sm text-muted-foreground">
        On an iPhone, a Shortcut sends screenshots and PDFs here using a token. Make one token per
        phone, and revoke it if the phone is lost.
      </p>

      {made && (
        <div className="flex flex-col gap-4 rounded-lg border bg-muted/40 p-4" role="status">
          <p className="text-sm font-semibold">
            Copy this token now. It won&apos;t be shown again.
          </p>
          <CopyField
            label="Token"
            value={made.token}
            copied={copied === "token"}
            onCopy={() => copy("token", made.token)}
          />
          <CopyField
            label="Upload address"
            value={shortcutUploadUrl(origin)}
            copied={copied === "url"}
            onCopy={() => copy("url", shortcutUploadUrl(origin))}
          />
          <p className="text-xs text-muted-foreground">
            The steps to build the Shortcut are in docs/setup/ios-shortcut.md.
          </p>
        </div>
      )}

      {tokens === null ? (
        <div aria-busy="true" className="h-10 animate-pulse rounded-lg bg-muted" />
      ) : tokens.length === 0 ? (
        <p className="text-sm text-muted-foreground">No tokens yet.</p>
      ) : (
        <ul className="flex flex-col divide-y rounded-lg border surface-card">
          {tokens.map((t) => (
            <li key={t.id} className="flex items-center justify-between gap-2 px-4 py-2">
              <div className="min-w-0">
                <p className="truncate text-sm font-semibold">{t.label}</p>
                <p className="text-xs text-muted-foreground">
                  {t.lastUsedAt
                    ? `Last used ${timeAgo(t.lastUsedAt, loadedAt) || "just now"}`
                    : "Not used yet"}
                </p>
              </div>
              <Button
                type="button"
                variant="ghost"
                onClick={() => revoke(t)}
                aria-label={`Revoke ${t.label}`}
              >
                <Trash2 aria-hidden />
                Revoke
              </Button>
            </li>
          ))}
        </ul>
      )}

      <form onSubmit={onSubmit} className="flex flex-col gap-2" noValidate>
        <Label htmlFor="token-label">New token</Label>
        <div className="flex gap-2">
          <Input
            id="token-label"
            name="label"
            placeholder="Asha's iPhone"
            maxLength={MAX_LABEL}
            autoComplete="off"
          />
          <Button type="submit" disabled={pending || !hydrated}>
            {pending && <Loader2 className="animate-spin" aria-hidden />}
            Make token
          </Button>
        </div>
      </form>

      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}

function CopyField({
  label,
  value,
  copied,
  onCopy,
}: {
  label: string;
  value: string;
  copied: boolean;
  onCopy: () => void;
}) {
  return (
    <div className="flex flex-col gap-1">
      <span className="text-xs text-muted-foreground">{label}</span>
      <div className="flex gap-2">
        <code className="min-w-0 flex-1 truncate rounded border bg-background px-2 py-2 text-xs">
          {value}
        </code>
        <Button type="button" variant="outline" onClick={onCopy}>
          {copied ? <Check aria-hidden /> : <Copy aria-hidden />}
          {copied ? "Copied" : "Copy"}
        </Button>
      </div>
    </div>
  );
}
