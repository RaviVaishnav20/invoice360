"use client";

import { useCallback, useEffect, useState, type FormEvent, type ReactNode } from "react";
import { KeyRound, Loader2, MoreHorizontal, RotateCcw, UserPlus } from "lucide-react";
import { cn } from "cn";

import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import {
  backupWarning,
  describeAudit,
  describeFailure,
  formatWhen,
  parseAudit,
  parseBackup,
  parseFailedDocuments,
  parseUsers,
  parseUsersOverview,
  startViewAs,
  type AuditEntry,
  type FailedDocument,
  type ManagedUser,
  type UserOverview,
} from "@/lib/admin";
import { callApi } from "@/lib/api";
import { generatePassword, newPasswordProblem } from "@/lib/profile";
import { useHydrated } from "@/lib/use-hydrated";
import { roleLabel } from "@/lib/user";

import { AiCostsSection } from "./ai-costs";
import { UsersOverview } from "./users-overview";

type Notice = { kind: "ok" | "error"; text: string; password?: string };

/** Users, their actions, and recent admin activity. `selfId` is the signed-in admin. */
export function AdminConsole({ selfId }: { selfId: string }) {
  const [users, setUsers] = useState<ManagedUser[] | null>(null);
  const [audit, setAudit] = useState<AuditEntry[]>([]);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [creating, setCreating] = useState(false);
  const [resetting, setResetting] = useState<ManagedUser | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [failed, setFailed] = useState<FailedDocument[]>([]);
  const [overview, setOverview] = useState<UserOverview[] | null>(null);
  const [backup, setBackup] = useState<string | null>(null);

  const reload = useCallback(async () => {
    const [u, a, f, o, b] = await Promise.all([
      callApi<unknown>("GET", "/admin/users"),
      callApi<unknown>("GET", "/admin/audit?limit=50"),
      callApi<unknown>("GET", "/admin/failed-documents"),
      callApi<unknown>("GET", "/admin/users/overview"),
      callApi<unknown>("GET", "/admin/backup"),
    ]);
    setBackup(b.ok ? backupWarning(parseBackup(b.data)) : null);
    if (u.ok) setUsers(parseUsers(u.data));
    else setNotice({ kind: "error", text: u.message });
    if (a.ok) setAudit(parseAudit(a.data));
    if (f.ok) setFailed(parseFailedDocuments(f.data));
    setOverview(o.ok ? parseUsersOverview(o.data) : []);
  }, []);

  async function retry(doc: FailedDocument) {
    setBusyId(doc.documentId);
    setNotice(null);
    const result = await callApi(
      "POST",
      `/admin/failed-documents/${encodeURIComponent(doc.documentId)}/retry`,
    );
    setBusyId(null);
    setNotice(
      result.ok
        ? { kind: "ok", text: `Queued again for ${doc.userName}.` }
        : { kind: "error", text: result.message },
    );
    await reload();
  }

  useEffect(() => {
    // Initial load from the API; state is set once the requests resolve.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void reload();
  }, [reload]);

  /** Open the user's dashboard read-only (S-15.2); the banner's Exit brings the admin back. */
  async function viewAs(row: UserOverview) {
    setBusyId(row.id);
    setNotice(null);
    const result = await startViewAs(row.id);
    if (!result.ok) {
      setBusyId(null);
      setNotice({ kind: "error", text: result.message });
      return;
    }
    // A full load, not router.push and refresh: the refresh can cancel the push, and the query
    // cache still holds the admin's own data. The banner's Exit does the same.
    // eslint-disable-next-line @next/next/no-location-assign-relative-destination -- a full load
    window.location.assign("/overview");
  }

  async function act(user: ManagedUser, label: string, call: () => ReturnType<typeof callApi>) {
    setBusyId(user.id);
    setNotice(null);
    const result = await call();
    setBusyId(null);
    setNotice(
      result.ok
        ? { kind: "ok", text: `${user.displayName}: ${label}.` }
        : { kind: "error", text: result.message },
    );
    await reload();
  }

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">Admin</h1>
        {!creating && (
          <Button
            onClick={() => {
              setCreating(true);
              setResetting(null);
              setNotice(null);
            }}
          >
            <UserPlus aria-hidden />
            New user
          </Button>
        )}
      </div>

      {backup && (
        <div
          role="alert"
          className="rounded-lg border border-destructive/40 px-3 py-2 text-sm text-destructive"
          data-testid="backup-warning"
        >
          {backup}
        </div>
      )}

      {notice && (
        <div
          role={notice.kind === "error" ? "alert" : "status"}
          className={cn(
            "rounded-lg border px-3 py-2 text-sm",
            notice.kind === "error" && "border-destructive/40 text-destructive",
          )}
        >
          {notice.text}
          {notice.password && (
            <>
              {" "}
              Temporary password:{" "}
              <code className="rounded bg-muted px-1 font-mono" data-testid="temp-password">
                {notice.password}
              </code>
            </>
          )}
        </div>
      )}

      {creating && (
        <NewUserForm
          onCancel={() => setCreating(false)}
          onCreated={async (name, password) => {
            setCreating(false);
            setNotice({
              kind: "ok",
              text: `Created ${name}. They choose their own password when they first sign in.`,
              password,
            });
            await reload();
          }}
        />
      )}

      {resetting && (
        <ResetPasswordForm
          user={resetting}
          onCancel={() => setResetting(null)}
          onDone={async (password) => {
            const name = resetting.displayName;
            setResetting(null);
            setNotice({
              kind: "ok",
              text: `Reset the password of ${name}. They're signed out everywhere.`,
              password,
            });
            await reload();
          }}
        />
      )}

      <UsersOverview
        rows={overview}
        selfId={selfId}
        busyId={busyId}
        onViewAs={(row) => void viewAs(row)}
      />

      <AiCostsSection onChanged={() => void reload()} />

      <section aria-labelledby="users-heading" className="flex flex-col gap-2">
        <h2 id="users-heading" className="text-base font-medium">
          Users
        </h2>
        {users === null ? (
          <div aria-busy="true" className="h-24 animate-pulse rounded-xl bg-muted" />
        ) : (
          <ul className="divide-y rounded-xl ring-1 ring-foreground/10" data-testid="users-list">
            {users.map((user) => (
              <li
                key={user.id}
                className="flex items-center gap-3 px-3 py-2.5"
                data-testid="user-row"
                data-email={user.email}
              >
                <div className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate text-sm font-medium">
                    {user.displayName}
                    {user.id === selfId && (
                      <span className="font-normal text-muted-foreground"> (you)</span>
                    )}
                  </span>
                  <span className="truncate text-xs text-muted-foreground">{user.email}</span>
                </div>
                <div className="flex shrink-0 flex-wrap justify-end gap-1 text-xs">
                  <Badge>{roleLabel(user.role)}</Badge>
                  {user.status === "disabled" && <Badge tone="danger">Disabled</Badge>}
                  {user.mustChangePassword && user.status === "active" && (
                    <Badge tone="muted">Temporary password</Badge>
                  )}
                </div>
                {user.id === selfId ? (
                  <span className="size-8 shrink-0" />
                ) : (
                  <UserActions
                    user={user}
                    busy={busyId === user.id}
                    onReset={() => {
                      setResetting(user);
                      setCreating(false);
                      setNotice(null);
                    }}
                    onAct={act}
                  />
                )}
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="failed-heading" className="flex flex-col gap-2">
        <h2 id="failed-heading" className="text-base font-medium">
          Failed documents
        </h2>
        {failed.length === 0 ? (
          <p className="text-sm text-muted-foreground">No failed documents.</p>
        ) : (
          <ul
            className="divide-y rounded-xl ring-1 ring-foreground/10"
            data-testid="failed-documents"
          >
            {failed.map((doc) => (
              <li
                key={doc.documentId}
                className="flex items-center gap-3 px-3 py-2.5"
                data-testid="failed-document"
              >
                <div className="flex min-w-0 flex-1 flex-col">
                  <span className="truncate text-sm font-medium">{doc.userName}</span>
                  <span className="truncate text-xs text-muted-foreground">
                    {describeFailure(doc)} · {formatWhen(doc.failedAt)}
                  </span>
                </div>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={busyId === doc.documentId}
                  onClick={() => void retry(doc)}
                >
                  {busyId === doc.documentId ? (
                    <Loader2 className="animate-spin" aria-hidden />
                  ) : (
                    <RotateCcw aria-hidden />
                  )}
                  Retry
                </Button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section aria-labelledby="audit-heading" className="flex flex-col gap-2">
        <h2 id="audit-heading" className="text-base font-medium">
          Recent activity
        </h2>
        {audit.length === 0 ? (
          <p className="text-sm text-muted-foreground">No admin actions yet.</p>
        ) : (
          <ul className="flex flex-col gap-1.5" data-testid="audit-list">
            {audit.map((entry) => (
              <li key={entry.id} className="flex flex-wrap gap-x-3 text-sm">
                <time dateTime={entry.at} className="w-36 shrink-0 text-muted-foreground">
                  {formatWhen(entry.at)}
                </time>
                <span className="min-w-0">{describeAudit(entry)}</span>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function Badge({
  children,
  tone = "default",
}: {
  children: ReactNode;
  tone?: "default" | "muted" | "danger";
}) {
  return (
    <span
      className={cn(
        "rounded-md px-1.5 py-0.5",
        tone === "default" && "bg-secondary text-secondary-foreground",
        tone === "muted" && "text-muted-foreground ring-1 ring-foreground/10",
        tone === "danger" && "bg-destructive/10 text-destructive",
      )}
    >
      {children}
    </span>
  );
}

function UserActions({
  user,
  busy,
  onReset,
  onAct,
}: {
  user: ManagedUser;
  busy: boolean;
  onReset: () => void;
  onAct: (
    user: ManagedUser,
    label: string,
    call: () => ReturnType<typeof callApi>,
  ) => Promise<void>;
}) {
  const base = `/admin/users/${user.id}`;
  const newRole = user.role === "admin" ? "user" : "admin";
  return (
    <DropdownMenu>
      <DropdownMenuTrigger
        aria-label={`Actions for ${user.displayName}`}
        disabled={busy}
        className="flex size-8 shrink-0 items-center justify-center rounded-lg outline-none hover:bg-muted focus-visible:ring-3 focus-visible:ring-ring/50 disabled:opacity-50"
      >
        {busy ? (
          <Loader2 className="size-4 animate-spin" aria-hidden />
        ) : (
          <MoreHorizontal className="size-4" aria-hidden />
        )}
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-48">
        <DropdownMenuItem onClick={onReset}>
          <KeyRound aria-hidden />
          Reset password
        </DropdownMenuItem>
        <DropdownMenuItem
          onClick={() =>
            void onAct(user, `now ${newRole === "admin" ? "an admin" : "a user"}`, () =>
              callApi("PUT", `${base}/role`, { role: newRole }),
            )
          }
        >
          {newRole === "admin" ? "Make admin" : "Make user"}
        </DropdownMenuItem>
        {user.status === "active" ? (
          <DropdownMenuItem
            variant="destructive"
            onClick={() =>
              void onAct(user, "disabled and signed out", () => callApi("POST", `${base}/disable`))
            }
          >
            Disable
          </DropdownMenuItem>
        ) : (
          <DropdownMenuItem
            onClick={() => void onAct(user, "enabled", () => callApi("POST", `${base}/enable`))}
          >
            Enable
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

function TempPasswordField({ id }: { id: string }) {
  const [value, setValue] = useState("");
  return (
    <div className="flex flex-col gap-2">
      <Label htmlFor={id}>Temporary password</Label>
      <div className="flex gap-2">
        <Input
          id={id}
          name="password"
          type="text"
          autoComplete="off"
          spellCheck={false}
          value={value}
          onChange={(e) => setValue(e.target.value)}
          className="font-mono"
        />
        <Button type="button" variant="outline" onClick={() => setValue(generatePassword())}>
          Generate
        </Button>
      </div>
    </div>
  );
}

function NewUserForm({
  onCancel,
  onCreated,
}: {
  onCancel: () => void;
  onCreated: (name: string, password: string) => Promise<void>;
}) {
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const hydrated = useHydrated();

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const email = String(form.get("email") ?? "").trim();
    const name = String(form.get("name") ?? "").trim();
    const password = String(form.get("password") ?? "");
    const problem = !/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)
      ? "Enter a valid email."
      : !name
        ? "Enter a name."
        : newPasswordProblem(password);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const result = await callApi("POST", "/admin/users", {
      email,
      display_name: name,
      password,
      role: form.get("role"),
    });
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    await onCreated(name, password);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>New user</CardTitle>
        <CardDescription>
          They can sign in with the temporary password, then choose their own.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="flex flex-col gap-4" noValidate>
          <div className="grid gap-4 sm:grid-cols-2">
            <div className="flex flex-col gap-2">
              <Label htmlFor="new-email">Email</Label>
              <Input id="new-email" name="email" type="email" autoComplete="off" autoFocus />
            </div>
            <div className="flex flex-col gap-2">
              <Label htmlFor="new-name">Name</Label>
              <Input id="new-name" name="name" autoComplete="off" maxLength={200} />
            </div>
          </div>
          <div className="grid gap-4 sm:grid-cols-[1fr_10rem]">
            <TempPasswordField id="new-password" />
            <div className="flex flex-col gap-2">
              <Label htmlFor="new-role">Role</Label>
              <NativeSelect id="new-role" name="role" defaultValue="user">
                <option value="user">User</option>
                <option value="admin">Admin</option>
              </NativeSelect>
            </div>
          </div>
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex gap-2">
            <Button type="submit" disabled={pending || !hydrated}>
              {pending && <Loader2 className="animate-spin" aria-hidden />}
              Create user
            </Button>
            <Button type="button" variant="ghost" onClick={onCancel}>
              Cancel
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}

function ResetPasswordForm({
  user,
  onCancel,
  onDone,
}: {
  user: ManagedUser;
  onCancel: () => void;
  onDone: (password: string) => Promise<void>;
}) {
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const hydrated = useHydrated();

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const password = String(new FormData(event.currentTarget).get("password") ?? "");
    const problem = newPasswordProblem(password);
    if (problem) {
      setError(problem);
      return;
    }
    setPending(true);
    setError(null);
    const result = await callApi("POST", `/admin/users/${user.id}/reset-password`, { password });
    setPending(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    await onDone(password);
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Reset password for {user.displayName}</CardTitle>
        <CardDescription>
          They&apos;re signed out everywhere and choose a new password when they next sign in.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={onSubmit} className="flex flex-col gap-4" noValidate>
          <TempPasswordField id="reset-password" />
          {error && (
            <p role="alert" className="text-sm text-destructive">
              {error}
            </p>
          )}
          <div className="flex gap-2">
            <Button type="submit" disabled={pending || !hydrated}>
              {pending && <Loader2 className="animate-spin" aria-hidden />}
              Reset password
            </Button>
            <Button type="button" variant="ghost" onClick={onCancel}>
              Cancel
            </Button>
          </div>
        </form>
      </CardContent>
    </Card>
  );
}
