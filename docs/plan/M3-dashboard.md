# M3 — Dashboard v1, currency and admin console

**Goal:** amounts are in AED, items have categories, the Overview and the upload queue work, and the
admin can view any user's spending.

**Demo at the end:**
- `make seed-demo` → the Overview shows a year of spend in AED.
- An INR invoice shows ₹ with its AED value.
- The admin opens a user's dashboard read-only, and the visit is in the audit log.

---

## E12 — Currency

### S-12.1 Exchange-rate store
**Depends on:** S-5.1 · **Size:** M · **Refs:** §6.2

**Story:** As a user, I want correct exchange rates for every date, so INR and other currencies
convert accurately to AED.

**Tasks**
- [x] `fx_rates` table (global).
- [x] Daily job on the `maintenance` queue fetches the ECB daily reference rates.
- [x] `make fx-backfill FROM=2015-01-01` loads the ECB history file.
- [x] Derive AED from the USD rate (AED pegged at 3.6725 per USD).
- [x] `rate(date, from, to)` uses the closest earlier business day.
- [x] The admin can enter rates by hand for currencies ECB doesn't cover.

**Acceptance criteria**
- The INR→AED rate for a past date matches the ECB-derived value.
- Weekends use Friday's rate.

**Automated tests:** derivation maths; weekend fallback; manual override.

**Test it:** `make fx-backfill FROM=2024-01-01`, then `make shell-api` and call `rate(...)` for a few
dates.

### S-12.2 AED conversion on invoices
**Depends on:** S-12.1, S-7.3 · **Size:** S · **Refs:** §6.2

**Story:** As a user, I want each invoice in AED as of its own date, with the original amount still
shown.

**Tasks**
- [x] On save or update, store `fx_rate` and `grand_total_aed`.
- [x] `make recompute-fx` reconverts all invoices.
- [x] The UI shows AED first and the original amount alongside (e.g. "AED 210.45 · ₹4,799").

**Acceptance criteria:** an INR invoice dated last March shows the AED amount at that day's rate.

**Automated tests:** conversion on save; recompute.

### S-12.3 Display currency
**Depends on:** S-12.2 · **Size:** S · **Refs:** §6.2

**Story:** As a user, I want to see my totals in INR when I choose to, while stored amounts stay in
AED.

**Tasks**
- [x] The display currency setting (S-2.3) converts amounts at query time for display only.
- [x] A badge shows the active display currency.

**Acceptance criteria:** switching to INR changes every displayed total; nothing in the database
changes.

---

## E13 — Categories and enrichment

### S-13.1 Category tree
**Depends on:** S-7.3 · **Size:** S · **Refs:** §11

**Story:** As a user, I want sensible categories, so my spending groups the way I think about it.

**Tasks**
- [x] Seed `categories`. Top level, then examples of the sub-levels:
  - Groceries (dairy, produce, bakery, household)
  - Dining
  - Electronics (TV, laptop, phone, accessories)
  - Appliances, Fashion, Health and pharmacy, Home, Fuel and transport, Travel
  - Utilities and telecom, Subscriptions, Education, Bank and transfer fees, Cash,
    Transfers to others, Other
- [x] Each category has a `default_purchase_nature`.
- [x] The admin can edit the tree.

**Acceptance criteria:** the tree is seeded and editable by the admin.

### S-13.2 Line-item categorisation with a cache
**Depends on:** S-13.1, S-4.3 · **Size:** M · **Refs:** §11

**Story:** As a user, I want every item put in a category automatically, and my fixes remembered.

**Tasks**
- [x] Keyword rules first, then the global `item_category_cache` (normalised description → category).
- [x] For anything not cached: a batched `item_category` call (up to 100 items per call).
- [x] When a user recategorises an item, it's saved to `user_category_overrides`, which take
  priority for that user.
- [x] The category can be edited on the invoice detail page.

**Acceptance criteria:** "AMUL TAAZA 1L" lands in Groceries > Dairy, and re-uploading uses the
cache with no AI call.

**Automated tests:** rules → cache → AI order; overrides win.

### S-13.3 Purchase type (first pass)
**Depends on:** S-13.2 · **Size:** S · **Refs:** §11

**Story:** As a user, I want one-time purchases separated from everyday ones.

**Tasks**
- [x] Set `line_items.purchase_nature` from the category default.
- [x] Mark an item `durable` when it's in Electronics or Appliances and at or above a threshold
  (setting, default AED 500).
- [x] Values: durable, consumable, dining, service, travel, fee.

**Acceptance criteria:** a laptop invoice line becomes durable, and milk becomes consumable.

---

## E14 — Overview and queue

### S-14.1 Demo data generator
**Depends on:** S-13.3, S-12.2 · **Size:** M · **Refs:** §17

**Story:** As the developer, I want realistic fake data, so dashboards can be built and tested
without real invoices.

**Tasks**
- [x] `make seed-demo` creates 2 demo users with 12 months of synthetic invoices and line items:
  - AE and IN merchants, several currencies
  - groceries every 2–4 days, monthly utilities, a few durables, dining
- [x] Demo data is marked `is_demo` and uses no AI calls.
- [x] `make clear-demo` removes it.

**Acceptance criteria:** running both commands leaves no demo rows behind.

### S-14.2 Overview tab
**Depends on:** S-14.1 · **Size:** L · **Refs:** §12

**Story:** As a user, I want one page that shows where my money goes.

**Tasks**
- [x] Aggregation API, reading invoices until the spend ledger takes over in M6:
  - spend this month and year to date
  - 12-month trend
  - by category (top level, drill down), by merchant (top 10), by country
  - recent invoices
  - alert counts (needs review, possible duplicates)
- [x] UI: number cards, a trend line, a category donut or bar, merchant bars, a country split.
- [x] Filters: date range and country.
- [x] Every amount is AED in display currency.

**Acceptance criteria:** with demo data, every number matches a direct SQL check (the report
includes that check), and the page loads in under 1 second.

**Automated tests:** aggregation API tests against seeded data.

**Test it:** `make seed-demo`, sign in as the demo user, and compare the Overview with the SQL in the
report.

**Notes (as built):** spend = invoices whose document is `processed` or `needs_review` and that have
an AED amount; the spend day is the invoice date, or the UTC upload day when it has none. Category
totals split each invoice's AED amount over its lines by `line_total` (lines without a category, and
invoices without lines, are "Uncategorised"). "Possible duplicates" counts exact duplicate uploads
until S-17.4. The SQL checks are in `api/tests/test_overview.py` (`test_demo_numbers_match_sql`).

### S-14.3 Upload and queue view
**Depends on:** S-5.1 · **Size:** M · **Refs:** §7, §12

**Story:** As a user, I want to see each batch's progress and what needs my attention.

**Tasks**
- [ ] Batch list: when, source, count per status, updated live (server-sent events).
- [ ] Batch detail: documents grouped by status, with rejection reasons.
- [ ] Actions: retry failed, delete batch.

**Acceptance criteria:** uploading 10 files shows the counts moving live until done.

---

## E15 — Admin console

### S-15.1 Users overview
**Depends on:** S-14.2, S-2.3 · **Size:** M · **Refs:** §13

**Story:** As the admin, I want a summary of each user's activity.

**Tasks**
- [ ] Create `admin_spending_*` views. Spending data only; see §13 for exactly what's included.
- [ ] Grant the `app_admin` role SELECT on these views only.
- [ ] Admin page lists each user with: invoice count, spend this month in AED, needs-review count,
  last upload.

**Acceptance criteria:** the numbers match each user's own Overview.

**Automated tests:** `app_admin` can read the views but can't read the base tables directly.

### S-15.2 View as user (read-only)
**Depends on:** S-15.1 · **Size:** L · **Refs:** §13

**Story:** As the admin, I want to open a user's dashboard exactly as they see their spending,
without being able to change anything.

**Tasks**
- [ ] "View as" opens the user's Overview, Invoices, Assets, Recurring and Insights, served by
  `app_admin` from the spending views.
- [ ] Banner "Viewing as <name> (read-only)" with an Exit button.
- [ ] Every write endpoint returns 403 during view-as, and tabs outside spending are hidden.
- [ ] An `audit_log` entry when a view-as session starts and ends.

**Acceptance criteria**
- The admin sees the user's spending.
- Any edit attempt returns 403.
- The audit log shows the session.

**Automated tests:** 403 on writes; audit entries; data comes only from the views.

**Test it**
1. As admin, open the demo user with "View as" and try editing an invoice: it's blocked.
2. Check the Admin → Audit log.
