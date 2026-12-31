# Invoice 360 — build plan

This folder is the work plan for Claude Code. The plan has 10 milestones (M0–M9), made of 36 epics
(E1–E36), made of 171 stories (S-1.1 … S-36.12). Each story is small enough to build, test and push
on its own.

- Design and decisions: [`../architecture.md`](../architecture.md)
- Rules for Claude Code: [`../../CLAUDE.md`](../../CLAUDE.md)

## How to run it, one story at a time

1. **Set up.** Put `CLAUDE.md` in the repository root and `docs/` next to it. Commit to `main`.
2. **Start a story.** Open Claude Code in the repository and type: **`Do S-1.1`**
   - Claude Code reads `CLAUDE.md` automatically and finds the story here.
   - It first replies with a short plan and any questions. Answer them, or say "go".
   - It builds on a branch `story/S-1.1-…`, runs the tests, commits, and reports how to test.
3. **Test it** using the story's "Test it" steps and the report.
   - Problem? Type **`S-1.1 bug: <what happened>`**. Claude Code fixes it on the same branch.
4. **Push and merge** the branch yourself, then type **`S-1.1 merged`** so Claude Code marks it
   `Done`.
5. **Clear the context.** Type `/clear` and go on to the next story.

**Tips**
- Stories marked **L** are bigger. Ask Claude Code to use plan mode for them.
- Follow the index order. Stories whose dependencies are all `Done` can also be taken out of order
  (e.g., S-4.1 can run alongside E2–E3).
- Tag the end of each milestone (`git tag m0-done`) and run its demo before moving on.
- Some stories include a **user task** (collecting samples, checking labels, Google setup). Those
  are yours to do.

## Story format

Each story in a milestone file has:

- **Depends on:** stories that must be `Done` first
- **Size:** S (small), M (about a day of agent work), L (larger; use plan mode)
- **Refs:** sections of `architecture.md` to read
- **Story:** who wants what, and why
- **Tasks:** a checklist Claude Code ticks off
- **Acceptance criteria:** what must be true when it's finished
- **Automated tests:** tests that must be written
- **Test it:** steps for you to check it by hand

**Status values** (kept in the index below): `To do` → `In progress` → `Ready for test` → `Done`.

## Milestones

| Milestone | Epics | What you can do at the end |
|---|---|---|
| [M0 Foundation](M0-foundation.md) | E1 Repo and environment · E2 Users, sign-in, isolation · E3 Uploads and storage · E4 AI provider layer | Sign in, manage users, upload files; both Foundry models answer |
| [M1 Core pipeline](M1-core-pipeline.md) | E5 Worker and preprocessing · E6 Quality gate and triage · E7 Extraction and validation · E8 Review and invoice list · E9 Evaluation | Uploads are checked, classified, extracted, validated and reviewable; accuracy is measured |
| [M2 Invoice types](M2-type-registry.md) | E10 Type registry · E11 Types that switch on automatically | Each merchant has its own extractor; new ones switch on by themselves |
| [M3 Dashboard v1](M3-dashboard.md) | E12 Currency · E13 Categories · E14 Overview and queue · E15 Admin console | AED totals, categories, Overview, admin view-as |
| [M4 Phone and bulk](M4-mobile-bulk.md) | E16 Phone app · E17 Bulk and duplicates · E18 Screenshots and payment proofs | Phone scanning with multiple pages, ZIP uploads, screenshots |
| [M5 Analysis](M5-analysis.md) | E19 Products · E20 Warranties · E21 Recurring spend · E22 Travel and trips · E23 Insights | Assets and warranties, price trends, subscriptions, trips, tax paid |
| [M6 Statements](M6-statements.md) | E24 Accounts and passwords · E25 Reading statements · E26 Enrichment · E27 Own transfers and cash · E28 Matching · E29 Spend ledger and dashboards | Full spending picture, "paid with" for each product, every dirham counted once |
| [M7 Gmail](M7-gmail.md) | E30 Google connection · E31 Review screen · E32 Processing and sync | Connect Gmail, pick bills 50 at a time, ongoing sync |
| [M8 Hardening](M8-hardening.md) | E33 Quality and operations | Regression gate, cost view, backups, export, security pass |
| [M9 Feedback from live use](M9-live-feedback.md) | E34 Feedback from live use · E35 A clearer, better-looking app · E36 Fixes from the code review | Delete from the review queue, locked PDFs name their email, prices on Indian assets, Overview filters |

Ideas outside the plan go in [backlog.md](backlog.md).

## Story index

### M0

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-1.1 | [Monorepo skeleton and Docker Compose](M0-foundation.md) | E1 | — | M | Done |
| S-1.2 | [Lint, format, tests and migrations](M0-foundation.md) | E1 | S-1.1 | M | Done |
| S-1.3 | [Configuration, secrets and encryption helper](M0-foundation.md) | E1 | S-1.2 | S | Done |
| S-1.4 | [Evaluation folder and sample collection guide](M0-foundation.md) | E1 | S-1.1 | S | Done |
| S-2.1 | [User model and sign-in API](M0-foundation.md) | E2 | S-1.3 | M | Done |
| S-2.2 | [Sign-in page and app shell](M0-foundation.md) | E2 | S-2.1 | M | Done |
| S-2.3 | [Admin user management and audit log](M0-foundation.md) | E2 | S-2.2 | M | Done |
| S-2.4 | [Data isolation framework and notifications](M0-foundation.md) | E2 | S-2.3 | L | Done |
| S-3.1 | [Storage and documents API](M0-foundation.md) | E3 | S-2.4 | M | Done |
| S-3.2 | [Upload screen (laptop)](M0-foundation.md) | E3 | S-3.1 | M | Done |
| S-3.3 | [Document viewer](M0-foundation.md) | E3 | S-3.2 | S | Done |
| S-4.1 | [Provider interface and Claude on Foundry](M0-foundation.md) | E4 | S-1.3 | M | Done |
| S-4.2 | [GPT on Foundry](M0-foundation.md) | E4 | S-4.1 | M | Done |
| S-4.3 | [Model routing, call log and cost](M0-foundation.md) | E4 | S-4.2, S-2.4 | M | Done |
| S-4.4 | [Smoke test command](M0-foundation.md) | E4 | S-4.3 | S | Done |

### M1

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-5.1 | [Worker, document states and live progress](M1-core-pipeline.md) | E5 | S-3.1 | L | Done |
| S-5.2 | [Image preprocessing](M1-core-pipeline.md) | E5 | S-5.1 | M | Done |
| S-5.3 | [PDF preprocessing](M1-core-pipeline.md) | E5 | S-5.1 | M | Done |
| S-5.4 | [Tall screenshot tiling](M1-core-pipeline.md) | E5 | S-5.2 | S | Done |
| S-6.1 | [Local quality checks](M1-core-pipeline.md) | E6 | S-5.2 | M | Done |
| S-6.2 | [Triage call](M1-core-pipeline.md) | E6 | S-6.1, S-4.3 | M | Done |
| S-6.3 | [Rejection and retake experience](M1-core-pipeline.md) | E6 | S-6.2 | S | Done |
| S-7.1 | [Base, category and region schemas](M1-core-pipeline.md) | E7 | S-4.2 | M | Done |
| S-7.2 | [Generic extraction](M1-core-pipeline.md) | E7 | S-7.1, S-6.2 | L | Done |
| S-7.3 | [Save invoices and line items](M1-core-pipeline.md) | E7 | S-7.2 | M | Done |
| S-7.4 | [Validators](M1-core-pipeline.md) | E7 | S-7.3 | M | Done |
| S-7.5 | [Multi-page and multi-image invoices](M1-core-pipeline.md) | E7 | S-7.2 | S | Done |
| S-8.1 | [Invoices tab: list and filters](M1-core-pipeline.md) | E8 | S-7.3 | M | Done |
| S-8.2 | [Invoice detail and editing](M1-core-pipeline.md) | E8 | S-8.1, S-3.3 | L | Done |
| S-8.3 | [Review queue](M1-core-pipeline.md) | E8 | S-8.2 | S | Done |
| S-9.1 | [Evaluation runner and metrics](M1-core-pipeline.md) | E9 | S-7.4, S-1.4 | L | Done |
| S-9.2 | [Provider comparison](M1-core-pipeline.md) | E9 | S-9.1 | S | Done |

### M2

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-10.1 | [Registry tables and seeding from files](M2-type-registry.md) | E10 | S-7.4 | M | Done |
| S-10.2 | [Type resolution](M2-type-registry.md) | E10 | S-10.1 | M | Done |
| S-10.3 | [Invoice types tab (admin)](M2-type-registry.md) | E10 | S-10.2 | L | Done |
| S-10.4 | [Tune the seeded types with evaluation](M2-type-registry.md) | E10 | S-10.2, S-9.1 | M | To do |
| S-11.1 | [Proposals for unknown types](M2-type-registry.md) | E11 | S-10.2 | S | Done |
| S-11.2 | [Type generator](M2-type-registry.md) | E11 | S-11.1 | L | Done |
| S-11.3 | [Background test and automatic switch-on](M2-type-registry.md) | E11 | S-11.2 | M | Done |
| S-11.4 | [Notifications and automatic rollback](M2-type-registry.md) | E11 | S-11.3, S-2.4 | M | Done |
| S-11.5 | [Improvements from corrections](M2-type-registry.md) | E11 | S-11.4, S-8.2 | M | Done |

### M3

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-12.1 | [Exchange-rate store](M3-dashboard.md) | E12 | S-5.1 | M | Done |
| S-12.2 | [AED conversion on invoices](M3-dashboard.md) | E12 | S-12.1, S-7.3 | S | Done |
| S-12.3 | [Display currency](M3-dashboard.md) | E12 | S-12.2 | S | Done |
| S-13.1 | [Category tree](M3-dashboard.md) | E13 | S-7.3 | S | Done |
| S-13.2 | [Line-item categorisation with a cache](M3-dashboard.md) | E13 | S-13.1, S-4.3 | M | Done |
| S-13.3 | [Purchase type (first pass)](M3-dashboard.md) | E13 | S-13.2 | S | Done |
| S-14.1 | [Demo data generator](M3-dashboard.md) | E14 | S-13.3, S-12.2 | M | Done |
| S-14.2 | [Overview tab](M3-dashboard.md) | E14 | S-14.1 | L | Done |
| S-14.3 | [Upload and queue view](M3-dashboard.md) | E14 | S-5.1 | M | Done |
| S-15.1 | [Users overview](M3-dashboard.md) | E15 | S-14.2, S-2.3 | M | Done |
| S-15.2 | [View as user (read-only)](M3-dashboard.md) | E15 | S-15.1 | L | Done |

### M4

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-16.1 | [HTTPS hostname for phone access](M4-mobile-bulk.md) | E16 | S-2.2 | M | Done |
| S-16.2 | [Installable app and Scan screen](M4-mobile-bulk.md) | E16 | S-16.1, S-3.2 | L | Done |
| S-16.3 | [Several pages per invoice from the camera](M4-mobile-bulk.md) | E16 | S-16.2, S-7.5 | M | Done |
| S-16.4 | [Sharing into the app](M4-mobile-bulk.md) | E16 | S-16.2 | M | Done |
| S-17.1 | [Folder and ZIP upload](M4-mobile-bulk.md) | E17 | S-3.2 | M | Done |
| S-17.2 | [Throughput controls](M4-mobile-bulk.md) | E17 | S-17.1, S-4.3 | M | Done |
| S-17.3 | [Combining and merging pages](M4-mobile-bulk.md) | E17 | S-17.1, S-6.2 | M | Done |
| S-17.4 | [Near-duplicate detection](M4-mobile-bulk.md) | E17 | S-7.3 | S | Done |
| S-18.1 | [Screenshot handling](M4-mobile-bulk.md) | E18 | S-5.4, S-6.2 | M | Done |
| S-18.2 | [Payment confirmations](M4-mobile-bulk.md) | E18 | S-18.1 | M | Done |

### M5

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-19.1 | [Product names](M5-analysis.md) | E19 | S-13.2 | M | Done |
| S-19.2 | [Recurring purchase detection](M5-analysis.md) | E19 | S-19.1 | M | Done |
| S-20.1 | [Warranty data](M5-analysis.md) | E20 | S-13.3, S-10.2 | M | Done |
| S-20.2 | [Assets and warranties tab](M5-analysis.md) | E20 | S-20.1 | M | Done |
| S-20.3 | [Warranty and return reminders](M5-analysis.md) | E20 | S-20.2, S-2.4 | S | Done |
| S-21.1 | [Recurring spend tab](M5-analysis.md) | E21 | S-19.2 | M | Done |
| S-21.2 | [Price trends and store comparison](M5-analysis.md) | E21 | S-21.1 | M | Done |
| S-21.3 | [Subscriptions](M5-analysis.md) | E21 | S-21.1, S-13.1 | M | Done |
| S-21.4 | [Contracts and commitment periods](M5-analysis.md) | E21 | S-21.3, S-20.3, S-6.2 | L | Done |
| S-22.1 | [Travel category schema](M5-analysis.md) | E22 | S-10.2 | M | Done |
| S-22.2 | [One booking, several documents, and refunds](M5-analysis.md) | E22 | S-22.1 | M | Done |
| S-22.3 | [Trips](M5-analysis.md) | E22 | S-22.2 | L | Done |
| S-23.1 | [Dining and merchants](M5-analysis.md) | E23 | S-14.2 | M | Done |
| S-23.2 | [Tax paid](M5-analysis.md) | E23 | S-14.2 | S | Done |

### M6

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-24.1 | [Accounts and cards](M6-statements.md) | E24 | S-2.4 | M | Done |
| S-24.2 | [Password store](M6-statements.md) | E24 | S-24.1, S-1.3 | M | Done |
| S-24.3 | ["Password needed" flow](M6-statements.md) | E24 | S-24.2, S-5.3 | S | Done |
| S-25.1 | [Statement schemas and routing](M6-statements.md) | E25 | S-24.1, S-10.2, S-6.2 | L | Done |
| S-25.2 | [Page-by-page extraction](M6-statements.md) | E25 | S-25.1 | L | Done |
| S-25.3 | [Balance checks and statement review](M6-statements.md) | E25 | S-25.2 | M | Done |
| S-25.4 | [CSV and Excel statements](M6-statements.md) | E25 | S-25.2 | M | Done |
| S-25.5 | [Overlaps and coverage](M6-statements.md) | E25 | S-25.2 | M | Done |
| S-25.6 | [Instalments, reversals and foreign currency](M6-statements.md) | E25 | S-25.2 | M | Done |
| S-26.1 | [Merchant names from bank descriptions](M6-statements.md) | E26 | S-25.2 | M | Done |
| S-26.2 | [Transaction types, categories and spend status](M6-statements.md) | E26 | S-26.1, S-13.1 | M | Done |
| S-27.1 | [Own transfers and card bill payments (same currency)](M6-statements.md) | E27 | S-26.2 | M | Done |
| S-27.2 | [Cross-currency transfers and exchange houses](M6-statements.md) | E27 | S-27.1, S-12.1 | L | Done |
| S-27.3 | [Probable own transfers, the add-account prompt and payees](M6-statements.md) | E27 | S-27.1 | M | Done |
| S-27.4 | [Cash pool and wallet top-ups](M6-statements.md) | E27 | S-26.2, S-7.3 | M | Done |
| S-28.1 | [Matching engine](M6-statements.md) | E28 | S-26.2, S-12.2 | L | Done |
| S-28.2 | [Split payments and manual linking](M6-statements.md) | E28 | S-28.1 | M | Done |
| S-28.3 | ["Paid with" and the missing-invoice nudge](M6-statements.md) | E28 | S-28.2, S-20.2 | S | Done |
| S-29.1 | [Spend ledger](M6-statements.md) | E29 | S-27.4, S-28.1, S-25.6 | L | Done |
| S-29.2 | [Accounts and statements tab](M6-statements.md) | E29 | S-29.1, S-25.5 | L | Done |
| S-29.3 | [Transactions list](M6-statements.md) | E29 | S-29.1 | M | Done |
| S-29.4 | [Admin spending view: statement spend included, everything else blocked](M6-statements.md) | E29 | S-29.1, S-15.2 | M | Done |

### M7

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-30.1 | [Google Cloud project setup guide](M7-gmail.md) | E30 | S-16.1 | S | Done |
| S-30.2 | [Connect Google](M7-gmail.md) | E30 | S-30.1, S-1.3 | M | Done |
| S-30.3 | [Token health, reconnect and disconnect](M7-gmail.md) | E30 | S-30.2 | S | Done |
| S-31.1 | [Search and pages of 50](M7-gmail.md) | E31 | S-30.2 | L | Done |
| S-31.2 | [AI quick-read labels and default ticks](M7-gmail.md) | E31 | S-31.1, S-4.3 | M | Done |
| S-31.3 | [Grouping and "already known" markers](M7-gmail.md) | E31 | S-31.2 | M | Done |
| S-31.4 | [Review screen](M7-gmail.md) | E31 | S-31.3 | L | Done |
| S-31.5 | [Decisions, sender rules and next page](M7-gmail.md) | E31 | S-31.4 | M | Done |
| S-32.1 | [Processing selected emails](M7-gmail.md) | E32 | S-31.5, S-5.1 | L | Done |
| S-32.2 | [Statements and protected PDFs from Gmail](M7-gmail.md) | E32 | S-32.1, S-24.3, S-25.1 | S | Done |
| S-32.3 | [Ongoing sync](M7-gmail.md) | E32 | S-32.1 | M | Done |

### M8

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-33.1 | [Evaluation regression gate](M8-hardening.md) | E33 | S-9.2, S-10.3 | M | Done |
| S-33.2 | [AI cost view and per-user budget](M8-hardening.md) | E33 | S-4.3, S-15.1 | M | Done |
| S-33.3 | [Backups and restore](M8-hardening.md) | E33 | S-1.3 | M | Done |
| S-33.4 | [Export](M8-hardening.md) | E33 | S-29.1 | S | Done |
| S-33.5 | [Security pass](M8-hardening.md) | E33 | S-29.4, S-32.3 | M | Done |

### M9

| Story | Title | Epic | Depends on | Size | Status |
|---|---|---|---|---|---|
| S-34.1 | [Delete an invoice from the review queue](M9-live-feedback.md) | E34 | none | S | Done |
| S-34.2 | [Show where a "password needed" document came from](M9-live-feedback.md) | E34 | none | S | Done |
| S-34.3 | [Prices for assets bought in India](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.4 | [Overview filters: leave out transfers, accounts, categories and merchants](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.5 | [Open "password needed" documents with a saved password](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.6 | [Invoices: stopped documents, more status filters, select and act on many](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.7 | [Long statements: up to 200 pages, split by period](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.8 | [Transfers to check: pick the account it went to](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.9 | [Overview: every row opens the invoices behind it](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.10 | [Back takes you where you came from](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.11 | [One upload, several invoices on separate pages: split by page](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.12 | [Several receipts in one photo or page: crop each one](M9-live-feedback.md) | E34 | S-34.11 | L | Done |
| S-34.13 | [Assets filters, and click a column to sort any table](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.14 | [Emails saved as PDF stopped as "unclear image"](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.15 | [Email review: previous 50](M9-live-feedback.md) | E34 | none | S | Done |
| S-34.16 | [Recurring: what I buy often, consumption by category](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.17 | [Insights: a visual report that doesn't repeat the Overview](M9-live-feedback.md) | E34 | S-34.16 | L | Done |
| S-34.18 | [Merge two accounts into one](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.19 | [Loans from bank statements](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.20 | [Travel: every flight I've taken](M9-live-feedback.md) | E34 | none | L | Done |
| S-34.21 | [Upload: say what the file is](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.22 | [Investments: stocks and funds from Groww and the UAE broker](M9-live-feedback.md) | E34 | S-34.21 | L | To do |
| S-34.23 | [Yearly statement fails with "HTTP 400": survive one page's refusal](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.24 | [Read digital statements from their text, image only as backup](M9-live-feedback.md) | E34 | S-34.23 | L | Done |
| S-34.25 | [Count every payment once](M9-live-feedback.md) | E34 | none | M | Done |
| S-34.26 | [Correct the remaining money totals](M9-live-feedback.md) | E34 | S-34.25 | M | Done |
| S-34.27 | [Close the privacy and sign-in gaps](M9-live-feedback.md) | E34 | S-34.26 | M | Done |
| S-34.28 | [One row per flight and per traveller, and quick bulk deletes](M9-live-feedback.md) | E34 | S-34.27 | M | Done |
| S-34.29 | [No promotions in the email list](M9-live-feedback.md) | E34 | S-34.28 | S | Done |
| S-34.30 | [Search email between two dates](M9-live-feedback.md) | E34 | S-34.29 | S | Done |
| S-34.31 | [One failed page doesn't fail the statement](M9-live-feedback.md) | E34 | S-34.23 | M | Done |
| S-34.32 | [Text files as documents](M9-live-feedback.md) | E34 | S-34.31 | M | Done |
| S-34.33 | [Fees that are also shipping count once](M9-live-feedback.md) | E34 | S-34.32 | S | Done |
| S-34.34 | [Credit note signs and links](M9-live-feedback.md) | E34 | S-34.33 | S | Done |
| S-34.35 | [Travel: trains, buses and cabs](M9-live-feedback.md) | E34 | S-34.28 | L | Done |
| S-34.36 | [Travel: spend, and each traveller's share](M9-live-feedback.md) | E34 | S-34.35 | M | Done |
| S-34.37 | [Travel: map view](M9-live-feedback.md) | E34 | S-34.36 | L | Done |
| S-35.1 | [Visual hierarchy](M9-live-feedback.md) | E35 | none | M | Done |
| S-35.2 | [Eight-point grid](M9-live-feedback.md) | E35 | S-35.1 | L | Done |
| S-35.3 | [Four-size type scale](M9-live-feedback.md) | E35 | S-35.2 | M | Done |
| S-35.4 | [Layered glass](M9-live-feedback.md) | E35 | S-35.3 | L | Done |
| S-35.5 | [Ambient light](M9-live-feedback.md) | E35 | S-35.4 | M | Done |
| S-35.6 | [No lost edits, no misleading figures](M9-live-feedback.md) | E35 | S-35.5 | M | To do |
| S-35.7 | [Invoice page to read first, and invoice cards on phones](M9-live-feedback.md) | E35 | S-35.6 | L | To do |
| S-35.8 | [Plain words, shorter pages and one accent colour](M9-live-feedback.md) | E35 | S-35.7 | L | To do |
| S-36.1 | [Split parts keep their files](M9-live-feedback.md) | E36 | none | M | Ready for test |
| S-36.2 | [Safe sign-in redirect, and Gmail sync that can't get stuck](M9-live-feedback.md) | E36 | none | S | To do |
| S-36.3 | [Salary, loans and the right transaction types](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.4 | [Duplicates and repeats that don't remove real spending](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.5 | [Transfers, instalments and refunds counted once](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.6 | [Corrections that stay](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.7 | [Trusted senders, private data and sign-in limits](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.8 | [Production containers without root or spare secrets](M9-live-feedback.md) | E36 | none | L | To do |
| S-36.9 | [Restore that can't lose the database](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.10 | [A web app that recovers from interruptions](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.11 | [Checks before every merge](M9-live-feedback.md) | E36 | none | M | To do |
| S-36.12 | [Text-first statements read every row](M9-live-feedback.md) | E36 | none | S | To do |
