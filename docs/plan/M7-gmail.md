# M7 — Gmail

**Goal:** each user connects their Gmail, reviews bill emails 50 at a time with AI labels, processes
the ones they pick, and new bills keep arriving automatically.

**Demo at the end:**
- Connect Gmail and search the last 12 months.
- Filter page 1 to Travel, tick 7 emails and process them, then go to the next 50.
- The flight, hotel and taxi appear together under Trips.
- A newly arrived invoice email shows under "New" within about 10 minutes.

---

## E30 — Google connection

### S-30.1 Google Cloud project setup guide
**Depends on:** S-16.1 · **Size:** S · **Refs:** §8.1

**Story:** As the admin, I want step-by-step instructions to set up the Google side once.

**Tasks**
- [x] `docs/setup/google.md` covering:
  1. Create a project and enable the Gmail API.
  2. OAuth consent screen: External, Testing. Add the ~10 users as test users.
  3. Create a Web OAuth client. One redirect address on the tunnel hostname:
     `https://<hostname>/api/oauth/google/callback` (no localhost; decided 2026-12-23).
  4. The only scope is `gmail.readonly`.
  5. Copy the client ID and secret into `.env`.
  6. Later: switch to In production without verification (personal use, a few known users).
     Users will click past the "unverified app" warning. Never share the app publicly, because the
     100-user limit counts every account over the project's lifetime.
- [x] `.env.example` gets the Google variables.

**Acceptance criteria:** the user follows the guide and ends with a working client ID and secret.
This is a documentation story.

### S-30.2 Connect Google
**Depends on:** S-30.1, S-1.3 · **Size:** M · **Refs:** §8.2

**Story:** As a user, I want to connect my Gmail in a couple of clicks.

**Tasks**
- [x] `connected_accounts` table, with row-level security.
- [x] OAuth web flow with `state` + PKCE and offline access.
- [x] The callback stores the refresh token encrypted, plus the account email.
- [x] More than one Gmail account per user.
- [x] Settings → Connected accounts: Connect Google, account list with status and last sync.
- [x] The connect screen says: "Your admin can see invoices imported from your Gmail, but not your
  emails."

**Acceptance criteria:** connecting on the tunnel hostname works from the laptop and from the
phone (no localhost redirect, see S-30.1). The token is encrypted in the database.

**Automated tests:** state/PKCE validation; token encrypted at rest; isolation.

**Test it:** follow `docs/setup/google.md`, click Connect Google, approve, and see "Connected as
you@gmail.com".

### S-30.3 Token health, reconnect and disconnect
**Depends on:** S-30.2 · **Size:** S · **Refs:** §8.2

**Story:** As a user, I want to know when Gmail needs reconnecting, and to disconnect cleanly.

**Tasks**
- [x] On `invalid_grant` (e.g. the 7-day expiry in Testing mode): status `needs_reconnect`, a
  banner, and one notification. Reconnecting continues from the saved sync position.
- [x] Disconnect:
  - revoke the token at Google and delete it
  - the user chooses to keep or delete imported documents

**Acceptance criteria:** a forced `invalid_grant` shows the banner; disconnect revokes and removes
the token.

---

## E31 — Gmail review screen

### S-31.1 Search and pages of 50
**Depends on:** S-30.2 · **Size:** L · **Refs:** §8.3

**Story:** As a user, I want to search my mailbox for bills and go through the results 50 at a time.

**Tasks**
- [x] Presets (all bills, travel, shopping, payments, statements, custom) built from
  `category:purchases`, keyword and attachment searches (invoice, receipt, tax invoice, فاتورة) and
  known sender domains. Date range: last 12 months, 3 years, or all.
- [x] `mail_review_sessions` and `mail_messages` tables, with row-level security.
- [x] `messages.list` with 50 results per page; save the page token and Gmail's result estimate.
- [x] Fetch the 50 messages: headers, preview text, attachment names and sizes, and whether each
  PDF is encrypted. Bodies are cached only until a decision is made.
- [x] Respect Gmail's per-user quota; back off on `userRateLimitExceeded`.

**Acceptance criteria:** searching "All bills, last 12 months" stores page 1 with 50 messages and an
estimate; page 2 continues where page 1 ended.

**Automated tests:** mocked Gmail API paging; quota backoff.

### S-31.2 AI quick-read labels and default ticks
**Depends on:** S-31.1, S-4.3 · **Size:** M · **Refs:** §8.3

**Story:** As a user, I want each email summarised, so I can tell at a glance whether it's a bill.

**Tasks**
- [x] `schemas/email/label/v1/` prompt and schema (the prompt-set layout).
- [x] One `email_label` call per page with compact records (sender, subject, preview text,
  attachment names, first ~1,000 characters of body text). Returns for each email:
  - kind and merchant
  - amount and currency
  - one key detail
  - a short reason and a confidence
- [x] Default ticks follow the table in §8.3. Statements from registered accounts are ticked.

**Acceptance criteria:** on a recorded page, airline tickets, invoices and shipping updates are
labelled correctly, and the default ticks follow the table.

### S-31.3 Grouping and "already known" markers
**Depends on:** S-31.2 · **Size:** M · **Refs:** §8.3

**Story:** As a user, I want related emails grouped and things I already have marked.

**Tasks**
- [x] Group by order number or PNR (`group_key`) into one row, with the best email ticked (the
  invoice over the confirmation over the shipping update). (The quick read moved to
  `email/label/v2`, which adds `reference`.)
- [x] Markers:
  - "Already imported" (same `gmail_message_id`)
  - "Matches an invoice you have" (merchant + amount + date); such an email is unticked too
  - "Payment for an imported bill"

**Acceptance criteria:** three emails for one Amazon order show as one row with the invoice ticked.

### S-31.4 Review screen
**Depends on:** S-31.3 · **Size:** L · **Refs:** §8.3

**Story:** As a user, I want a fast, clear screen to pick which emails to process.

**Tasks**
- [x] Add an "Email" tab to the app shell for the review screen. It's hidden in admin view-as.
- [x] Rows: sender initials, sender + subject, key detail, attachment (with a lock icon when
  encrypted), kind chip, amount, checkbox.
- [x] Filter chips with counts (All, Invoices and receipts, Travel, Payments, Statements, Order
  updates, Not bills, New).
- [x] Select all in a filter; select all from a sender.
- [x] Preview side panel: email body (sanitised) and the first page of the attachment, fetched
  only when opened.
- [x] Works on phone width.

**Acceptance criteria:** filtering, selecting and previewing all work on a page of 50.

**Automated tests:** Playwright with a mocked Gmail backend.

### S-31.5 Decisions, sender rules and next page
**Depends on:** S-31.4 · **Size:** M · **Refs:** §8.3

**Story:** As a user, I want my choices remembered, so each page is quicker than the last.

**Tasks**
- [x] Actions: Process selected, Skip the rest, Always skip sender, Always process sender (saved in
  `sender_rules`, with row-level security).
- [x] Skipped emails are hidden, with a "Show skipped" toggle and undo.
- [x] "Next 50", with the next page loaded in the background.
- [x] Progress: "Page 3 · 150 of ~1,240 reviewed".

**Acceptance criteria:** skipped emails don't come back; an "Always skip" sender is unticked and
hidden on later pages; the next page appears instantly.

---

## E32 — Gmail processing and sync

### S-32.1 Processing selected emails
**Depends on:** S-31.5, S-5.1 · **Size:** L · **Refs:** §8.4

**Story:** As a user, I want the emails I ticked turned into invoices like any other upload.

**Tasks**
- [x] For each selected message:
  - each PDF or image attachment → a document with `source_channel = gmail`, linked to
    `mail_messages`, and with `connected_account_id` set (disconnect deletes or keeps these, S-30.3)
  - no attachment → render the HTML with headless Chromium (JavaScript off, remote content
    blocked) to an image plus text → a document (printed to a PDF, which holds both)
- [x] One batch per review page.
- [x] `gmail_message_id` is unique, so a message is processed once.
- [x] The invoice detail shows its source email (sender, subject, date).

**Acceptance criteria:** processing 7 selected emails creates the right documents, and processing
again does nothing.

**Automated tests:** idempotency; HTML render with remote content blocked.

### S-32.2 Statements and protected PDFs from Gmail
**Depends on:** S-32.1, S-24.3, S-25.1 · **Size:** S · **Refs:** §8.4, §9.2

**Story:** As a user, I want monthly e-statements from Gmail unlocked and imported automatically.

**Tasks**
- [x] Statement emails go to the statement pipeline.
- [x] Encrypted PDFs try the saved passwords for the sender's bank first, then fall back to
  `password_needed`.
- [x] An "Always process" bank sender imports each new statement without review.

**Acceptance criteria:** with the password saved and the sender on Always process, next month's
statement imports with no action from you.

### S-32.3 Ongoing sync
**Depends on:** S-32.1 · **Size:** M · **Refs:** §8.4

**Story:** As a user, I want new bill emails to show up without searching again.

**Tasks**
- [x] Every 5 minutes, for each connected account: `history.list` from the saved `history_id`.
  If that position has expired, fall back to a date search from the last sync.
- [x] New bill-like emails are labelled and shown under the "New" filter, with a notification.
- [x] Senders on Always process go straight to the pipeline.
- [x] Sync status and last sync time show in Settings.

**Acceptance criteria:** a new invoice email appears under "New" within about 10 minutes, and an
Always-process sender's email is processed automatically.

**Automated tests:** history paging; expired-position fallback.
