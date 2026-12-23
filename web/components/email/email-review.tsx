"use client";

import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import Link from "next/link";
import { Check, ChevronRight, Eye, EyeOff, RotateCw, Search, Undo2 } from "lucide-react";

import { EmailPreview } from "@/components/email/email-preview";
import { EmailRow } from "@/components/email/email-row";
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
  FILTERS,
  LATEST_SESSION_PATH,
  POLL_MS,
  PRESETS_PATH,
  SENDER_RULES_PATH,
  SESSIONS_PATH,
  advancePath,
  allTicked,
  applyDecision,
  applyTicks,
  batches,
  decisionsPath,
  emailCount,
  filterCounts,
  filterRows,
  isSkipped,
  nextStep,
  pagePath,
  pageSummary,
  parseBroughtBack,
  parsePage,
  parsePresets,
  parseSenderRuleSet,
  parseSession,
  rowsOf,
  selectAllFrom,
  senderOf,
  senderRulePath,
  sessionPath,
  stillWorking,
  tickBatches,
  ticksPath,
  toProcess,
  toSkip,
  toggleAll,
  visibleRows,
  type DecisionAction,
  type Email,
  type FilterKey,
  type LabelStatus,
  type Presets,
  type Row,
  type SenderRuleKind,
  type Session,
  type TickChange,
} from "@/lib/mail-review";
import { cn } from "cn";

const CUSTOM = "custom";

/**
 * The Email tab (S-31.4, S-31.5, architecture §8.3): search a connected Gmail account, then pick
 * which of the page's 50 emails to process. Each email comes with the AI quick read, its default
 * tick, and its group and markers; filter chips narrow the list, and the preview shows an email's
 * text and the first page of its attachment. "Process selected" and "Skip the rest" decide the
 * page; skipped emails stay hidden unless shown, with undo. A sender can be always skipped or
 * always processed. "Next 50" shows the next page, loaded in the background.
 */
export function EmailReview() {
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
  const [showSkipped, setShowSkipped] = useState(false);
  const [waiting, setWaiting] = useState(false); // "Next 50" asked; the page isn't loaded yet
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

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

  /** Show the page loaded ahead. */
  const advance = useCallback(
    async (id: string) => {
      const moved = await callApi<unknown>("POST", advancePath(id));
      setWaiting(false);
      if (!moved.ok) {
        setError(moved.message);
        return;
      }
      setFilter("all");
      setExpanded(new Set());
      setShowSkipped(false);
      setNotice(null);
      await loadPage(parseSession(moved.data));
      window.scrollTo({ top: 0 });
    },
    [loadPage],
  );

  useEffect(() => {
    let live = true;
    void Promise.all([
      callApi<unknown>("GET", CONNECTED_ACCOUNTS_PATH),
      callApi<unknown>("GET", PRESETS_PATH),
      callApi<unknown>("GET", LATEST_SESSION_PATH),
    ]).then(async ([found, choices, latest]) => {
      if (!live) return;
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
  const rows = useMemo(() => visibleRows(allRows, showSkipped), [allRows, showSkipped]);
  const skippedCount = allRows.filter(isSkipped).length;
  const counts = useMemo(() => filterCounts(rows), [rows]);
  const shown = useMemo(() => filterRows(rows, filter), [rows, filter]);
  const selected = toProcess(allRows);
  const rest = toSkip(emails);

  const changeTicks = async (change: TickChange) => {
    if (!session || change.ticked.length + change.unticked.length === 0) return;
    setError(null);
    setEmails((current) => applyTicks(current, change));
    for (const batch of tickBatches(change)) {
      const result = await callApi<unknown>("PUT", ticksPath(session.id), batch);
      if (!result.ok) {
        setError(result.message);
        await refresh(session.id); // show what was saved
        return;
      }
    }
  };

  /** Process, skip or bring back `ids`; false (with the error shown) when the API refused. */
  const decideEmails = async (action: DecisionAction, ids: string[]): Promise<boolean> => {
    if (!session || ids.length === 0) return false;
    setError(null);
    setBusy(true);
    try {
      for (const batch of batches(ids)) {
        const result = await callApi<unknown>("POST", decisionsPath(session.id), {
          action,
          ids: batch,
        });
        if (!result.ok) {
          setError(result.message);
          await refresh(session.id);
          return false;
        }
      }
      setEmails((current) => applyDecision(current, ids, action));
      return true;
    } finally {
      setBusy(false);
    }
  };

  const processSelected = async () => {
    const ids = selected;
    if (await decideEmails("process", ids)) {
      setNotice({ text: `${emailCount(ids.length)} queued for processing.` });
    }
  };

  const skipRest = async () => {
    const ids = rest;
    if (await decideEmails("skip", ids)) {
      setNotice({
        text: `Skipped ${emailCount(ids.length)}.`,
        undo: async () => {
          if (await decideEmails("unskip", ids)) setNotice(null);
        },
      });
    }
  };

  const bringBack = async (row: Row) => {
    const ids = [row.lead, ...row.others].filter((e) => e.decision === "skipped").map((e) => e.id);
    if (await decideEmails("unskip", ids)) setNotice(null);
  };

  const setRule = async (email: Email, rule: SenderRuleKind) => {
    const sender = senderOf(email);
    if (!sender) return;
    setError(null);
    setBusy(true);
    const result = await callApi<unknown>("PUT", SENDER_RULES_PATH, { sender, rule });
    setBusy(false);
    if (!result.ok) {
      setError(result.message);
      return;
    }
    const saved = parseSenderRuleSet(result.data);
    const onPage = new Set(emails.map((e) => e.id));
    const here = saved.changed.filter((id) => onPage.has(id));
    if (rule === "always_skip") {
      setEmails((current) => applyDecision(current, here, "skip", "sender_rule"));
    } else {
      setEmails((current) => applyTicks(current, { ticked: here, unticked: [] }));
    }
    setNotice({
      text:
        rule === "always_skip"
          ? `Emails from ${sender} will always be skipped.`
          : `Emails from ${sender} will always be selected.`,
      undo: async () => {
        const removed = await callApi<unknown>("DELETE", senderRulePath(saved.rule.id));
        if (!removed.ok) {
          setError(removed.message);
          return;
        }
        setNotice(null);
        if (rule === "always_skip") {
          const back = parseBroughtBack(removed.data);
          setEmails((current) => applyDecision(current, back, "unskip"));
        } else {
          await changeTicks({ ticked: [], unticked: here });
        }
      },
    });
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
    setShowSkipped(false);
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
  if (!session || searching) {
    return (
      <Shell>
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
            {(skippedCount > 0 || showSkipped) && (
              <Button
                variant="ghost"
                size="sm"
                className="ml-auto"
                aria-pressed={showSkipped}
                onClick={() => setShowSkipped((on) => !on)}
              >
                {showSkipped ? <EyeOff aria-hidden /> : <Eye aria-hidden />}
                {showSkipped ? "Hide skipped" : `Show skipped (${skippedCount})`}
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
            <Button disabled={busy || selected.length === 0} onClick={() => void processSelected()}>
              <Check aria-hidden />
              Process {selected.length} selected
            </Button>
            <Button
              variant="outline"
              disabled={busy || rest.length === 0}
              onClick={() => void skipRest()}
            >
              Skip the rest
            </Button>
            <div className="ml-auto">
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
type Notice = { text: string; undo?: () => Promise<void> };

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
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const result = await callApi<unknown>("POST", SESSIONS_PATH, {
      account_id: accountId,
      preset,
      date_range: dateRange,
      query: preset === CUSTOM ? query : null,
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
        </div>
      </div>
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
