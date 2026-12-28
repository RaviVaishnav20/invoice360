// The Gmail review screen (S-31.4, architecture §8.3): parsing the API's answers, the rows shown
// (one per email, or one per group of emails about the same order or PNR), the filter chips with
// their counts, and what "Select all" ticks. S-31.5 adds deciding (process, skip, undo), sender
// rules, skipped emails and promotions hidden unless shown, and "Next 50" with the next page loaded ahead.
// S-32.3 adds the "New from Gmail" view: the emails ongoing sync found, from every account.
// S-34.30 adds "Custom dates": a search from one day to another.

import { formatMoney } from "./invoices";

export const PRESETS_PATH = "/mail/presets";
export const SESSIONS_PATH = "/mail/sessions";
export const LATEST_SESSION_PATH = "/mail/sessions/latest";
export const SENDER_RULES_PATH = "/mail/sender-rules";
/** The API takes at most this many tick changes per call. */
export const MAX_TICK_CHANGES = 100;
/** How often a loading page, or one whose quick read is pending, is checked again. */
export const POLL_MS = 2000;
/** The emails sync found (S-32.3), and where their ticks and decisions go. */
export const SYNC_NEW_PATH = "/mail/sync/new";
export const SYNC_PATHS = { ticks: "/mail/sync/ticks", decisions: "/mail/sync/decisions" };
/** How often the New view looks for emails sync found since. Sync runs every 5 minutes. */
export const NEW_POLL_MS = 60_000;

/** A search or a date range. `since`: a search with a start date of its own (YYYY-MM-DD, S-34.20),
 * which ignores the date range. */
export type Choice = { key: string; label: string; since?: string | null };
export type Presets = { presets: Choice[]; dateRanges: Choice[] };

/** The date range searched from one day to another, both included (S-34.30). */
export const CUSTOM_DATES = "custom";

/** Today on this device as YYYY-MM-DD: the latest day a custom date range can start. */
export function localToday(now: Date = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
}

/** What is wrong with custom dates (YYYY-MM-DD), the API's words; null when they can be searched. */
export function customDatesError(from: string, to: string, today: string): string | null {
  if (!from || !to) return "Choose the from and to dates.";
  if (from > to) return "The from date must be on or before the to date.";
  if (from > today) return "The from date can't be in the future.";
  return null;
}

export type SessionStatus = "loading" | "ready" | "failed";
export type LabelStatus = "pending" | "done" | "failed" | null;

export type Session = {
  id: string;
  accountId: string;
  preset: string;
  dateRange: string;
  status: SessionStatus;
  /** Pages loaded; one more than `currentPage` when the next is loaded ahead. */
  pageNo: number;
  /** The page the user is looking at. */
  currentPage: number;
  estimate: number | null;
  hasMore: boolean;
  error: string | null;
  labelStatus: LabelStatus;
};

export type Attachment = {
  filename: string;
  mimeType: string;
  size: number;
  encrypted: boolean | null;
};

export type Label = {
  kind: string;
  merchant: string | null;
  amount: string | null;
  currency: string | null;
  keyDetail: string | null;
  reason: string;
  confidence: "high" | "medium" | "low";
};

export type Marker = "already_imported" | "matches_invoice" | "pays_invoice";
export type Decision = "processed" | "skipped";
export type DecidedBy = "user" | "sender_rule";
export type ImportStatus = "queued" | "done" | "failed";
export type DecisionAction = "process" | "skip" | "unskip";
export type SenderRuleKind = "always_process" | "always_skip";

export type Email = {
  id: string;
  fromName: string | null;
  fromEmail: string | null;
  subject: string | null;
  sentAt: string | null;
  snippet: string | null;
  attachments: Attachment[];
  label: Label | null;
  ticked: boolean;
  decision: Decision | null;
  decidedBy: DecidedBy | null;
  groupLeadId: string | null;
  markers: Marker[];
  /** A processed email's import into documents, and why it failed. */
  importStatus: ImportStatus | null;
  importError: string | null;
};

export type Page = {
  session: Session;
  page: number;
  /** This page's own quick read. */
  labelStatus: LabelStatus;
  /** How many emails pages 1 to `page` hold. */
  reviewed: number;
  emails: Email[];
};

export type Body = {
  fromName: string | null;
  fromEmail: string | null;
  subject: string | null;
  sentAt: string | null;
  bodyText: string | null;
};

// --- parsing ---

type Raw = Record<string, unknown>;

function obj(value: unknown): Raw {
  return value !== null && typeof value === "object" ? (value as Raw) : {};
}

function str(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function strOrNull(value: unknown): string | null {
  return typeof value === "string" && value ? value : null;
}

function choices(value: unknown): Choice[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((c) => {
    const key = str(obj(c).key);
    const label = str(obj(c).label);
    const since = str(obj(c).since);
    if (!key || !label) return [];
    return [since ? { key, label, since } : { key, label }];
  });
}

export function parsePresets(raw: unknown): Presets {
  const r = obj(raw);
  return { presets: choices(r.presets), dateRanges: choices(r.date_ranges) };
}

export function parseSession(raw: unknown): Session {
  const r = obj(raw);
  const status = r.status === "ready" || r.status === "failed" ? r.status : "loading";
  const label = r.label_status;
  return {
    id: str(r.id),
    accountId: str(r.account_id),
    preset: str(r.preset),
    dateRange: str(r.date_range),
    status,
    pageNo: typeof r.page_no === "number" ? r.page_no : 0,
    currentPage: typeof r.current_page === "number" ? Math.max(1, r.current_page) : 1,
    estimate: typeof r.estimate === "number" ? r.estimate : null,
    hasMore: r.has_more === true,
    error: strOrNull(r.error),
    labelStatus: labelStatus(label),
  };
}

function labelStatus(value: unknown): LabelStatus {
  return value === "pending" || value === "done" || value === "failed" ? value : null;
}

function parseLabel(raw: unknown): Label | null {
  if (raw === null || typeof raw !== "object") return null;
  const r = obj(raw);
  const confidence = r.confidence === "high" || r.confidence === "medium" ? r.confidence : "low";
  return {
    kind: str(r.kind) || "other",
    merchant: strOrNull(r.merchant),
    amount: strOrNull(r.amount),
    currency: strOrNull(r.currency),
    keyDetail: strOrNull(r.key_detail),
    reason: str(r.reason),
    confidence,
  };
}

const MARKERS: readonly Marker[] = ["already_imported", "matches_invoice", "pays_invoice"];

export function parseEmail(raw: unknown): Email {
  const r = obj(raw);
  const attachments = Array.isArray(r.attachments) ? r.attachments : [];
  const markers = Array.isArray(r.markers) ? r.markers : [];
  return {
    id: str(r.id),
    fromName: strOrNull(r.from_name),
    fromEmail: strOrNull(r.from_email),
    subject: strOrNull(r.subject),
    sentAt: strOrNull(r.sent_at),
    snippet: strOrNull(r.snippet),
    attachments: attachments.map((a) => {
      const x = obj(a);
      return {
        filename: str(x.filename),
        mimeType: str(x.mime_type),
        size: typeof x.size === "number" ? x.size : 0,
        encrypted: typeof x.encrypted === "boolean" ? x.encrypted : null,
      };
    }),
    label: parseLabel(r.label),
    ticked: r.ticked === true,
    decision: r.decision === "processed" || r.decision === "skipped" ? r.decision : null,
    decidedBy: r.decided_by === "user" || r.decided_by === "sender_rule" ? r.decided_by : null,
    groupLeadId: strOrNull(r.group_lead_id),
    markers: markers.filter((m): m is Marker => MARKERS.includes(m as Marker)),
    importStatus:
      r.import_status === "queued" || r.import_status === "done" || r.import_status === "failed"
        ? r.import_status
        : null,
    importError: strOrNull(r.import_error),
  };
}

export function parsePage(raw: unknown): Page {
  const r = obj(raw);
  return {
    session: parseSession(r.session),
    page: typeof r.page === "number" ? r.page : 1,
    labelStatus: labelStatus(r.label_status),
    reviewed: typeof r.reviewed === "number" ? r.reviewed : 0,
    emails: Array.isArray(r.messages) ? r.messages.map(parseEmail) : [],
  };
}

export function parseBody(raw: unknown): Body {
  const r = obj(raw);
  return {
    fromName: strOrNull(r.from_name),
    fromEmail: strOrNull(r.from_email),
    subject: strOrNull(r.subject),
    sentAt: strOrNull(r.sent_at),
    bodyText: strOrNull(r.body_text),
  };
}

export function sessionPath(id: string): string {
  return `${SESSIONS_PATH}/${encodeURIComponent(id)}`;
}

export function pagePath(id: string, page: number): string {
  return `${sessionPath(id)}/pages/${page}`;
}

export function ticksPath(id: string): string {
  return `${sessionPath(id)}/ticks`;
}

export function bodyPath(emailId: string): string {
  return `/mail/messages/${encodeURIComponent(emailId)}/body`;
}

/** Where the preview reads attachment `index` from (through the /api pass-through). */
export function attachmentUrl(emailId: string, index: number): string {
  return `/api/mail/messages/${encodeURIComponent(emailId)}/attachments/${index}`;
}

export function decisionsPath(id: string): string {
  return `${sessionPath(id)}/decisions`;
}

export function advancePath(id: string): string {
  return `${sessionPath(id)}/advance`;
}

/** "Previous 50": the page before, already saved (S-34.15). */
export function backPath(id: string): string {
  return `${sessionPath(id)}/back`;
}

export function senderRulePath(ruleId: string): string {
  return `${SENDER_RULES_PATH}/${encodeURIComponent(ruleId)}`;
}

/**
 * True while the screen should check the search again: the first page is on its way, the page in
 * view is still being read, or the user asked for the next page and it isn't loaded yet.
 */
export function stillWorking(session: Session, pageLabel: LabelStatus, waiting: boolean): boolean {
  if (session.pageNo === 0) return session.status === "loading";
  if (waiting) return session.status !== "failed";
  return pageLabel === "pending";
}

/**
 * What "Next 50" does: show the page loaded ahead, wait for one on its way, ask for it (when
 * loading ahead failed or didn't happen), or nothing, as there are no more.
 */
export function nextStep(session: Session): "advance" | "wait" | "fetch" | "done" {
  if (session.pageNo > session.currentPage) return "advance";
  if (session.status === "loading") return "wait";
  if (!session.hasMore) return "done";
  if (session.status === "failed") return "fetch";
  return session.labelStatus === "pending" ? "wait" : "fetch";
}

// --- rows ---

/** One line of the list: an email, or a group's lead with the group's other emails. */
export type Row = { lead: Email; others: Email[] };

/** The page's rows, in Gmail's order of each group's first email. */
export function rowsOf(emails: readonly Email[]): Row[] {
  const byId = new Map(emails.map((e) => [e.id, e]));
  const rows: Row[] = [];
  const groups = new Map<string, Row>();
  const leadIds = new Set(emails.flatMap((e) => (e.groupLeadId ? [e.groupLeadId] : [])));
  for (const email of emails) {
    const leadId =
      email.groupLeadId && byId.has(email.groupLeadId)
        ? email.groupLeadId
        : leadIds.has(email.id)
          ? email.id
          : null;
    if (!leadId) {
      rows.push({ lead: email, others: [] });
      continue;
    }
    let row = groups.get(leadId);
    if (!row) {
      row = { lead: byId.get(leadId)!, others: [] };
      groups.set(leadId, row);
      rows.push(row);
    }
    if (email.id !== leadId) row.others.push(email);
  }
  return rows;
}

// --- filters ---

export type FilterKey =
  "all" | "bills" | "travel" | "payments" | "statements" | "orders" | "not_bills" | "new";

export const FILTERS: readonly { key: FilterKey; label: string }[] = [
  { key: "all", label: "All" },
  { key: "bills", label: "Invoices and receipts" },
  { key: "travel", label: "Travel" },
  { key: "payments", label: "Payments" },
  { key: "statements", label: "Statements" },
  { key: "orders", label: "Order updates" },
  { key: "not_bills", label: "Not bills" },
  { key: "new", label: "New" },
];

const KINDS: Record<Exclude<FilterKey, "all" | "new">, readonly string[]> = {
  bills: ["invoice", "receipt", "subscription_renewal", "refund"],
  travel: ["flight_booking", "hotel_booking", "car_booking", "boarding_pass"],
  payments: ["payment_confirmation", "wallet_topup"],
  statements: ["statement"],
  orders: ["shipping_update"],
  not_bills: ["otp", "promotion", "other"],
};

/** True when `row` is shown under `filter`. A row is the kind of its lead email. */
export function inFilter(row: Row, filter: FilterKey): boolean {
  if (filter === "all") return true;
  if (filter === "new") return row.lead.markers.length === 0 && row.lead.decision === null;
  const kind = row.lead.label?.kind;
  return kind !== undefined && KINDS[filter].includes(kind);
}

export function filterRows(rows: readonly Row[], filter: FilterKey): Row[] {
  return rows.filter((r) => inFilter(r, filter));
}

export function filterCounts(rows: readonly Row[]): Record<FilterKey, number> {
  const counts = Object.fromEntries(FILTERS.map((f) => [f.key, 0])) as Record<FilterKey, number>;
  for (const row of rows) for (const f of FILTERS) if (inFilter(row, f.key)) counts[f.key] += 1;
  return counts;
}

// --- selection ---

export function isSkipped(row: Row): boolean {
  return row.lead.decision === "skipped";
}

/** An undecided promotion (S-34.29). A ticked one isn't: it would be processed unseen. */
function isPromotion({ lead }: Row): boolean {
  return lead.label?.kind === "promotion" && lead.decision === null && !lead.ticked;
}

/** True when the row is hidden unless "Show hidden" is on: skipped, or a promotion. */
export function isHidden(row: Row): boolean {
  return isSkipped(row) || isPromotion(row);
}

/** The rows on screen: hidden ones only when `showHidden`. */
export function visibleRows(rows: readonly Row[], showHidden: boolean): Row[] {
  return showHidden ? [...rows] : rows.filter((r) => !isHidden(r));
}

/** The ticked rows not decided yet: what "Process selected" sends (each group's lead). */
export function toProcess(rows: readonly Row[]): string[] {
  return rows.filter((r) => canTick(r) && r.lead.ticked).map((r) => r.lead.id);
}

/** Every email of the page not ticked and not decided, group members too: "Skip the rest". */
export function toSkip(emails: readonly Email[]): string[] {
  return emails.filter((e) => e.decision === null && !e.ticked).map((e) => e.id);
}

/** `emails` as they are after `action` on `ids`. */
export function applyDecision(
  emails: readonly Email[],
  ids: readonly string[],
  action: DecisionAction,
  by: DecidedBy = "user",
): Email[] {
  const changed = new Set(ids);
  return emails.map((e) => {
    if (!changed.has(e.id)) return e;
    if (action === "unskip") return { ...e, decision: null, decidedBy: null };
    if (action === "process" && importFailed(e)) {
      return { ...e, importStatus: "queued", importError: null }; // tried again
    }
    return action === "process"
      ? { ...e, decision: "processed", decidedBy: by, ticked: true, importStatus: "queued" }
      : { ...e, decision: "skipped", decidedBy: by, ticked: false };
  });
}

/** A row's checkbox can change: its lead isn't decided yet. */
export function canTick(row: Row): boolean {
  return row.lead.decision === null;
}

export type TickChange = { ticked: string[]; unticked: string[] };

/**
 * The changes that make every changeable row of `rows` ticked (or, when all already are, unticked).
 * Only leads are changed: the API refuses a group's other emails.
 */
export function toggleAll(rows: readonly Row[]): TickChange {
  const open = rows.filter(canTick);
  const allTicked = open.length > 0 && open.every((r) => r.lead.ticked);
  const ids = open.filter((r) => r.lead.ticked === allTicked).map((r) => r.lead.id);
  return allTicked ? { ticked: [], unticked: ids } : { ticked: ids, unticked: [] };
}

/** True when every changeable row of `rows` is ticked (and there is one). */
export function allTicked(rows: readonly Row[]): boolean {
  const open = rows.filter(canTick);
  return open.length > 0 && open.every((r) => r.lead.ticked);
}

/** The sender a row is grouped by for "Select all from": the address, lower case. */
export function senderOf(email: Email): string {
  return (email.fromEmail ?? "").toLowerCase();
}

export function fromSender(rows: readonly Row[], sender: string): Row[] {
  return rows.filter((r) => senderOf(r.lead) === sender);
}

/** The changes that tick every changeable row from `sender`. */
export function selectAllFrom(rows: readonly Row[], sender: string): TickChange {
  const ids = fromSender(rows, sender)
    .filter((r) => canTick(r) && !r.lead.ticked)
    .map((r) => r.lead.id);
  return { ticked: ids, unticked: [] };
}

/** `emails` with `change` applied, as the screen shows it before the API answers. */
export function applyTicks(emails: readonly Email[], change: TickChange): Email[] {
  const on = new Set(change.ticked);
  const off = new Set(change.unticked);
  return emails.map((e) =>
    on.has(e.id) ? { ...e, ticked: true } : off.has(e.id) ? { ...e, ticked: false } : e,
  );
}

/** `change` split into calls the API accepts (at most `MAX_TICK_CHANGES` ids each). */
export function tickBatches(change: TickChange): TickChange[] {
  const all = [
    ...change.ticked.map((id) => ({ id, on: true })),
    ...change.unticked.map((id) => ({ id, on: false })),
  ];
  const batches: TickChange[] = [];
  for (let i = 0; i < all.length; i += MAX_TICK_CHANGES) {
    const chunk = all.slice(i, i + MAX_TICK_CHANGES);
    batches.push({
      ticked: chunk.filter((c) => c.on).map((c) => c.id),
      unticked: chunk.filter((c) => !c.on).map((c) => c.id),
    });
  }
  return batches;
}

// --- what a row shows ---

/** The sender's name, else their address. */
export function senderName(email: Email): string {
  return email.fromName ?? email.fromEmail ?? "Unknown sender";
}

/** Up to two letters for the sender's avatar: "Emirates Airline" → "EA", "noon" → "NO". */
export function initials(email: Email): string {
  const name = (email.fromName ?? email.fromEmail?.split("@")[0] ?? "").trim();
  const words = name.split(/[\s._-]+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
  if (words.length === 0) return "?";
  const letters =
    words.length === 1
      ? Array.from(words[0]).slice(0, 2).join("")
      : Array.from(words[0])[0] + Array.from(words[1])[0];
  return letters.toUpperCase();
}

const KIND_LABELS: Record<string, string> = {
  invoice: "Invoice",
  receipt: "Receipt",
  flight_booking: "Flight",
  hotel_booking: "Hotel",
  car_booking: "Car rental",
  subscription_renewal: "Subscription",
  refund: "Refund",
  payment_confirmation: "Payment",
  statement: "Statement",
  wallet_topup: "Wallet top-up",
  shipping_update: "Shipping",
  boarding_pass: "Boarding pass",
  otp: "OTP",
  promotion: "Promotion",
  other: "Other",
};

/** The kind chip's text; null before the quick read. */
export function kindLabel(email: Email): string | null {
  const kind = email.label?.kind;
  if (!kind) return null;
  return KIND_LABELS[kind] ?? "Other";
}

export const MARKER_LABELS: Record<Marker, string> = {
  already_imported: "Already imported",
  matches_invoice: "Matches an invoice",
  pays_invoice: "Pays an invoice",
};

/** The amount as the email states it ("AED 1,234.50"), or null when it has none. */
export function amountText(email: Email): string | null {
  const amount = email.label?.amount ?? null;
  if (amount === null) return null;
  return formatMoney(amount, email.label?.currency ?? null);
}

/** The second line: the quick read's key detail, else Gmail's preview text. */
export function detailText(email: Email): string {
  return email.label?.keyDetail ?? email.snippet ?? "";
}

/** The attachment the row shows: the first PDF, else the first one. */
export function mainAttachment(email: Email): { attachment: Attachment; index: number } | null {
  const pdf = email.attachments.findIndex((a) => a.mimeType === "application/pdf");
  const index = pdf >= 0 ? pdf : email.attachments.length > 0 ? 0 : -1;
  return index >= 0 ? { attachment: email.attachments[index], index } : null;
}

const PREVIEWABLE = /^(application\/pdf|image\/(png|jpeg|gif|webp))$/;

/** What the preview can do with an attachment: draw it, say it's locked, or not show it. */
export function previewKind(attachment: Attachment): "pdf" | "image" | "locked" | "none" {
  if (attachment.encrypted) return "locked";
  if (!PREVIEWABLE.test(attachment.mimeType)) return "none";
  if (attachment.size > 10 * 1024 * 1024) return "none";
  return attachment.mimeType === "application/pdf" ? "pdf" : "image";
}

/** "2 Nov 2026", or "" when there's no date. */
export function sentDate(iso: string | null): string {
  if (!iso) return "";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/** Emails on one page of a search, as Gmail is asked for them. */
export const PAGE_SIZE = 50;

/**
 * How many pages the search has, as a phrase after "Page 2": "of 3" when every page is loaded,
 * "of ~25" from Gmail's estimate, or "of at least 3" when the estimate is no help (S-34.15).
 */
export function pagesText(session: Session): string {
  if (!session.hasMore) return `of ${session.pageNo.toLocaleString("en-US")}`;
  const known = session.pageNo + 1;
  const estimated = session.estimate === null ? 0 : Math.ceil(session.estimate / PAGE_SIZE);
  return estimated > known
    ? `of ~${estimated.toLocaleString("en-US")}`
    : `of at least ${known.toLocaleString("en-US")}`;
}

/** The line above the list: "Page 3 of ~25 · 150 of ~1,240 reviewed". */
export function pageSummary(session: Session, page: number, reviewed: number): string {
  const of =
    session.estimate !== null && session.estimate > reviewed
      ? ` of ~${session.estimate.toLocaleString("en-US")}`
      : "";
  return `Page ${page} ${pagesText(session)} · ${reviewed.toLocaleString("en-US")}${of} reviewed`;
}

/** A processed email whose import failed: it can be tried again. */
export function importFailed(email: Email): boolean {
  return email.decision === "processed" && email.importStatus === "failed";
}

/** The chip a decided row shows; none for one already imported (its marker says so). */
export function decisionLabel(email: Email): string | null {
  if (email.decision === "skipped") {
    return email.decidedBy === "sender_rule" ? "Skipped by sender rule" : "Skipped";
  }
  if (importFailed(email)) return "Import failed";
  if (email.decision === "processed" && !email.markers.includes("already_imported")) {
    return email.decidedBy === "sender_rule" ? "Queued by sender rule" : "Queued";
  }
  return null;
}

/** Ids in batches the API accepts (at most `MAX_TICK_CHANGES` each). */
export function batches(ids: readonly string[]): string[][] {
  const out: string[][] = [];
  for (let i = 0; i < ids.length; i += MAX_TICK_CHANGES)
    out.push(ids.slice(i, i + MAX_TICK_CHANGES));
  return out;
}

export type SenderRule = { id: string; sender: string; rule: SenderRuleKind };

export function parseSenderRuleSet(raw: unknown): { rule: SenderRule; changed: string[] } {
  const r = obj(raw);
  const rule = obj(r.rule);
  return {
    rule: {
      id: str(rule.id),
      sender: str(rule.sender),
      rule: rule.rule === "always_process" ? "always_process" : "always_skip",
    },
    changed: Array.isArray(r.changed) ? r.changed.filter((x) => typeof x === "string") : [],
  };
}

export function parseBroughtBack(raw: unknown): string[] {
  const r = obj(raw);
  return Array.isArray(r.brought_back) ? r.brought_back.filter((x) => typeof x === "string") : [];
}

/** "41 emails" / "1 email". */
export function emailCount(n: number): string {
  return `${n.toLocaleString("en-US")} ${n === 1 ? "email" : "emails"}`;
}

// --- the "New from Gmail" view (S-32.3) ---

export type EmailView = "search" | "new";

/** The view in the address: `?view=new` (the notification's link), else the search. */
export function viewFromParams(params: URLSearchParams): EmailView {
  return params.get("view") === "new" ? "new" : "search";
}

export type NewList = { emails: Email[]; labelPending: boolean };

export function parseNew(raw: unknown): NewList {
  const r = obj(raw);
  return {
    emails: Array.isArray(r.messages) ? r.messages.map(parseEmail) : [],
    labelPending: r.label_pending === true,
  };
}

/** The rows still waiting for a decision, promotions aside: the count on "New from Gmail". */
export function waitingCount(rows: readonly Row[]): number {
  return rows.filter((r) => r.lead.decision === null && !isPromotion(r)).length;
}

/** The filter chips of the New view: every one but "New", which the whole view already is. */
export const NEW_FILTERS = FILTERS.filter((f) => f.key !== "new");
