"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import Link from "next/link";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import {
  Check,
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  RotateCw,
  Search,
  Undo2,
} from "lucide-react";

import { EmailPreview } from "@/components/email/email-preview";
import { EmailRow } from "@/components/email/email-row";
import { NewEmails } from "@/components/email/new-emails";
import { useReviewActions } from "@/components/email/use-review-actions";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { NativeSelect } from "@/components/ui/native-select";
import { callApi } from "@/lib/api";
import {
  CONNECTED_ACCOUNTS_PATH,
  SETTINGS_SECTION,
  parseConnectedAccounts,
  type ConnectedAccount,
} from "@/lib/connected-accounts";
import {
  CUSTOM_DATES,
  FILTERS,
  LATEST_SESSION_PATH,
  POLL_MS,
  PRESETS_PATH,
  SESSIONS_PATH,
  SYNC_NEW_PATH,
  advancePath,
  backPath,
  allTicked,
  customDatesError,
  decisionsPath,
  filterCounts,
  filterRows,
  isHidden,
  localToday,
  nextStep,
  pagePath,
  pageSummary,
  parseNew,
  parsePage,
  parsePresets,
  parseSession,
  rowsOf,
  selectAllFrom,
  senderOf,
  sessionPath,
  stillWorking,
  ticksPath,
  toProcess,
  toSkip,
  toggleAll,
  viewFromParams,
  visibleRows,
  waitingCount,
  type Email,
  type EmailView,
  type FilterKey,
  type LabelStatus,
  type Presets,
  type Session,
} from "@/lib/mail-review";
import { cn } from "cn";

const CUSTOM = "custom";

/**
 * The Email tab (S-31.4, S-31.5, architecture §8.3): search a connected Gmail account, then pick
 * which of the page's 50 emails to process. Each email comes with the AI quick read, its default
 * tick, and its group and markers; filter chips narrow the list, and the preview shows an email's
 * text and the first page of its attachment. "Process selected" and "Skip the rest" decide the
 * page; skipped emails and promotions stay hidden unless shown, with undo. A sender can be always skipped or
 * always processed. "Next 50" shows the next page, loaded in the background; "Previous 50" goes
 * back to a page already seen, to change a decision there (S-34.15).
 *
 * S-32.3: "New from Gmail" (`?view=new`) lists the emails ongoing sync found instead.
 */
export function EmailReview() {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const emailView = viewFromParams(new URLSearchParams(searchParams.toString()));
  const [newCount, setNewCount] = useState<number | null>(null);
  const [accounts, setAccounts] = useState<ConnectedAccount[] | null>(null);
  const [presets, setPresets] = useState<Presets | null>(null);
  const [session, setSession] = useState<Session | null>(null);
  const [view, setView] = useState<PageView | null>(null);
  const [emails, setEmails] = useState<Email[]>([]);
  const [searching, setSearching] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [filter, setFilter] = useState<FilterKey>("all");
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());
  const [preview, setPreview] = useState<Email | null>(null);
  const [showHidden, setShowHidden] = useState(false);
  const [waiting, setWaiting] = useState(false); // "Next 50" asked; the page isn't loaded yet

  /** Show the page in view of `next`. */
  const loadPage = useCallback(async (next: Session) => {
    const number = Math.min(next.currentPage, next.pageNo);
    const found = await callApi<unknown>("GET", pagePath(next.id, number));
    if (!found.ok) {
      setError(found.message);
      return;
    }
    const parsed = parsePage(found.data);
    setEmails(parsed.emails);
    setView({ page: parsed.page, labelStatus: parsed.labelStatus, reviewed: parsed.reviewed });
    setSession(parsed.session);
  }, []);

  /** Read the search again, and the page in view once there is one. */
  const refresh = useCallback(
    async (id: string) => {
      const found = await callApi<unknown>("GET", sessionPath(id));
      if (!found.ok) {
        setError(found.message);
        return;
      }
      const next = parseSession(found.data);
      if (next.pageNo > 0) await loadPage(next);
      else setSession(next);
    },
    [loadPage],
  );

  const reloadPage = useCallback(async () => {
    if (session) await refresh(session.id);
  }, [session, refresh]);
  const paths = useMemo(
    () => (session ? { ticks: ticksPath(session.id), decisions: decisionsPath(session.id) } : null),
    [session],
  );
  const {
    busy,
    notice,
    setNotice,
    changeTicks,
    processSelected,
    skipRest,
    bringBack,
    retry: retryImport,
    setRule,
  } = useReviewActions({ paths, emails, setEmails, setError, reload: reloadPage });

  /** Move to another page: the one loaded ahead (`advancePath`) or the one before (`backPath`). */
  const move = useCallback(
    async (path: string) => {
      const moved = await callApi<unknown>("POST", path);
      setWaiting(false);
      if (!moved.ok) {
        setError(moved.message);
        return;
      }
      setFilter("all");
      setExpanded(new Set());
      setShowHidden(false);
      setNotice(null);
      await loadPage(parseSession(moved.data));
      window.scrollTo({ top: 0 });
    },
    [loadPage, setNotice],
  );
  const advance = useCallback((id: string) => move(advancePath(id)), [move]);

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", CONNECTED_ACCOUNTS_PATH),
      callApi<unknown>("GET", PRESETS_PATH),
      callApi<unknown>("GET", LATEST_SESSION_PATH),
      callApi<unknown>("GET", SYNC_NEW_PATH),
    ]).then(async ([found, choices, latest, fresh]) => {
      if (!live) return;
      if (fresh.ok) setNewCount(waitingCount(rowsOf(parseNew(fresh.data).emails)));
      if (!found.ok) {
        setLoadError(found.message);
        return;
      }
      if (!choices.ok) {
        setLoadError(choices.message);
        return;
      }
      setAccounts(parseConnectedAccounts(found.data));
      setPresets(parsePresets(choices.data));
      if (latest.ok) await refresh(parseSession(latest.data).id);
      else if (latest.status !== 404) setLoadError(latest.message);
    });
    return () => {
      live = false;
    };
  }, [refresh]);

  // The first page, the quick read of the page in view, or the next page asked for: check again.
  const pageLabel = view?.labelStatus ?? null;
  useEffect(() => {
    if (!session || !stillWorking(session, pageLabel, waiting)) return;
    const timer = setTimeout(() => {
      if (!waiting) {
        void refresh(session.id);
        return;
      }
      void callApi<unknown>("GET", sessionPath(session.id)).then(async (found) => {
        if (!found.ok) {
          setWaiting(false);
          setError(found.message);
          return;
        }
        const next = parseSession(found.data);
        const step = nextStep(next);
        if (step === "advance") return advance(next.id);
        if (step === "fetch" && next.status === "ready") {
          // The page in view is read but nothing loaded ahead: ask for the next page. A 409 means
          // it started meanwhile.
          const asked = await callApi<unknown>("POST", `${sessionPath(next.id)}/next`);
          if (asked.ok) return setSession(parseSession(asked.data));
          if (asked.status !== 409) {
            setWaiting(false);
            setError(asked.message);
          }
        }
        if (next.status === "failed") {
          setWaiting(false);
          setError(next.error ?? "Gmail couldn't be read. Try again.");
        }
        setSession(next);
      });
    }, POLL_MS);
    return () => clearTimeout(timer);
  }, [session, pageLabel, waiting, refresh, advance]);

  const allRows = useMemo(() => rowsOf(emails), [emails]);
  const rows = useMemo(() => visibleRows(allRows, showHidden), [allRows, showHidden]);
  const hiddenCount = allRows.filter(isHidden).length;
  const counts = useMemo(() => filterCounts(rows), [rows]);
  const shown = useMemo(() => filterRows(rows, filter), [rows, filter]);
  const selected = toProcess(allRows);
  const rest = toSkip(emails);

  const goBack = async () => {
    if (!session) return;
    setError(null);
    await move(backPath(session.id));
  };

  const goNext = async () => {
    if (!session) return;
    setError(null);
    const step = nextStep(session);
    if (step === "advance") return advance(session.id);
    if (step === "wait") return setWaiting(true);
    if (step === "fetch") {
      const result = await callApi<unknown>("POST", `${sessionPath(session.id)}/next`);
      if (!result.ok) {
        setError(result.message);
        return;
      }
      setSession(parseSession(result.data));
      setWaiting(true);
    }
  };

  const started = (next: Session) => {
    setSession(next);
    setView(null);
    setEmails([]);
    setFilter("all");
    setExpanded(new Set());
    setShowHidden(false);
    setWaiting(false);
    setNotice(null);
    setSearching(false);
  };

  const retry = async () => {
    if (!session) return;
    setError(null);
    const result = await callApi<unknown>("POST", `${sessionPath(session.id)}/next`);
    if (!result.ok) setError(result.message);
    else setSession(parseSession(result.data));
  };

  const go = (next: EmailView) => {
    router.replace(next === "new" ? `${pathname}?view=new` : pathname, { scroll: false });
  };
  const switcher = <ViewSwitch view={emailView} newCount={newCount} onChange={go} />;

  if (loadError) {
    return (
      <Shell>
        <p role="alert" className="text-sm text-destructive">
          {loadError}
        </p>
      </Shell>
    );
  }
  if (!accounts || !presets) {
    return (
      <Shell>
        <p className="text-sm text-muted-foreground">Loading…</p>
      </Shell>
    );
  }
  if (accounts.length === 0) {
    return (
      <Shell>
        <div className="flex flex-col items-start gap-3 rounded-lg border p-6">
          <p className="text-sm">Connect a Gmail account to find bills in your email.</p>
          <Link href={SETTINGS_SECTION} className="text-sm font-medium text-primary underline">
            Go to connected accounts
          </Link>
        </div>
      </Shell>
    );
  }
  if (emailView === "new") {
    return (
      <Shell>
        {switcher}
        <NewEmails onCount={setNewCount} />
      </Shell>
    );
  }
  if (!session || searching) {
    return (
      <Shell>
        {switcher}
        <SearchForm
          accounts={accounts}
          presets={presets}
          onStarted={started}
          onCancel={session ? () => setSearching(false) : undefined}
        />
      </Shell>
    );
  }

  const firstLoad = session.pageNo === 0 || !view;
  const step = nextStep(session);
  return (
    <Shell
      action={
        <Button variant="outline" size="sm" onClick={() => setSearching(true)}>
          <Search aria-hidden />
          New search
        </Button>
      }
    >
      {switcher}
      {session.status === "failed" && session.pageNo === 0 ? (
        <div className="flex flex-wrap items-center gap-3 rounded-lg border border-destructive/40 p-4">
          <p role="alert" className="flex-1 text-sm text-destructive">
            {session.error ?? "Gmail couldn't be read."}
          </p>
          <Button variant="outline" size="sm" onClick={() => void retry()}>
            <RotateCw aria-hidden />
            Try again
          </Button>
        </div>
      ) : (
        firstLoad && (
          <p className="text-sm text-muted-foreground" role="status">
            Reading 50 emails from Gmail…
          </p>
        )
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      {!firstLoad && view && (
        <>
          <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
            <p className="text-sm text-muted-foreground" data-testid="page-summary">
              {pageSummary(session, view.page, view.reviewed)}
            </p>
            {view.labelStatus === "pending" && (
              <p className="text-xs text-muted-foreground" role="status">
                Reading what each email is…
              </p>
            )}
            {view.labelStatus === "failed" && (
              <p className="text-xs text-muted-foreground" role="status">
                Couldn&apos;t sort these emails. Tick the ones to process yourself.
              </p>
            )}
            {(hiddenCount > 0 || showHidden) && (
              <Button
                variant="ghost"
                size="sm"
                className="ml-auto"
                aria-pressed={showHidden}
                onClick={() => setShowHidden((on) => !on)}
              >
                {showHidden ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
                {showHidden ? "Hide again" : `Show hidden (${hiddenCount})`}
              </Button>
            )}
          </div>
          <div
            role="group"
            aria-label="Filter"
            className="-mx-4 flex gap-2 overflow-x-auto px-4 pb-1 sm:mx-0 sm:flex-wrap sm:px-0"
          >
            {FILTERS.map((f) => (
              <button
                key={f.key}
                type="button"
                aria-pressed={filter === f.key}
                onClick={() => setFilter(f.key)}
                className={cn(
                  "inline-flex h-8 shrink-0 items-center gap-1.5 rounded-full border px-3 text-sm whitespace-nowrap transition-colors",
                  filter === f.key
                    ? "border-primary bg-primary text-primary-foreground"
                    : "hover:bg-muted",
                )}
              >
                {f.label}
                <span
                  className={cn(
                    "text-xs tabular-nums",
                    filter === f.key ? "text-primary-foreground/80" : "text-muted-foreground",
                  )}
                >
                  {counts[f.key]}
                </span>
              </button>
            ))}
          </div>
          <div className="flex items-center gap-3 rounded-md bg-muted/50 px-3 py-1.5">
            <p className="flex-1 text-sm" data-testid="selected-count">
              {selected.length} selected
            </p>
            <Button
              variant="ghost"
              size="sm"
              disabled={shown.length === 0}
              onClick={() => void changeTicks(toggleAll(shown))}
            >
              {allTicked(shown) ? "Clear all" : "Select all"}
              {filter !== "all" &&
                ` in ${FILTERS.find((f) => f.key === filter)?.label.toLowerCase()}`}
            </Button>
          </div>
          {notice && (
            <div
              role="status"
              className="flex items-center gap-3 rounded-md border px-3 py-1.5"
              data-testid="review-notice"
            >
              <p className="min-w-0 flex-1 text-sm break-words">{notice.text}</p>
              {notice.undo && (
                <Button
                  variant="ghost"
                  size="sm"
                  disabled={busy}
                  onClick={() => void notice.undo?.()}
                >
                  <Undo2 aria-hidden />
                  Undo
                </Button>
              )}
            </div>
          )}
          {shown.length === 0 ? (
            <p className="py-8 text-center text-sm text-muted-foreground">
              No emails here on this page.
            </p>
          ) : (
            <ul className="rounded-lg border" aria-label="Emails">
              {shown.map((row) => (
                <EmailRow
                  key={row.lead.id}
                  row={row}
                  expanded={expanded.has(row.lead.id)}
                  onToggleExpand={() =>
                    setExpanded((current) => {
                      const next = new Set(current);
                      if (!next.delete(row.lead.id)) next.add(row.lead.id);
                      return next;
                    })
                  }
                  onTick={(ticked) =>
                    void changeTicks(
                      ticked
                        ? { ticked: [row.lead.id], unticked: [] }
                        : { ticked: [], unticked: [row.lead.id] },
                    )
                  }
                  onOpen={setPreview}
                  onSelectSender={() => void changeTicks(selectAllFrom(rows, senderOf(row.lead)))}
                  onRule={(rule) => void setRule(row.lead, rule)}
                  onBringBack={() => void bringBack(row)}
                  onRetry={() => void retryImport(row)}
                />
              ))}
            </ul>
          )}
          {/* Stays on screen while the 50 rows scroll: above the phone's bottom navigation (3.5rem
              and the safe area), at the bottom of the window from md up. */}
          <div
            className="sticky bottom-[calc(3.5rem+env(safe-area-inset-bottom))] z-30 -mx-4 flex flex-wrap items-center gap-2 border-t bg-background/95 px-4 py-3 backdrop-blur supports-[backdrop-filter]:bg-background/80 md:bottom-0 md:mx-0 md:px-0"
            data-testid="review-actions"
          >
            <Button
              disabled={busy || selected.length === 0}
              onClick={() => void processSelected(selected)}
            >
              <Check aria-hidden />
              Process {selected.length} selected
            </Button>
            <Button
              variant="outline"
              disabled={busy || rest.length === 0}
              onClick={() => void skipRest(rest)}
            >
              Skip the rest
            </Button>
            <div className="ml-auto flex items-center gap-2">
              {view.page > 1 && (
                <Button variant="outline" disabled={busy || waiting} onClick={() => void goBack()}>
                  <ChevronLeft aria-hidden />
                  Previous 50
                </Button>
              )}
              {step === "done" ? (
                <p className="text-sm text-muted-foreground">That&apos;s every email found.</p>
              ) : (
                <Button variant="outline" disabled={busy || waiting} onClick={() => void goNext()}>
                  {waiting ? "Loading next 50…" : "Next 50"}
                  {!waiting && <ChevronRight aria-hidden />}
                </Button>
              )}
            </div>
          </div>
        </>
      )}
      <EmailPreview email={preview} onClose={() => setPreview(null)} />
    </Shell>
  );
}

type PageView = { page: number; labelStatus: LabelStatus; reviewed: number };

/** Search results or "New from Gmail", with how many new emails wait for a decision. */
function ViewSwitch({
  view,
  newCount,
  onChange,
}: {
  view: EmailView;
  newCount: number | null;
  onChange: (view: EmailView) => void;
}) {
  const options: { key: EmailView; label: string }[] = [
    { key: "search", label: "Search" },
    { key: "new", label: "New from Gmail" },
  ];
  return (
    <div role="group" aria-label="View" className="inline-flex self-start rounded-lg border p-0.5">
      {options.map((o) => (
        <button
          key={o.key}
          type="button"
          aria-pressed={view === o.key}
          onClick={() => onChange(o.key)}
          className={cn(
            "inline-flex h-8 items-center gap-1.5 rounded-md px-3 text-sm transition-colors",
            view === o.key
              ? "bg-muted font-medium text-foreground"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {o.label}
          {o.key === "new" && newCount !== null && newCount > 0 && (
            <span
              className="rounded-full bg-primary px-1.5 text-xs leading-5 text-primary-foreground tabular-nums"
              data-testid="new-count"
            >
              {newCount}
            </span>
          )}
        </button>
      ))}
    </div>
  );
}

function Shell({ children, action }: { children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-4">
      <div className="flex items-center justify-between gap-3">
        <h1 className="text-xl font-semibold">Email</h1>
        {action}
      </div>
      {children}
    </div>
  );
}

function SearchForm({
  accounts,
  presets,
  onStarted,
  onCancel,
}: {
  accounts: readonly ConnectedAccount[];
  presets: Presets;
  onStarted: (session: Session) => void;
  onCancel?: () => void;
}) {
  const usable = accounts.filter((a) => a.status === "connected");
  const [accountId, setAccountId] = useState(usable[0]?.id ?? "");
  const [preset, setPreset] = useState(presets.presets[0]?.key ?? "");
  const [dateRange, setDateRange] = useState(presets.dateRanges[0]?.key ?? "");
  const [query, setQuery] = useState("");
  const today = localToday();
  const [dateFrom, setDateFrom] = useState("");
  const [dateTo, setDateTo] = useState(today);
  const since = presets.presets.find((p) => p.key === preset)?.since ?? null;
  const ownDates = !since && dateRange === CUSTOM_DATES;
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    const wrong = ownDates ? customDatesError(dateFrom, dateTo, today) : null;
    setError(wrong);
    if (wrong) return;
    setBusy(true);
    const result = await callApi<unknown>("POST", SESSIONS_PATH, {
      account_id: accountId,
      preset,
      date_range: dateRange,
      query: preset === CUSTOM ? query : null,
      ...(ownDates ? { date_from: dateFrom, date_to: dateTo } : {}),
    });
    setBusy(false);
    if (!result.ok) setError(result.message);
    else onStarted(parseSession(result.data));
  };

  return (
    <form
      onSubmit={(e) => void submit(e)}
      className="flex max-w-xl flex-col gap-4 rounded-lg border p-4"
      aria-label="Search Gmail"
    >
      <p className="text-sm text-muted-foreground">
        Find bills in your Gmail, 50 emails at a time. Nothing is imported until you choose.
      </p>
      {usable.length === 0 && (
        <p role="alert" className="text-sm text-destructive">
          Your Gmail needs reconnecting.{" "}
          <Link href={SETTINGS_SECTION} className="underline">
            Reconnect it in Settings
          </Link>
          .
        </p>
      )}
      <div className="flex flex-col gap-1.5">
        <Label htmlFor="mail-account">Account</Label>
        <NativeSelect
          id="mail-account"
          value={accountId}
          onChange={(e) => setAccountId(e.target.value)}
        >
          {accounts.map((a) => (
            <option key={a.id} value={a.id} disabled={a.status !== "connected"}>
              {a.email}
              {a.status !== "connected" ? " (needs reconnecting)" : ""}
            </option>
          ))}
        </NativeSelect>
      </div>
      <div className="grid gap-4 sm:grid-cols-2">
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="mail-preset">Look for</Label>
          <NativeSelect id="mail-preset" value={preset} onChange={(e) => setPreset(e.target.value)}>
            {presets.presets.map((p) => (
              <option key={p.key} value={p.key}>
                {p.label}
              </option>
            ))}
          </NativeSelect>
        </div>
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="mail-range">Dates</Label>
          {since ? (
            <NativeSelect id="mail-range" value="since" disabled>
              <option value="since">Since {since.slice(0, 4)}</option>
            </NativeSelect>
          ) : (
            <NativeSelect
              id="mail-range"
              value={dateRange}
              onChange={(e) => setDateRange(e.target.value)}
            >
              {presets.dateRanges.map((r) => (
                <option key={r.key} value={r.key}>
                  {r.label}
                </option>
              ))}
            </NativeSelect>
          )}
        </div>
      </div>
      {ownDates && (
        <div className="grid grid-cols-2 gap-4">
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="mail-from">From</Label>
            <Input
              id="mail-from"
              type="date"
              value={dateFrom}
              max={dateTo || today}
              onChange={(e) => setDateFrom(e.target.value)}
              required
            />
          </div>
          <div className="flex flex-col gap-1.5">
            <Label htmlFor="mail-to">To</Label>
            <Input
              id="mail-to"
              type="date"
              value={dateTo}
              min={dateFrom || undefined}
              onChange={(e) => setDateTo(e.target.value)}
              required
            />
          </div>
        </div>
      )}
      {preset === CUSTOM && (
        <div className="flex flex-col gap-1.5">
          <Label htmlFor="mail-query">Gmail search</Label>
          <Input
            id="mail-query"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="from:dewa.gov.ae has:attachment"
            required
          />
        </div>
      )}
      {error && (
        <p role="alert" className="text-sm text-destructive">
          {error}
        </p>
      )}
      <div className="flex gap-2">
        <Button type="submit" disabled={busy || !accountId || usable.length === 0}>
          <Search aria-hidden />
          {busy ? "Searching…" : "Search"}
        </Button>
        {onCancel && (
          <Button type="button" variant="ghost" onClick={onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </form>
  );
}
