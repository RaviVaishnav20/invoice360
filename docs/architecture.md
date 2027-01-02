# Invoice 360 — architecture and decisions

This is the single reference for what the app does and how it is built. Stories in `docs/plan/`
point to sections here, written as "§n".

---

## 1. Product and scope

- **Bills in:** users upload invoices, receipts, screenshots, and bank and card statements from a
  phone or laptop, or pick bill emails from their Gmail.
- **Read and checked by AI:** the app detects what each document is, extracts it with a prompt
  and schema made for that document type, checks the result, and saves it.
- **Spending dashboard:** each user sees where their money went, which card or account paid for
  each product, which purchases are one-time and which repeat, warranties, trips, and tax paid.
- **Size and place:** 1–10 users, with an admin who can see each user's *spending* (only spending).
- **Where it runs:** locally in Docker first. Cloud deployment is in the backlog.
- **Regions:** UAE and India. **Base currency:** AED.

## 2. Decisions log

| # | Decision |
|---|---|
| D1 | Each user has their own dashboard. The admin can open any user's dashboard read-only, and sees **spending only** (§13). |
| D2 | All totals are in AED. INR and other currencies are converted using the rate for the document's date and stored with it (§6). |
| D3 | A separate prompt and schema per document type. Every type extends one shared base schema, so dashboards always read the same fields (§5). |
| D4 | New types **switch on automatically** once they pass background tests. The admin is notified with a one-click rollback, and a watchdog rolls back bad versions (§5.4). |
| D5 | Uploads from phone (camera, several pages per invoice, screenshots, Android share) and laptop (files, folders, ZIP) (§7). |
| D6 | Each user can connect their own Gmail. Bill emails are shown **50 at a time** with AI labels; the user ticks which ones to process (§8). |
| D7 | Google app: built in Testing mode, then switched to In production without Google verification under the personal-use exception (1–10 known users) (§8.1). |
| D8 | Bank and card statements from UAE and Indian banks, each with its own prompt and schema per bank and type. Passwords are stored per account, encrypted (§9). |
| D9 | Every dirham is counted once. Invoices and bank transactions are matched. Transfers between the user's own accounts and card bill payments are excluded (§10). |
| D10 | Cash withdrawals count as spending under "Cash". Cash receipts are taken out of that cash, not added on top (§10.3). |
| D11 | Claude and GPT, both on Azure Foundry, sit behind one provider interface. The provider and model are chosen per stage in settings and compared with `make eval` (§14). |

## 3. Services and data flow

| Service | Role |
|---|---|
| `web` | Next.js PWA: dashboard, uploads, review screens, admin |
| `api` | FastAPI: REST + server-sent events, auth, registry, queries |
| `worker` | Celery: pipeline stages, Gmail sync, scheduled jobs (FX, warranties, watchdog) |
| `db` | PostgreSQL 16 |
| `redis` | Celery broker, sessions, live progress pub/sub; append-only file on a named volume, so a restart keeps queued jobs |
| `caddy` | HTTPS hostname so phones can use the app (from M4) |

Flow: **upload / phone / Gmail → api stores the original → worker runs the pipeline (§4) →
results saved → dashboards read the spend ledger (§10)**. Live status changes reach the browser by
server-sent events.

## 4. Document pipeline

```
ingest → preprocess → quality gate → triage → route
   invoice route:   type resolution → extract → validate → enrich → processed | needs_review
   statement route: account match → unlock → page-wise extract → balance checks → enrich → match
```

### 4.1 Stages

1. **Ingest:**
   - Store the original and compute its SHA-256. An exact duplicate for the same user becomes
     `duplicate`, linked to the original. If the original stopped as `unclear_image` or `failed`,
     it runs through the pipeline again instead (same ID), since the app may have been fixed since.
2. **Preprocess:**
   - A text file (`.txt`, S-34.32: an order page copied as text) is laid out as a PDF and goes on
     as a digital one, its text as the text layer. It is the only type its name also decides: text
     has no signature. A Flipkart travel booking in one prints no year and no booking date; both
     come from its booking ID, and its
     flight numbers from the text (`app.documents.flipkart_travel`).
   - Fix EXIF rotation, convert HEIC to JPEG, strip GPS data, and shrink to a long edge of
     2000px.
   - PDFs are rendered to page images, and their text layer is extracted. A PDF may have up to
     `STATEMENT_MAX_PAGES` (200) pages; above it, it fails (S-34.7).
   - Encrypted PDFs go to `password_needed`.
   - Very tall screenshots are cut into overlapping tiles.
3. **Quality gate (no AI):**
   - Checks blur (Laplacian variance), brightness and minimum size.
   - A clear fail becomes `unclear_image` with a reason. Borderline images continue, flagged.
   - Screenshots and digital PDF pages skip the blur and lighting checks (they are rendered, and
     dark mode is dark on purpose); only their size is checked. For a screenshot, triage's
     `missing_parts` takes the blur check's place: one that doesn't show the total becomes
     `unclear_image` ("Total not visible").
   - Scanned PDF pages can't have glare: a sharp one with some ink is only borderline when very
     bright. A light PDF page with almost no ink (`QUALITY_BLANK_CONTRAST`), such as the footer
     page a browser adds when printing an email, is skipped when another page isn't blank; a PDF
     of only blank pages still fails (S-34.14).
   - A document stopped as `unclear_image` or `failed` has "Try again", which runs its own file
     from the start (S-34.14).
4. **Triage (small model):** sees every page, or only the first 5 of a PDF longer than
   `PDF_MAX_PAGES` (30), and is told how many there are. Only a bank or card statement may be
   longer than that: anything else that long becomes `failed` ("PDF has too many pages") before
   any extraction call (S-34.7). It returns:
   - whether it's a bill, and its `doc_kind`
   - legibility and missing parts
   - merchant, platform, country, currency, language and category
   - how many receipts are in the image, and the source kind
   - each separate bill's pages (`bills`) and the receipts starting on each page
     (`receipts_per_page`), from triage v4 (S-34.11). Invoices with different invoice numbers are
     separate bills, even when they share an order or source document number.
   - a box around each receipt when one page or photo holds several (`receipt_boxes`, in
     thousandths of the page), from triage v5 (S-34.12).
   - **What the user said it is (S-34.21, `app.documents.kinds`):** the Upload and Scan screens
     ask "What is it?" for the whole batch: Detect automatically (the default), Invoice or receipt,
     Bank or card statement, Flight or travel document, Contract or Other (Investment statement
     joins with S-34.22). The last choice is remembered on the device. It is saved on the document
     as `user_kind` (null for Detect automatically), and parts cut from it inherit it.
     - A statement or contract skips the triage call: the document is read as one straight away
       (triage stored as `{user_kind, doc_kind, skipped}`). A statement starts as `bank_statement`
       and becomes `card_statement` once its account turns out to be a credit card's.
     - Any other kind is told to triage (from v7), which follows it unless the file clearly isn't
       that. When triage's kind doesn't fit (an invoice that looks like a statement, contract,
       travel record or not a bill; a travel document that looks like a statement, contract or not
       a bill; "Other" that looks like a bill), the document goes to `needs_review` saying both
       ("You said this is an invoice or receipt, but it looks like a bank statement"), with
       `kind_mismatch` in its triage, before any split. The panel offers "Read as" what it looks
       like, or keeping the user's kind (`POST /documents/{id}/keep-kind`): an invoice is read as
       one, a travel document's flights are read, "Other" becomes `not_a_bill`.
     - "Read again as…" in the document panel (`POST /documents/{id}/read-as`) changes the kind of
       a finished or stopped document and reads it again: from triage when it got that far
       (processed, needs_review, not_a_bill), from the start otherwise (unclear_image, failed).
       What an earlier reading saved (invoice, statement, contract, flights) is dropped first.
     - A CSV or Excel statement is always a statement; its kind is ignored.
5. **Route:** by `doc_kind`.
   - **Several bills on separate pages** (a noon order with one tax invoice per item, a phone scan
     of several receipts) split the document, unless it is a statement, a contract, not a bill,
     a part already, or longer than `PDF_MAX_PAGES` (S-34.11, `app.documents.splitting`). The
     pages each bill starts on are the cuts; each part runs to the page before the next cut, so
     one invoice over several pages is never cut; outside a PDF a part starts only at a new photo,
     so the overlapping tiles of one tall screenshot are never cut either. Each part becomes a new document in the same
     batch holding copies of its pages, starts at `quality` (its pages were checked as the
     original's), and is triaged, extracted, validated and enriched on its own; the original
     becomes `split`. A part's id and hash come from the original's and its pages, so running the
     split again adds no parts, and an exact re-upload of the original is still a re-upload. Parts
     of one split are never merged or suggested as a merge with each other (§7), and are
     near-duplicates of each other only when they show the same invoice number.
   - **Several receipts on one page or in one photo** (S-34.12, `app.documents.receipts`) are each
     cropped into a part of its own, when the document has one page and isn't a crop itself (a
     page part cut above is cropped in turn; it becomes `split` too). The paper outlines are found
     with OpenCV (`app.documents.cropping`: Otsu threshold of the page, closed so the text joins
     its paper, blobs of 3-90% of the page filling their rotated rectangle). They are used when as
     many as triage counted; otherwise triage's own boxes, when as many and apart. Each box is cut
     and deskewed (an outline's rotated corners warped upright; a drawn box straightened by the
     paper inside it) and graded by the quality gate's rules. Each crop becomes a part holding the
     crop as its one page, its box in `split_box`, starting at `quality`; its id and hash come
     from the original's and its box, so the same boxes make the same parts. When no box set fits,
     or a crop fails the gate, the document goes to `needs_review` with "Mark the receipts"
     (`receipt_boxes` keeps the boxes proposed): the user draws or adjusts a box per receipt on
     the page (`PUT /documents/{id}/receipts`), and saving crops them the same way. Marking again
     replaces only the crops whose box changed. A crop is never cropped again: one that still
     holds several receipts is marked on its original. Several receipts on pages that weren't cut
     apart (the tiles of one tall screenshot) go to `needs_review`, asking for one upload each.
   - Invoices, receipts, tickets, bookings, refunds and payment proofs go to the invoice route.
   - Bank and card statements go to the statement route (S-25.1, `app.pipeline.statement`), run by
     the extract stage. A small call on the first 2 pages (`schemas/statements/identify/v1/`)
     names the bank, kind of account, last 4 digits, currency and card member. The statement is
     matched to the user's account (§9.1), its statement type is resolved (§5.3), and the account
     is stored in `documents.account_id`. Until page-wise extraction exists (S-25.2), the document
     ends `processed` with a note naming the account.
   - `not_a_bill` stops.
6. **Extract (mid-tier model):**
   - The type's prompt + composed schema (§5) are sent with every page's image and text.
   - One automatic repair retry is made with the validation errors.
   - Values not visible on the document must be null.
7. **Validate (plain code):** totals, tax rates, dates, tax-ID formats (§6.3). Any failure →
   `needs_review` with the failing fields marked.
8. **Enrich:** category, purchase type, product, warranty, AED conversion, near-duplicate check,
   payment matching.
   - **Near-duplicates** (the same invoice in another form, e.g. the emailed PDF and a photo):
     same merchant + invoice number, or, when there are no numbers to compare, same merchant +
     date + currency + equal total + the same line items (S-36.4). The later upload becomes
     `duplicate`, linked to the earlier one; its invoice is kept but not counted, and shows in the
     Overview's "possible duplicates" alert (exact re-uploads don't). **Not a duplicate** puts it
     back as it was and remembers the pair (`not_duplicate_of`), so it's never marked again. Pairs
     S-17.3 judged as pages of one invoice are left out.
   - Two real purchases often look alike (two rides of 20.00 and 20.10 on one day), so totals
     must be equal and differing line items make two purchases. When the date, currency and total
     agree but one has no line items to compare, the check only **suggests**: the later invoice
     keeps counting, `documents.possible_duplicate_of` names the earlier one, it shows in the
     "possible duplicates" alert, and its page asks "It's a duplicate" (marked as above) or "Not a
     duplicate" (never suggested again). Printed times aren't read yet (backlog).

### 4.2 Document statuses

`queued, preprocessing, quality, triage, extracting, validating, processed, needs_review,
not_a_bill, unclear_image, duplicate, password_needed, failed, merged, paused, split`

`merged`: the document's pages were added to the document before it in its batch (§7), which it
points at (`merged_into`). Splitting moves it back to `triage` to be read on its own.

`split` (S-34.11): the document's pages held several bills, each cut into a document of its own
(§4.1, stage 5), or its photo or page held several receipts, each cropped into one (S-34.12). It
is never counted; its parts point at it (`split_from`, with the pages they hold in
`split_first_page` and `split_last_page`, and a crop's box in `split_box`) and are deleted with
it. Upload shows it as "Split into N invoices" with a link to each part ("Page 2", or "Receipt 2"
for a crop); each part's panel links back to it. Marking its receipts again moves it from `split`
to `split`, replacing the crops whose box changed.

`paused` (S-33.2): a bulk or Gmail document waiting before an AI stage because its user's monthly
AI budget is reached (§14). It moves there from `quality` (before triage) or `triage` (before
extraction), keeps that stage in `documents.paused_stage`, and goes back to the status it came
from, and on through that stage, once the user is under budget again.

Every change is recorded in `document_events`. Transitions are guarded, so a document can't jump
to an invalid state.

A document whose stage job was lost (the broker down at upload, a lost queue) would stay in its
pipeline status. Every 15 minutes a maintenance job queues again the stage of each document in
`queued` to `validating` untouched for `PIPELINE_STUCK_MINUTES` (120): `queued` gets preprocess,
and a stage's own status gets that stage again, which resumes it. The limit is above the longest
rate-limit wait and Redis's one-hour redelivery, and a document is queued again at most once per
limit (REVIEW H2).

When a user saves an invoice from its detail page, the validators run again and the document
moves between `processed` and `needs_review` to match; every changed value is written to
`corrections`, and the invoice's `review_status` becomes `reviewed`. **Delete invoice** on the
detail page asks first, then deletes its document (`DELETE /documents/{id}`): the invoice, its
lines, links and files go, and every total stops counting it. An email it came from stays
imported, so the Gmail sync doesn't bring it back; that is how a bill imported twice (e.g. a
payment app's email and the bank's) is removed.

The review queue walks through every `needs_review` invoice. **Approve as is** marks it `reviewed`
and moves the document to `processed` without changing a value; the failing checks stay in
`invoices.validation`. For admins, **Reprocess with…** runs extraction again on the provider they
pick (Claude or GPT): the document goes back to `triage`, the pick is kept in
`documents.llm_override` for that one run, the fallback is off, and the same invoice is updated.

Any new reading of an invoice the user reviewed or corrected (a merge, a split, "Read again as…",
a reprocess) replaces its values, the corrections too (they stay on record in `corrections`). So
it goes back to `unreviewed` and its document to `needs_review`, whatever the checks say
(S-36.6). The web asks before a merge, a split or "Read again as…" of a corrected invoice.
**Delete invoice** asks the detail page's question and deletes it the same way (for example a card
bill payment, or a bill imported twice); the queue then shows the next one.

The Invoices list also shows the user's documents that stopped before an invoice was made
(`failed`, `password_needed`, `not_a_bill`, `unclear_image`, `paused`; not a statement's document),
labelled by the email's sender or the filename and dated by upload; one opens the document panel
with its fixes. Rows can be ticked: **Delete N selected** asks once and deletes their documents
(`POST /documents/delete`, up to 100), and **Approve N as is** approves the ticked `needs_review`
invoices. In-progress and merged documents stay on the Upload tab only. During "view as" neither
the stopped documents nor the ticks show (S-34.6).

A user can fix a stopped document (`unclear_image`, `not_a_bill`, `failed`, `password_needed`)
without making a new one: **Replace file**, or **Retake page N** on a document combined from
several photos, puts it back to `queued` with the same ID. **It is a bill — process anyway** moves a
`not_a_bill` document to `triage`, so it goes on to extraction; the model's answer is kept,
marked `user_says_bill`.

### 4.3 Document kinds

`tax_invoice, receipt, order_confirmation, order_screenshot, payment_proof, flight_ticket,
hotel_booking, refund, subscription, contract, bank_statement, card_statement, travel_record,
not_a_bill`

A `contract` (triage v2, S-21.4) is a signed application form, service agreement or plan contract
with a minimum term. Its terms are read into `contracts` by the extract stage
(`schemas/contracts/v1/`) instead of an invoice, and the document ends `processed` with no invoice:
nothing was paid on it, so it never adds to spend. A user can read any finished document again as
a contract ("Read again as… Contract", S-34.21; it replaced "It is a contract").

A `flight_ticket` is an e-ticket or ticket receipt with the fare paid, and a `hotel_booking` a
confirmation or invoice with the price (triage v3, S-22.1). A boarding pass, a check-in reminder, a
flight status notice or an itinerary with no price is not a bill: the purchase is on the ticket.
From triage v6 (S-34.20) such a document that names a flight is a `travel_record`: the extract
stage reads its flights (`schemas/travel_record/v2/`, `app.pipeline.travel_record`) instead of an
invoice, and it ends `processed` with no invoice, so it never adds to spend. Its flights join the
user's Travel page (§11). From triage v9 (S-34.35) a train or bus ticket with no fare is a
`travel_record` too (travel record v2 reads each leg's `mode`), and a train or bus ticket with its
fare, or a taxi or ride app receipt, is an ordinary bill read under the travel category (layer v4:
`booking_type` `cab`, the ride as its one segment from pickup to drop-off, and its `city`).

## 5. Schemas and the type registry

### 5.1 Three layers

| Layer | Contents | Location |
|---|---|---|
| Base | Invoice: merchant, invoice_no, order_no, date, currency, subtotal, tax_total, discount, shipping, grand_total, payment_method (+ card last 4), line_items[description, qty, unit, unit_price, line_total, tax_rate, tax_amount]. Statement: bank, account last 4, period, currency, opening/closing balance, transactions[date, posting_date, description, debit, credit, balance, reference] | `schemas/base/` |
| Category / account type | E-commerce (order_id, seller, warranty, serial/IMEI), grocery (weight, unit price), restaurant (covers, service charge, tip), fuel, pharmacy, utility, travel (PNR, segments, passengers, fare, taxes, add-ons, hotel dates), subscription. Statements: bank account, credit card (due date, minimum due, total due, limit, card member, instalment plans) | `schemas/categories/`, `schemas/statements/` |
| Merchant or bank + region | Merchant: `amazon.in` GSTIN/HSN/CGST/SGST/IGST, `amazon.ae` TRN/VAT, `myntra.in` brand/size… Bank: UPI/NEFT/IMPS references, FX columns… | `schemas/types/<key>/v<n>/` |

- **How the layers combine:** the composer joins them with `allOf` into one JSON Schema. For GPT's
  strict structured outputs, an adapter makes optional fields nullable and every field required.
- **Where values are stored:** merchant- and bank-specific fields go in `extras` (JSONB).
  Dashboards read only base and category fields.
- **Region rules** (`schemas/regions/ae.md`, `in.md`) are added to every prompt for that country.

### 5.2 Type keys and versions

- **Key format:** `{merchant_or_bank}.{country}.{doc_kind_or_account_type}`, e.g.
  `amazon.ae.tax_invoice`, `emiratesnbd.ae.credit_card`, `hdfc.in.bank_account`.
- **Fallback keys:** `generic.{country}.{category}`, and for statements
  `generic.{country}.{account_type}`.
- **Seeded invoice types:** `amazon.in.tax_invoice`, `amazon.ae.tax_invoice`,
  `flipkart.in.tax_invoice`, `myntra.in.tax_invoice`, plus the generic fallbacks.
- **Global, not per user:** types are shared across users, and only the admin and the system
  change them.
- **What a version stores:** prompt, extension schema, detection hints, model preference, eval scores, background-test results, activation mode, activated and
  rolled-back times.
- **Regression gate (S-33.1):** the admin's Activate first reads the type's reviewed or
  corrected invoices (up to 10) with the version and with the active one. If field accuracy, line
  items or validators passed drops by more than a tolerance (2 points), it is refused with the
  failing metrics; the admin can still switch it on with a reason, which is audit-logged. Each
  run's scores for both versions are kept in `type_version_gates` (no values).
- **Versions never change once saved.** One version is active per type, and rollback is
  supported. The one exception is a statement type's `column_mapping`: the CSV and Excel layouts
  learned from banks' files are added to the active version as they arrive (S-25.4, §9.3). They
  describe a bank's file format, not what the version tells the AI.

### 5.3 Finding the type

Triage gives merchant, platform, country and kind. Resolution then tries, in order:

1. the exact key
2. aliases (e.g., "Amazon.ae" = "Amazon UAE")
3. a fuzzy merchant match (rapidfuzz ≥ 90)
4. the generic fallback

### 5.4 New types switch on automatically

1. **No match:** the document is extracted with the generic fallback and marked *provisional*. A
   `type_proposal` is created or updated for its key.
2. **Generate:** once the proposal has **N samples** (setting, default 2, counted across all
   users), the generator model drafts a prompt, extension schema, detection hints and field
   mapping. It sees the samples' PII-redacted extracted JSON, never raw images; no example is
   stored with the version (S-36.7).
3. **Test in the background:** the draft runs on every sample. To pass, it needs:
   - a valid schema that contains every required base field
   - all validators passing on every sample
   - base fields that match or beat the generic extraction
4. **Pass → switch on**, if the samples come from two or more users (S-36.7). A version changes
   how every user's documents are read, so one user's documents can't switch one on: the
   proposal waits in `approval`, the admin is asked to check it, and their Activate (with its
   regression gate) switches it on.
   - the version becomes active immediately
   - provisional documents are re-extracted
   - the admin gets a notification with Rollback
5. **Fail:** the type stays on generic and generation is retried when new samples arrive. After 3
   failures the admin is notified.
6. **Watchdog** (runs hourly): if more than 20% of a version's last 20 documents fail validation
   or need review, it rolls back to the previous version (or generic) and alerts the admin.
   It watches versions that switched on automatically; versions a person chose are left alone.
7. **Improvements:** after K user corrections (default 5), version n+1 is generated. It switches on
   only if it beats the current version on that type's corrected documents, and those come from
   two or more users (S-36.7); otherwise it waits as a draft for the admin.
   - **Counted:** documents of a *generated* type (any of its versions) corrected since the last
     attempt. Seeded types are kept by hand, and generic fallbacks are never improved. The check
     runs after each invoice edit that writes corrections; the corrections counted are used once,
     whatever the outcome.
   - **Drafted** by the generator from the newest corrected documents (their corrected values,
     redacted), with the current merchant rules and the corrected field names
     (`schemas/generator/improve/v1/`).
   - **Compared** on the newest 10 corrected documents, each read with both versions without
     saving: base fields plus line count and line total, against the corrected invoice. "Better"
     means more fields right and validators passing on at least as many documents. The draft then
     switches on as `auto` (so the watchdog guards it); otherwise it stays a draft. Scores go in
     `eval_scores` (counts and field names only), and the admin is notified either way.

Statement types follow the same flow, with the statement checks from §9.3 as the validators.
Until those checks exist (S-25.3), statements read with a generic type only collect samples in
their proposal (`{bank}.{cc}.{account_type}`); no type is generated for them yet.

## 6. Regions, currency and tax

### 6.1 Region rules

- **Dates:** written day first (DD/MM/YYYY) in both countries.
- **India:** lakh grouping (1,00,000), GST split into CGST/SGST/IGST, GSTIN, HSN codes.
- **UAE:** VAT 5%, TRN, receipts in Arabic and English.

### 6.2 Currency

- **Rate source:** ECB daily reference rates, plus the ECB history file to backfill past dates.
- **AED** is pegged to USD at 3.6725, so AED rates come from the USD rate.
- **Currencies ECB doesn't cover:** the admin enters rates by hand.
- **Rate used:** each document uses the rate for its date, or the closest earlier business day.
  The rate and the AED amount are stored on the document.
- **Corrected rates (S-34.26):** when a rate is added, corrected or removed, every invoice and
  statement row is converted again at the rate for its date, then transfer costs and payment links
  are worked out again.
- **Card transactions:** the AED amount actually charged is the true cost (§10).
- **Display currency:** each user has one (default AED). It's for display only; stored amounts
  stay in AED.

### 6.3 Validators

- **Totals:** line totals + tax + shipping − discount = grand total, within AED 0.05 or 1%.
- **Tax rates (by date):**
  - UAE VAT is 5%.
  - India's GST rates live in a dated config table. Since 22 Sep 2025, the main rates are 5% and
    18%, plus 40% for luxury and sin goods. Before that the slabs were 5/12/18/28%. Special rates
    (exempt goods, gold) are listed in the same table.
- **Date:** not in the future, and not older than 15 years.
- **Currency** matches the country, or the document is clearly foreign (e.g., during a trip).
- **Tax IDs:** GSTIN must be 15 characters with a valid state code and checksum. UAE TRN must be
  15 digits.

The validators live in `api/app/validation/` and read the saved invoice, so they can run again
after a correction. The totals check tries the common printed layouts: tax added or already
included, the discount subtracted or already taken off, restaurant charges (service charge,
municipality fee, tip) and an amount paid by insurance. A missing date or total is a failure;
a check with nothing to check (no rate table for the country, no tax ID printed) is skipped.
Results are stored in `invoices.validation` per field path (`grand_total`,
`line_items/0/tax_rate`), and the dated rate table is `api/app/validation/tax_rates.py`.

## 7. Upload channels

- **Laptop:**
  - drag-and-drop of many files, a whole folder, or a ZIP (unpacked safely, with limits)
  - "These are one invoice" combines selected files into one document
- **Phone (PWA):**
  - **Scan** opens the rear camera.
  - **Multi-page capture:** Add page / Retake / Done, reorder, delete, and a hint to overlap long
    receipts. All pages go up as one document.
  - Photos are compressed in the browser before upload.
  - On Android, files can be shared into the app (share target). iOS uses a Shortcut with a
    personal upload token.
- **Screenshots:**
  - Accepted kinds: invoice PDFs, order pages, payment confirmations.
  - Order screenshots are provisional and get replaced when the real invoice arrives: matched by
    order number alone (a marketplace screenshot names the platform, the invoice the seller), in
    either upload order. The screenshot keeps its status but stops counting
    (`invoices.counts_in_totals = false`) and links to the invoice (`linked_invoice_id`); deleting
    that invoice counts it again. A screenshot without an order number that the near-duplicate
    check pairs with a real invoice is always the duplicate, whichever came first.
  - Payment confirmations (`payment_proof`: UPI, card or bank screens) hold the payee as merchant,
    the amount, date and method. When a document finishes, a proof that still counts is linked to
    the invoice it paid: same currency, totals within 1%, dates at most 2 days apart, similar
    merchant names (equal, one's words inside the other's, or close in spelling). Of several, the
    closest date wins, then the closest amount. A linked proof stops counting and points at the
    invoice (`linked_invoice_id`); an unmatched one counts, marked "no item details". An invoice
    arriving later takes the proofs that match it; a proof linked to an order screenshot moves to
    the invoice that replaces it; deleting the invoice counts the proof again. A proof is never the
    original in the near-duplicate check (§10.1).
  - The extraction prompt ignores the status bar, app chrome and adverts.
  - Tall screenshots are cut into tiles (§4.1).
- **Bulk handling:**
  - one job per file, with live batch counts
  - concurrency limits and a rate limiter per AI provider, with backoff on 429 errors
  - consecutive images with the same merchant and invoice number are merged automatically;
    weaker signals produce a "Merge?" suggestion
  - the check runs when a document finishes the pipeline, against its neighbours in upload order
    (`documents.seq`) that have finished too, so it uses the extracted invoice and order numbers
    and never touches a document still being worked on. A merge copies the second document's
    pages after the first's and extracts the first again; the second becomes `merged`. If the
    user already reviewed or corrected either invoice, the pair is only suggested. Weak signals:
    the first has no total, the next has no header, and the merchants don't differ. "Split" undoes
    a merge; a split or dismissed pair is never merged or suggested again (`merge_suggestions`)
- **Phone access:**
  - Phones need HTTPS, which the HTTPS hostname provides (Caddy with a real certificate via DNS
    challenge, or a Cloudflare Tunnel).
  - Google sign-in also needs a real hostname, or `localhost` from the laptop.

## 8. Gmail

### 8.1 Google setup

- **Permission:** `gmail.readonly` only.
- **While building — Testing mode:**
  - The ~10 users are added as test users.
  - Access expires 7 days after the user approves, so the app shows "Reconnect Gmail".
- **When stable — In production, without verification:**
  - Uses the personal-use exception for a few users who are all known.
  - Users click past the "unverified app" warning once.
  - The weekly expiry stops.
  - Never share the app publicly: the 100-user limit counts every account over the project's
    lifetime.
- **Redirect address** must be HTTPS on a real domain, or `http://localhost`. Bare IP addresses
  are refused.

### 8.2 Connection

- **Sign-in:** OAuth web flow with state + PKCE. The refresh token is stored encrypted in
  `connected_accounts`. A user can connect more than one Gmail account.
- **Expired access** (`invalid_grant`) → status `needs_reconnect`, a banner and a notification.
- **Token check:** every hour each connected account's refresh token is used once, so an expired
  token is noticed before a sync needs it.
- **Disconnect:** access is revoked at Google, the token is deleted, and the user chooses whether
  to keep or delete imported data. If Google can't be reached, nothing changes and the user tries
  again; a token Google already dropped counts as revoked.

### 8.3 Review screen: 50 at a time

1. **Search:** presets for all bills, travel, shopping, payments, statements, airline emails since
   2017, or a custom Gmail query, plus a date range. Presets use `category:purchases`, keyword and
   attachment searches (invoice, receipt, tax invoice, فاتورة) and known sender domains (S-31.1:
   the presets are data, `schemas/email/search/v1/presets.json`; what Gmail files
   under Promotions is left out of every preset and of sync, unless it has a PDF or is also under
   Purchases, S-34.29; a custom query is sent as typed). Date range: last 12 months, 3 years, all, or custom dates (S-34.30): from one day to
   another, both included, sent as `after:` and `before:` in Unix seconds at midnight in Dubai,
   because Gmail reads plain dates in Pacific time. A preset may fix its own start date
   (`after`): "Airline emails since 2017" (S-34.20) always searches from 1 Jan 2017, and the date
   range is shown as "Since 2017". In that search boarding passes and flight bookings with no
   price are ticked by default: they are read as travel records, for the Travel page.
2. **List:** `messages.list` with 50 results per page. The page token is saved in
   `mail_review_sessions`, with Gmail's result estimate. Each page loads in the background
   (`google.fetch_page`, `pipeline` queue); the session is `loading`, then `ready` or `failed`
   (a failed page can be asked for again; so can one still `loading` after 10 minutes).
3. **Fetch:** the 50 messages are fetched with headers, preview text, attachment names and sizes,
   and whether each PDF is encrypted (PDFs up to 10 MB are downloaded to check). Each email is one
   `mail_messages` row per account and Gmail id; its text body (up to 20,000 characters) is kept
   only until the user decides about it. Calls take their cost from a per-account budget of 6,000
   units a minute (Redis) and back off on Gmail's rate limits (`Retry-After`, else 1, 2, 4, 8 s,
   five tries).
4. **Quick read:** one small-model call per page, text only. For each email it returns:
   - kind and merchant
   - amount and currency
   - one key detail (route, items, order number)
   - a short reason and a confidence

   (S-31.2: `google.label_page` on the `llm` queue, prompt `schemas/email/label/v1/`. Each email
   is sent as sender, subject, date, attachment names, preview and the first 1,000 characters of
   its body. The labels go to `mail_messages.ai_label` and the default tick to `ticked`; the
   session's `label_status` is `pending`, `done` or `failed`. A failed read leaves the page usable,
   with no labels and nothing ticked. A statement counts as from a registered account when the
   bank matches one of the user's active accounts and, if the email shows them, the last 4 digits
   match too.)
5. **Markers:**
   - already imported
   - matches an existing invoice
   - several emails for the same order or PNR, grouped into one row with the best one ticked

   (S-31.3, `app.google.grouping`, run as the quick read is saved. The quick read, now
   `schemas/email/label/v2/`, also returns each email's `reference`: its order number, booking
   reference or PNR. `group_key` is that reference upper-cased, letters and digits only, from 5
   characters. Refunds, statements, wallet top-ups, OTPs and promotions never join a group. On one
   page, emails with the same key are one row, led by the best email: invoice, then receipt or
   booking or renewal, then payment, then shipping update or boarding pass; then the one with a
   PDF, then the newest. Only the lead can stay ticked; the page API gives each member its
   `group_lead_id`. `mail_messages.markers` holds `already_imported` (imported before: `import_status = done`),
   `matches_invoice` (a bill with the same currency, total and a similar merchant as an invoice of
   the user, within 3 days; a refund only matches a refund) and `pays_invoice` (a payment
   confirmation of the same, 1 day before to 45 days after the invoice). An email with
   `matches_invoice` or `pays_invoice` is unticked. A decided email keeps its tick.)
6. **Default ticks:**

| Kind | Default |
|---|---|
| Invoice / receipt, flight/hotel/car booking with price, subscription renewal, refund | Ticked |
| Payment confirmation | Ticked only if no matching invoice |
| Statement from a registered account | Ticked (goes to the statement pipeline) |
| Wallet top-up, shipping update, boarding pass, OTP, promotion | Unticked |

   (S-31.4: the Email tab, hidden while an admin views as a user. It reopens the newest search
   (`GET /mail/sessions/latest`), and each tick is saved as it changes
   (`PUT /mail/sessions/{id}/ticks`, at most 100 per call). Only a group's lead can be ticked, and
   a decided email can't change. The preview reads the email's stored text, shown as plain text,
   and fetches page 1 of a PDF or an image attachment from Gmail only when it opens
   (`GET /mail/messages/{id}/attachments/{n}`). It is never stored. The type is checked from the
   bytes, the 10 MB cap applies, and encrypted PDFs are refused.)
7. **Actions:**
   - Process selected / Skip the rest / Always skip sender / Always process sender
   - Next 50, with the next page loaded in the background; Previous 50 back to a page already seen
   - Skipped emails, and undecided promotions (S-34.29), stay hidden unless "Show hidden" is on

   (S-31.5: `POST /mail/sessions/{id}/decisions` processes (a group's lead only), skips, or brings
   back a skipped email (`unskip`); a processed email can't be undone. Deciding sets `decision`
   (`processed` or `skipped`), `decided_by` and `decided_at`, and drops the email's text; a decided
   email keeps its decision when a later search lists it again, and isn't sent to the quick read
   again. "Skip the rest" skips every undecided, unticked email of the page, group members too.
   `sender_rules` hold one rule per sender address (lower case): an always-skip sender's undecided
   emails are skipped (`decided_by = sender_rule`) right away and as each later page is saved; an
   always-process sender's are ticked, but not a group member or an email the user already has.
   An always-process rule applies only when Gmail's own `Authentication-Results` header (the first
   one, written by `mx.google.com`) shows `dmarc=pass` for the From domain
   (`mail_messages.sender_verified`, S-36.7): anyone can write a From address, so any other email
   from that sender waits for review like the rest.
   Removing an always-skip rule brings back only the emails it skipped. Rules match an address, not
   a domain. The session keeps `current_page`, the page in view: once it is the newest page and its
   quick read is finished, the next page is loaded and read in the background (`keep_ahead`, after
   `google.label_page`), so `POST /mail/sessions/{id}/advance` shows it at once. The page API gives
   each page's own quick-read status and `reviewed`, the emails on pages 1 to N, for
   "Page 3 of ~25 · 150 of ~1,240 reviewed". "Process selected" only records the decision; S-32.1
   turns processed emails into documents. S-34.15: `POST /mail/sessions/{id}/back` moves
   `current_page` back one page, from the emails already saved, with no Gmail call (409 on page 1);
   "Next 50" then moves through the saved pages and only asks Gmail past the last one. The page
   count reads "of 3" once every page is loaded, "of ~25" from Gmail's estimate, else
   "of at least 3".)

### 8.4 Processing and sync

- **Processing a selected email:**
  - Each attachment (PDF or image) becomes a document with source `gmail`.
  - An email with no attachment is rendered as HTML in headless Chromium, with JavaScript off and
    remote content blocked (no tracking pixels), and becomes an image plus text.
  - Each Gmail message is processed only once (`gmail_message_id` is unique).

  (S-32.1, `app.google.importing`: "Process selected" sets `import_status = queued` and, after the
  commit, queues `google.import_messages` on the `pipeline` queue. Under a row lock, an email that
  isn't `processed` or is already `done` is left alone; the token is taken and the lock released
  before Gmail is read. The message is read again (its text was dropped on deciding). Each
  attachment that is a PDF or an image by its bytes, up to 25 MB, is one document; an image the
  HTML shows by Content-ID and that isn't marked as an attachment (a logo) doesn't count. An email
  with none is printed to an A4 PDF by headless Chromium (`app.google.render`: JavaScript off,
  every request aborted, context offline, a CSP allowing only inline styles and `data:` images,
  meta refresh removed, the email's own `cid:` images inlined, a From/Subject/Date header on top,
  at most 10 pages), so the PDF stage reads its text. Documents are `source_channel = gmail` with
  `connected_account_id`, `mail_message_id`, `mail_part` (the attachment's index, -1 for the
  rendered email) and `source_email` (sender, subject, date, kept after a "keep data"
  disconnect), unique per user, email and part. They join one batch per review page
  (`batches.mail_session_id`, `mail_page`) and are stored with the email marked `done` in one
  commit; an exact repeat of an earlier file is a `duplicate` as for uploads. When Gmail fails,
  the account needs reconnecting or rendering fails, the email is `failed` with `import_error`
  and nothing is stored. The invoice detail shows `source_email`; so do the Upload tab's
  document rows, the document panel and the password prompt, with the Gmail account it came
  through (S-34.2), and the prompt suggests a well-known bank the sender names. "View as" never
  does.)
  A failed import is not "Already imported" (REVIEW H3): the page API returns `import_status`
  and `import_error`, the row shows "Import failed" with the reason and a "Try again" button
  (processing it again, which starts `import_attempts` again), and each 5-minute sync of the
  account queues again its failed imports, up to 5 tries, except final failures (the email is
  gone from Gmail, a statement email with nothing attached), and imports still `queued` after 30
  minutes, whose job was lost.
- **Statements (S-32.2):** a statement email (the quick read's kind `statement`) also takes its
  CSV and Excel attachments, which go to the statement pipeline like an uploaded export (§9.3).
  It is never rendered: one with no statement attached ("log in to view it") is `failed` with
  "This email has no statement attached." A protected PDF is opened with the saved password for
  the sender's bank first (§9.2). An always-process sender's statement needs no review: once the
  quick read labels it, it is decided `processed` (`decided_by = sender_rule`) and its import
  queued (`app.google.sender_rules.auto_process`), so with the password saved it imports by
  itself. Its other emails are only ticked.
- **Sync:** every ~5 minutes, `history.list` runs from the last saved position. If that position
  has expired, a date search from the last sync is used instead. New bill-like emails appear under
  a "New" filter with a notification. Always-process senders skip review.

  (S-32.3, `app.google.sync`: beat sends `google.sync` every 5 minutes (`maintenance`), which
  queues `google.sync_account` (`pipeline`) for every connected account of every active user; a
  Redis lock keeps two runs on one account apart. An account's first sync only saves Gmail's
  current position (`connected_accounts.history_id`, from the profile); the past is for searching.
  Then `history.list` (messages added; drafts, spam, trash, chats and sent mail not sent to oneself
  left out) gives the new ids, and the "All bills" search from a day before `last_sync_at` says
  which are bills; on a 404 (position expired) that search alone is used, with a fresh position
  read first. Emails the app already has are left out. At most 50 are read in full and saved, oldest first, as the next
  page of the account's sync session (`mail_review_sessions.kind = sync`, one per account), with
  sender rules applied, and the page goes to the quick read as a search's page does. The position
  and `last_sync_at` move on only once every new email is saved, so with more than 50 the next run
  takes the rest; while a sync page's quick read is pending (and not stale) the account waits. On a
  sync page an always-process sender's email of any kind is decided `processed` and imported. The
  user is notified ("3 new bills in Gmail", linking to `/email?view=new`) of the emails the quick
  read ticked, or every undecided one when it failed, and of those imported by a sender rule. The
  Email tab's "New from Gmail" view (`GET /mail/sync/new`, with `PUT /mail/sync/ticks` and
  `POST /mail/sync/decisions`) lists every account's synced emails, undecided ones and those
  decided in the last 3 days, newest first; the newest search ignores sync sessions. An email a
  later search lists moves to that search. `connected_accounts.sync_status` (`ok`, `failed`) and
  `sync_error` show under the account in Settings, with the last sync time.)
- **Gmail API cost:** a project on the free Standard Tier is never charged. Each user gets 6,000
  quota units a minute; a full message costs 60 units, headers only 20, and an attachment 20.

## 9. Bank and card statements

### 9.1 Accounts and cards

- **Per account or card:** bank, country, type (savings, current, credit card, debit card, wallet),
  last 4 digits, currency, nickname, card member.
- **Matching a statement** (S-25.1): the same last 4 digits at the same bank, with bank names
  compared by their known short names (ENBD = Emirates NBD). An account of the statement's kind
  (card or bank account) wins over another, and an active one over an archived one. With no bank
  printed, only a last 4 that fits one account matches.
- **Unknown account on a statement:** it's added automatically, with a notification. Nothing is
  added when the bank, the last 4 digits or the country can't be told.
- **Merging two accounts (S-34.18):** from an account on the Accounts tab, "Merge into another
  account" moves everything that points at it to the account kept, in one transaction: its
  statements, transactions, documents, invoices paid from it, transfer prompts and saved password
  (the kept account's password wins when both have one). Then it is deleted. Only accounts of the
  same currency and statement kind merge. Transfers between the two become nothing (both sides
  typed `own_transfer` by the user), and the kept account is worked out again: overlaps, spend,
  transfer pairs and invoice links. The merged account's bank, type and last 4 stay as an alias
  (`account_aliases`), so its later statements match the kept account instead of adding it again.
  The kept account is then renamed or retyped with the edit form. Written in the audit log; not
  available during view-as.
- **Statement types:** a credit card's statements are read as `credit_card`, every other kind of
  account's as `bank_account`. Resolution tries the account's own bank type (`accounts.type_key`),
  then the bank's name (exact key, alias, fuzzy), then `generic.{cc}.{account_type}`.
- **Coverage (S-25.5):** shown month by month per account, with gaps highlighted.
  - a statement covers its printed period, or its first to last transaction date when none is
    printed (a CSV export)
  - each month is covered (every day), partial (some days) or missing (none)
  - the months run from the first covered one to the later of the last covered one and the
    month before the current one, so an unfinished month is never missing
  - gaps are runs of months not covered, listed on the Accounts tab (`GET /accounts/coverage`)

### 9.2 Passwords

- **One per account or bank:**
  - stored encrypted with the app key, with an optional hint, or "ask every time" (never stored)
  - write-only through the API: never shown again, never logged, never sent to the AI
- **Unlocking:**
  1. Work out the bank from the email sender, file name or the user's choice. File names match a
     bank by its full name or a known short name (ENBD, FAB, HDFC; S-24.2). A file from Gmail is
     matched by its sender first (S-32.2): the domain of the address (`estatements@emiratesnbd.com`,
     `alerts@hdfcbank.net`), else the sender's name, by the same rules; never the part before the
     `@`.
  2. Try that user's stored passwords for that bank (its accounts' first, then the bank's own),
     then the user's other stored passwords, so a file whose bank can't be told still opens.
  3. If none work, set `password_needed`.
- **Asking the user (S-24.3):** a `password_needed` document (statement or invoice) shows a
  password field, "Save for this account or bank" and an optional hint, with the saved hint for
  the bank the file seems to be from.
  - The API tries the password at once, in memory. A wrong one says "That password didn't work.
    Try again." and counts: five tries per document (`documents.password_attempts`), then only
    "Replace file". Replacing the file or opening it starts the count again.
  - With "save", it is saved for the chosen account or bank, replacing the one there, so the next
    file from that bank opens by itself. Without, it reaches the worker once: encrypted with the
    app key, in Redis for an hour, deleted when read.
  - The document then goes back to `queued` and the pipeline runs again from the start.
- **Saved passwords for waiting documents (S-34.5):**
  - Saving or replacing a password in Settings (`POST`/`PUT /passwords`, not "ask every time")
    queues every one of the user's `password_needed` documents that has a file again
    (`app.passwords.requeue`; rows locked with `SKIP LOCKED`, so never twice at once). Preprocess
    tries the saved passwords before any AI call: one that opens moves on, one that doesn't stops
    at `password_needed` again. Neither counts a try.
  - The prompt starts with "Use a saved password": the user's saved passwords (account or bank and
    hint, never "ask every time"), the file's bank first. Only the id is sent
    (`POST /documents/{id}/password` with `password_id`); the API tries it in memory, and one that
    doesn't open the file says so without counting a try. "Enter a new password" is the form
    above, and the only choice when nothing is saved. "Save for" offers the banks of saved
    passwords as well as those of accounts.
  - Like the rest of the documents and passwords API, none of it answers during an admin's
    view-as (§13).
- **Files:** the original stays encrypted on disk and is unlocked only in memory. The viewer shows
  a protected PDF's rendered page images, since the browser can't open the file itself.

### 9.3 Extraction and checks

- **PDF (S-25.2):**
  - each page is its own call (the type's prompt, the statement layers plus a page layer for the
    totals printed on that page, that page's image and text), `STATEMENT_PAGE_CONCURRENCY` at a
    time; a page that fails the model check gets one repair call, and a page that still fails
    is left unread (S-34.31)
  - one page failing doesn't throw away the others (S-34.23): each answer is kept as soon as it is
    read (`statement_page_reads`, keyed by a hash of the whole request), so a requeue or "Try
    again" reads only the pages that failed; the kept answers are deleted once the statement is
    saved. Pages the model refused (after the provider's retry and the fallback) put the stage
    back on the queue like a rate limit, up to `STATEMENT_REFUSED_REQUEUE_MAX` (S-34.31)
  - one unread page doesn't fail the statement (S-34.31): it is saved from the pages read, an
    unread page counts as an empty page (so page numbers stay right), and the document ends
    `needs_review` with "Page 16 couldn't be read by the AI model." and two actions: "Retry page
    16" reads only that page again (the kept answers stay until no page is unread; a page still
    refused is listed again at once), and "Continue without it" leaves it out
    (`read.pages_skipped`, "Page 16 left out.") and settles the document on its balance checks. A
    statement none of whose pages could be read still fails, naming them
  - the pages are joined in order and rows split across a page break are repaired: a row with no
    date and no amount continues the row before; a row with no date but an amount completes a row
    before it that has no amount; a page's first row equal to the previous page's last row,
    printed balance included, is dropped; a row with an amount but no date takes the previous
    row's date; a row still without an amount is dropped
  - the header is the first value any page prints; each page's printed totals are compared with
    its rows and the result (ok, mismatch, none) is kept per page in `statements.pages`
  - the statement and its transactions are saved with their AED amounts and rates; reading again
    replaces the transactions
  - a PDF can join several statements, such as a year of monthly card statements downloaded as
    one file (S-34.7). After the pages are read, a page printing a period that doesn't overlap the
    current statement's starts the next one, and a page printing no period stays with the one
    before. Each part is joined, saved (`statements.part_no` 1, 2, … in page order), named,
    classified and checked on its own, so page-break repairs never cross from one month into the
    next. The document is `needs_review` when any part fails a check; its note counts the
    statements and names the months that don't add up, and its panel links to each month.
    Reading it again keeps the parts it finds again and deletes the others. Overlap with
    statements uploaded before (S-25.5) works per part, in page order
  - text first (S-34.24, `STATEMENT_TEXT_FIRST`, off by default): preprocessing keeps a digital
    page's markdown (`document_pages.markdown`: ruled tables as markdown tables with their
    headers, other text with each word at its column). Such a page is read from that alone, with
    no image. The answer is checked on its own (running balances from the page's brought-forward
    or opening balance, and its printed totals). A page that fails, gives nothing, or whose text
    call is refused or still fails the schema, is read again with its image, as above. Both calls
    are logged; `+text` ends the text call's prompt version. Each page records how it was read
    (`statements.pages[].read_from`: text, image or text_then_image), and the review screen says
    so. Scanned pages, photos and screenshots are always read from their image, and so is a page
    whose markdown is over 16,000 characters: its text is never cut (S-36.12). A closing tag in
    the text is escaped so it can't end the data block, and a reply cut off at the output limit
    fails the schema (both providers). `make
    eval-statements` compares the two ways on the samples
- **CSV/XLSX (S-25.4):**
  - uploaded like any file, told by content: an Excel workbook, or text whose first lines split
    into the same columns. No pages are rendered, the quality gate has nothing to grade, and
    triage makes no AI call
  - the header row's normalised names give a fingerprint. A layout saved for that fingerprint
    reads the file by code, with no AI call at all
  - otherwise one AI call (`statement_columns`) maps the columns from the first 40 rows, sent as
    text: date and posting date, description, reference, amounts (debit and credit columns, one
    signed column, or one column with a Dr/Cr marker), balance, the date format, and where the
    account number is. The mapping must read every row of the file, or one repair call is made;
    a file that still doesn't read, or isn't a statement, ends `failed` with a reason
  - the layout is saved in `column_mapping` on the resolved statement type version, one entry per
    fingerprint (so a generic type keeps every bank's layout). It holds column numbers, header
    names, formats and markers, never a value from a file. A saved layout that no longer reads a
    bank's file is mapped again and replaced
  - an "opening balance" line above the first row is the opening balance (the closing one when
    rows run newest first); with no account number in the file, the user's one active account at
    that bank of that kind is used
  - the rows then go through the same saving, checks and review as a PDF's
- **Checks:**
  - every row's running balance equals the previous balance ± the row's amount
  - opening + credits − debits = closing
  - for cards: previous balance + purchases − payments/refunds + fees/interest = total due
  - card statements without a running balance are checked through their totals: previous balance
    + the rows' charges - their credits = total due
  - a row's check starts from the printed balance before it, so one misread amount fails only its
    own row; rows printed newest first are checked from the bottom up
  - each page's printed totals are checked again against its rows (`transactions.amount_page_no`)
  - any failure ends the document `needs_review`; failing rows are flagged on the statement review
    screen (`/statements/{id}`), next to the page image. Each edit there is a
    `statement_corrections` row and runs the checks again, moving the document between
    `needs_review` and `processed` (S-25.3)
- **Overlap (S-25.5):** a transaction repeated across statements counts once.
  - statements are taken in upload order; the first to print a transaction keeps it, and a later
    statement's repeat is marked `transactions.duplicate_of_id`. It stays on its statement, so
    that statement's checks and review screen still see every printed row (tagged "Duplicate"),
    but nothing that adds up spend counts it
  - a repeat has the same account, direction and amount, shares a date (transaction or posting
    date of either), and has the same reference, or, when one has none, a description at least
    80% alike (or one cut short from the other)
  - before that, rows with the same amount, direction and running balance are the same transaction,
    however each statement words it (at most 4 days apart, 15 with equal wording; S-34.25)
  - two rows that both print a posting date must have the same one, and two that both print a
    running balance must have the same one: a toll posted on the 31st and one posted on the 1st
    are two charges, even when they share a date (S-36.4)
  - "Not a repeat" on a row marked as a repeat (`transactions.not_repeat`, S-36.4) counts it
    again; it is never marked again, though a later statement's row may repeat it
  - matching is one to one between two statements and never inside one: two equal coffees on one
    day are two transactions
  - the account is worked out again whenever one of its statements is saved, read again, has a
    row corrected or is deleted (deleting a split upload works out every account its parts used)
- **Special rows (S-25.6):** worked out per account across its statements, after the overlaps
  and whenever they are
  - instalment plans on a credit card (EMI / Easy Payment Plan; on a bank account an EMI is a
    loan payment): the original purchase is spend, and instalment
    rows are excluded. An instalment ("EPP 03/12", read by the model or from the description) is
    `txn_type` `instalment` and linked (`instalment_of_id`) to an earlier debit for instalment ×
    count (within AED 1), or for the original amount of a plan the statement lists. The credit
    that books a purchase into a plan is linked to it and excluded too. An instalment whose
    purchase isn't on any statement counts as spend, flagged, until the purchase is added. Plan
    fees and interest are never instalments
  - a charge and its reversal cancel out: a credit with reversal wording, or the same
    description, pairs one to one with a debit of the same amount up to 30 days before it
    (`reversal_of_id`). Any other credit is a refund. A charge that pays an invoice is never
    reversed: the invoice counts it, so its credit is a refund. When matching links a reversed
    charge, the links are worked out again in the same run, so a refund document for it is linked
    to that credit and the refund counts once (S-36.5)
  - foreign-currency rows keep the original amount, currency, the bank's rate and the fee printed
    with them; a fee row printed right after the purchase is also noted as its `fx_fee`, and stays
    a transaction of its own

### 9.4 Transaction enrichment

- **Merchant normalisation (S-26.1, `app.statements.merchants`):**
  - rules for POS, UPI, NEFT, IMPS, RTGS and ATM formats give the channel and the merchant text,
    taking out the bank's parts (prefixes, references, card and account numbers, IFSC codes,
    dates, bank names, payment notes), then a country code and a city off the end of a card
    payment. They also keep a UPI payee's VPA and the payment's reference (`channel_ref`)
  - the text is named from a versioned brand list with mall and area abbreviations
    (`schemas/merchants/v1/rules.json`), then the user's `merchant_aliases` cache, then one
    batched AI call (small model, only the merchant texts) whose answers are cached for that user.
    The cache is per user (S-36.7): a transfer's text is the name of someone the user paid. When the
    call fails the tidied text is kept and asked about again later (`make name-merchants`)
  - it runs after a statement is saved, and again (rules and cache, AI in the background) when a
    row's description is edited. Merchant names stay on the transaction: `merchants` (G) is for
    invoices, and a payee read from a transfer must never reach the admin's merchant view
- **Types:** purchase, refund, own_transfer, card_payment, salary, income_other, interest, fee,
  cash_withdrawal, wallet_topup, instalment, investment, sent_to_others, loan_disbursal,
  loan_payment (S-34.19).
- **Types, categories and spend status (S-26.2, `app.statements.classify`):**
  - the type: an instalment S-25.6 found stays one; then the versioned rules
    (`schemas/txn_type/v3/rules.json`: direction, account type, channel, a known merchant and
    keywords, e.g. salary, interest, the bank's fees, ATM cash, card bill payments, investments,
    loans paid into and out of a bank account);
    then one batched AI call (small model) for the rest. The model gets only the direction, the
    account type, the channel, the merchant name and the description's words without numbers. A
    row whose call failed stays untyped, so out of spend, and is asked about again by the hourly
    `statements.type_untyped` job (S-36.5); the Overview shows how many wait ("not typed yet")
  - the category: fees and interest charged → "Bank and transfer fees", cash withdrawals →
    "Cash", sent to others → "Transfers to others"; a purchase, refund, wallet top-up or
    instalment → its merchant's category (the rules, then the global `merchant_categories` cache,
    then the same AI call, "Other" when it can't tell); none for income, transfers, card payments,
    investments and loans
  - the spend status (`app.statements.spend`): spend, refund, income, or excluded with a reason
    (duplicate, reversal, instalment, own_transfer, card_payment, investment, loan), from the type and
    the links of S-25.5 and S-25.6 by §10.1. Interest is income when credited and spend when
    charged. It is worked out again whenever an account's links change; E27 settles transfers
    and card payments
  - it runs after the merchants are named, and again (rules and caches, AI in the background)
    when a row's description or direction is edited
- **Loans (S-34.19, `app.loans`):** after every classification, and after a statement is deleted
  or read again (S-36.3), the user's `loan_disbursal` and `loan_payment` rows are grouped into
  `loans` and linked to them (`app.loans.detect`): by lender and the last 4 digits of a loan number
  the description prints after a loan word (never the paying account's number, S-36.3), else by
  lender (the row's merchant, else the account's bank) and EMI (within 1%); a disbursal joins the loan whose first payment follows
  within 60 days; a final or settlement payment joins its lender's loan. A loan's start, amount
  (the disbursal), monthly payment (the most common EMI) and kind come from its rows unless the
  user changed them. It closes on a final, settlement or foreclosure payment, or when the payments
  reach the amount *and* stopped (none in the last 2 months the paying account's statements
  cover: interest makes them reach the amount early, and a statement not uploaded yet is no
  stop); payments that stop short of the amount make the Loans page (Accounts → Loans) ask. The
  user can edit, merge, close or reopen a loan. `make detect-loans` types existing rows again with
  the rules (no AI) and finds past loans. The admin never sees loans (§13)

## 10. Spend ledger: counting every dirham once

### 10.1 Rules

| Situation | Counted as |
|---|---|
| Transaction linked to an invoice | Counted once. Items and category come from the invoice; the amount is what was actually charged in AED. The difference from the invoice converted at the reference rate is a "FX and bank fees" line |
| Invoice with no transaction (cash, or statement not uploaded) | From the invoice |
| Transaction with no invoice | Statement-only spend, categorised by merchant, no item detail |
| Payment proof matched to an invoice | Not counted separately |
| Payment proof with no invoice | Spend, marked "no item details" |
| Refund, cashback, credit note | Negative, linked to the original purchase where possible |
| Transfer between the user's own accounts | Excluded. A confirmation that names the user as the recipient is `not_a_bill` too; the name is compared in code, never sent to the model (`app.documents.money_moved`). To someone else it counts, under "Transfers to others" |
| Credit card bill paid from a bank account | Excluded (the card purchases are already counted). A confirmation of it (CRED, "Payment received on your credit card") is `not_a_bill` (triage v8, S-34.26) |
| Instalment rows | Excluded (the original purchase is counted). When the purchase is on no statement, they are linked to the invoice they pay off, and the invoice counts (§10.4) |
| Salary, interest, other income | Income (user only, never shown to the admin) |
| Savings and investments | Excluded, shown separately |
| Loan received and loan payments (EMIs) | Excluded (`loan`), shown on the Loans page (S-34.19). The disbursal is never income |
| Sent to others | Spend under "Transfers to others" by default; can be switched off per payee (excluded: `payee`, S-27.3) |
| Probably sent to an own account not in the app yet | Excluded (`probable_own_transfer`) until paired or the user says "Not mine" (§10.2) |
| Cash withdrawal | Spend under "Cash" (§10.3) |
| Wallet top-up | Spend, unless the wallet is added as an account |

The `spend_ledger` view (later a materialised table) puts these rules into effect. Every dashboard
reads spend from it.

**How the ledger is built (S-29.1, migration 0062, `app.ledger`):** a `security_invoker` view, so
row-level security applies, with one row per line of spend and no rounding (readers round after
summing). Being `security_invoker`, it can't serve `app_admin` through another view, so
`admin_spending_ledger` (S-29.4, §13) is built from its stored definition: a migration that
replaces `spend_ledger` must rebuild `admin_spending_ledger` the same way (a test checks they
agree). Its kinds of line:

- `invoice`: an invoice that counts (document `processed` or `needs_review`, counting in totals,
  with an AED amount) at the reference rate, on its spend day. Payment proofs with no invoice, cash
  receipts and refunds (negative) are invoices too. Categories come from its line items.
- `fx_fee`: "FX and bank fees" of an invoice paid through `auto` or `user` links in another
  currency: the AED charged less the part of the invoice the links cover at the reference rate. A
  charge in the invoice's own currency exchanged nothing and counts at the invoice's rate (no fee),
  whatever day its row was converted on. The fee is dated on the invoice's spend day,
  under "Bank and transfer fees". It can be negative. A link covers its allocation in the
  invoice's currency: exactly (same currency, or the bank's printed foreign amount), else through
  the AED amounts; then links covering all but `MATCH_FX_TOLERANCE`'s default (4%) cover it all.
- `statement`: a transaction typed spend or refund (`spend_status`, which already leaves out
  repeats, reversals, instalments and every exclusion above) less what its paying links allocate
  to invoices, and for a credit, less what links to refund documents allocate (migration 0076).
  Debits add, credits take away. Category: the transaction's. Country: the merchant's
  as printed, else the account's.
- `cash`: unaccounted cash (§10.3), under "Cash".
- `transfer_cost`: `transfer_pairs.cost_aed`, on the debit's date, under "Bank and transfer fees".

The Overview, Insights (dining, platforms, what changed), Recurring (subscriptions) and Trips read it.
Purchases are the `invoice` and `statement` lines (the Overview's count and recent list).
Insights, subscriptions and trips count an invoice at what was charged for it (its fee added).
Statement-only merchants are their printed names, joined to an invoice merchant of the same name
when there is exactly one. Subscriptions also find rent, school fees or a gym from statement rows
(by pattern, or by the "Subscriptions" category); a statement row has no products, so recurring
products (S-19.2) stay invoice-only. Trip grouping takes statement rows that add to spend
(`trip_items.txn_id`): local by the printed merchant country or foreign currency, a ride under
"Fuel and transport", a meal in a dining category, never one under "Subscriptions" or
"Utilities and telecom". Tax paid stays invoice-only. An admin's "view as" reads the same lines
from `admin_spending_ledger` (S-29.4, §13), with the payment type only.

### 10.2 Transfers between own accounts

| Signal | Same currency | Cross-currency (e.g., AED → INR) |
|---|---|---|
| Accounts | Debit in one registered account, credit in another | Same |
| Amount | Exact | INR received ≈ AED sent × reference rate, within a tolerance (default 4%) |
| Timing | Same or next day | Within 3 working days |
| Description | Own-transfer wording, the user's name, the other account's last digits | "Inward remittance", the exchange house or remittance app, the user's name |

- **Transfer cost:** the gap between what was sent and what arrived (at the reference rate), plus
  any fee, becomes spend under "Bank and transfer fees".
- **Exchange houses:** a card payment or cash withdrawal to an exchange house is matched to the
  inward remittance in the user's Indian account. The money moved isn't spend, and a cash
  withdrawal used this way doesn't go into the cash pool.
- **Waiting for the other side:** a debit that looks like an own transfer but has no counterpart
  yet becomes `probable_own_transfer` (excluded, flagged). When the other account's statement
  arrives, the pair is matched automatically.
- **Other account not yet added:** the prompt is "Looks like a transfer to your own account
  (HDFC ••7788). Add it?". Yes adds the account. "Not mine" makes it `sent_to_others`.
- **Card bill payments:** a bank debit is matched to the "payment received" line on the card
  statement, and both are excluded.
- **How a same-currency pair is chosen (S-27.1):** the debit is in a bank account, the credit in
  another of the user's accounts (a bank account: `own_transfer`; a credit card: `card_payment`).
  Amount and date alone are never enough: at least one signal must hold, worth points: the other
  account's last digits in a description (4), the user's name, two words of their display name, a
  card member or account holder name (2), and each side worded as a transfer or card payment (1).
  A debit already typed as a purchase needs a signal on its own side too (S-36.5): with the signal
  only on the credit (a card's "payment received"), it stays a purchase and the user is asked
  "Did this pay your card?" (`card_payment_questions`). Yes pairs the two; no keeps the purchase
  and never asks again. The Overview counts open questions ("may be card payments").
  Candidates are taken by score; among equals the earliest debit takes its closest free credit.
  Duplicates, reversals, instalments and rows typed as income, interest, fees, cash, investments
  or wallet top-ups never pair. Both sides get the pair's type (`txn_type_source` = `pair`) and
  are excluded. The pairs are worked out again from scratch whenever types or an account's rows
  change; a row that loses its pair is typed again (rules, then the AI).
- **How a cross-currency pair is chosen (S-27.2):** from the rows no same-currency pair took. The
  debit is in a bank account, or on a card only at an exchange house or a remittance app; the
  credit is in another bank account in another currency. The credit must be the debit at the
  reference rate of the debit's date within `TRANSFER_FX_TOLERANCE` (4%) either way, dated the
  same day or up to `TRANSFER_FX_MAX_WORKING_DAYS` (3) working days later (Monday to Friday,
  holidays not counted). A signal is still needed: the ones above, or either side naming an inward
  remittance, an exchange house or a remittance app (2 points; `schemas/transfers/v1/`). A debit
  that names an exchange house, or a cash withdrawal, makes an `exchange_house` pair; a cash
  withdrawal pairs only with a credit that names an exchange house. Among equals the closer amount
  wins. Both sides become `own_transfer`. No reference rate, no pair. `cost_aed` = the debit in
  AED − the credit in AED (both at the reference rate), never below zero; the spend ledger counts
  it under "Bank and transfer fees". A fee the bank prints as its own row is already a fee row,
  so it isn't added to `cost_aed`.
- **Probable own transfers and payees (S-27.3):** after pairing, a debit in a bank account that no
  pair took is a probable own transfer when the rules or the AI typed it `own_transfer`, or typed
  it `sent_to_others` and its description names the user. It gets a row in `transfer_prompts` and
  is excluded (`probable_own_transfer`); the user is notified once per statement, and the
  statement page lists it under "Transfers to check". The prompt names the other account as the
  description does: the last 4 after a mask or after "A/C" or "TO" (never the row's own account),
  and the bank by name, short name or IFSC code (the user's banks first, then a list of UAE and
  Indian banks). When the user already has that account, the row just waits for its statement.
  "Yes" adds a savings account at that bank, in its country's currency (editable in Settings);
  "Which account?" (S-34.8) lists the user's active accounts other than the
  statement's own (the named bank's first) and "A new account…", which opens the add-account form
  in the prompt; the answer is kept (`status` added, `account_id`) and the row waits for that
  account's statement, as after "Yes". A waiting prompt can be changed. "Not mine" types the row
  `sent_to_others` from the user (`txn_type_source` `user`: never typed again, never paired),
  counts it under "Transfers to others", and adds its payee (a friend who counts) when the row
  names one. A payee's pattern finds rows by VPA, or by its words in the merchant or description;
  one marked as not counting leaves their transfers out (`payee`). The prompts are worked out
  again after every pairing, so a pair found later removes the prompt.

### 10.3 Cash

- **Withdrawals** count as spend under "Cash", tracked separately per currency (AED cash, INR
  cash).
- **Cash receipts:** invoices with `payment_method = cash`, unless a charge is linked to them or the
  user picked the account that paid (migration 0088), draw down that month's cash pool in the
  same currency. Example: withdrawing AED 500 and uploading a AED 120 cash restaurant receipt shows
  as Restaurants 120 plus Cash (unaccounted) 380, so the total stays 500.
- **More receipts than cash:** the pool never goes below zero. The extra counts as normal invoice
  spend.
- **How the pool is worked out (S-27.4, `app.statements.cash`):** the pool of a calendar month
  and currency is that month's withdrawals that count as spend, in the cash's currency (the
  foreign currency when the bank printed one, otherwise the row's), so a withdrawal taken to an
  exchange house (an own transfer, §10.2) never joins it. Cash receipts are the invoices with
  `payment_method = cash` that count in totals, in the same currency, by their spend day.
  Unaccounted = the pool less the receipts, between zero and the pool. In AED it is the month's
  withdrawals in AED × unaccounted ÷ withdrawn, spread over the withdrawals in proportion, so each
  keeps its day and its account's country. The spend ledger's `cash` lines (S-29.1) carry it: the
  Overview shows it in every total and trend, as a top-level "Cash (unaccounted)" category, and
  per country. An admin's "view as" counts it too, through `admin_spending_ledger` (S-29.4).
- **Wallet top-ups (S-27.4):** spend, unless the wallet is one of the user's active accounts (type
  `wallet`): a top-up whose merchant or description names its provider or nickname as whole
  words, or that sits in the wallet's own statement, is excluded as `own_transfer` (its type stays
  `wallet_topup`). Adding, editing or archiving a wallet account works the top-ups out again.

### 10.4 Matching invoices and transactions

- **Signals:**
  - amount: exact for the same currency, with an FX tolerance otherwise
  - date: the transaction usually comes 0–5 days after the invoice
  - merchant similarity, using aliases
  - card last 4 printed on the invoice
- **Score:**
  - ≥ 0.9 and unique: linked automatically
  - 0.6–0.9: shown as a suggestion
  - lower: not linked
  - users can always link or unlink by hand
- **Many-to-many:** links carry an allocated amount, so one charge can cover several invoices
  (split shipments) and one invoice can be paid several ways (gift card + card).
- **Instalments (S-34.26, `app.matching.instalments`):** a plan whose purchase is on no statement
  (one account, amount and count) is linked to the invoice of the same currency whose total is the
  instalment × the count (within 1.00), when the merchant or the card agrees and nothing else fits;
  otherwise its first instalment is suggested, and accepting it links the rest. A charge that pays
  the invoice comes first.
- **Results:** invoices and their line items show "Paid with <nickname> ••last4 on <date>".
  Payment proofs are linked to transactions the same way.
- **Paid with, set by hand (S-34.9):** while no row is linked, the invoice's payments panel lets
  the user pick the card or account that paid it (`invoices.paid_account_id`,
  `PUT /invoices/{id}/paid-with`). Matching then looks only in that account (a cash receipt with
  one takes part too), and "Paid from" counts what the links don't cover under that account
  instead of "Not linked to an account". The admin sees only its payment type.
- **How a link is chosen (S-28.1, `app.matching`):** the invoices that count, with a date, a
  currency and a total, whose documents are finished, are matched. Cash receipts are left out,
  and so is a payment proof linked to its invoice (S-18.2): the invoice carries the link. A refund
  document is matched apart, at its size, against credits that count as a refund, and only a
  certain pair is linked (`auto`, never suggested): then the refund counts once, through the
  document. Its payments panel reads "Refunded to" (on the credit, "Refund for"). The
  transactions are debits that count as spend (a purchase, a fee, a wallet top-up, sent to
  others) or aren't typed yet. A transaction is a candidate when:
  - it is dated (transaction or posting date) 0 to `MATCH_MAX_DAYS` (5) days after the invoice;
  - its amount is the invoice's exactly, in the invoice's currency or as the foreign amount the
    bank printed; otherwise the AED amounts are within `MATCH_FX_TOLERANCE` (4%);
  - a card last 4 printed on the invoice isn't another card's, and the transaction isn't in
    another account than the one the user said paid it ("Paid with", S-34.9). Such a pair also
    earns the card bonus.

  The score is amount 0.45 (in full when exact or within half the FX tolerance, down to half at
  its edge), date 0.20 (in full at 0–1 days, 0.4 of it at 5), merchant 0.35 (the invoice
  merchant's name, aliases and platform against the transaction's merchant and description:
  every word found, banks' shortened words included, or close by rapidfuzz), plus 0.10 when the
  invoice's card last 4 is the account's. From `MATCH_AUTO_SCORE` (0.9), and only when it is the
  only such pair of both its invoice and its transaction, the pair is linked; from
  `MATCH_SUGGEST_SCORE` (0.6) it is suggested, unless either side is linked. A bill paid late is
  a candidate too: a charge after `MATCH_MAX_DAYS` but within `MATCH_SUGGEST_MAX_DAYS` (45) of
  exactly the invoice's amount (in its currency) that names its merchant in full. It scores 0.80
  (0.90 with the card) and is only ever suggested. Until the user accepts or rejects it, both
  count, and the Overview shows "N may be counted twice", linking to the transactions with a
  suggested invoice. The links are worked out again from scratch when a document finishes, an
  invoice is edited (amount, date, currency, merchant, payment method or card) or deleted, and
  after every transfer pairing (a statement saved, edited or deleted, an account changed); only
  the engine's own rows change, so running it again changes nothing. The demo seeds a card statement for the last full month
  (`app.demo_statements`); `make match-report` shows how its card-paid invoices matched.
- **By hand (S-28.2, `app.matching.manual`):** on the invoice detail ("Paid with") and under a
  statement's debit row, the user accepts or rejects suggestions, links by hand (a search of the
  other side: near the item's date without text, else any date by merchant, description, invoice
  or order number, or amount) and unlinks. A link's `allocated_amount` is in the transaction's
  currency; the paying links (`auto` and `user`) of a transaction add up to at most its amount,
  and those of an invoice to at most its total (turned into the invoice's currency: exactly in the
  same currency or by the bank's printed foreign amount, else through the AED amounts within
  `MATCH_FX_TOLERANCE`; unchecked when a rate is missing). A new link takes what is left on the
  smaller side (within the FX tolerance the whole charge). The user's links are `user`: linking by
  hand also makes the engine's `auto` links of either side `user`, so they stay. Rejecting or
  unlinking keeps the pair as `rejected`: it pays nothing and is never suggested again, but can be
  linked by hand. The engine runs after each change and leaves out the invoices and transactions
  of `user` links and every `rejected` pair. Not open during "view as" (§13).
- **Paid with (S-28.3, `app.matching.paid_with`):** the invoice detail (once, above its line
  items, which were all paid the same way), the Assets list and an asset's detail name each paying
  link's (`auto` and `user`) account, its nickname with the last 4 (else bank, type and last 4),
  and the transaction's date, oldest first: "Paid with Travel card ••4821 on 3 Nov 2026 and
  Salary ••1234 on 4 Nov 2026". Suggestions show nothing. During "view as" the invoice shows only
  the payment type (§13).
- **Nudge (S-28.3, `app.matching.nudge`):** a large electronics or appliance transaction with no
  invoice prompts the user to upload the invoice so the warranty is tracked: "AED 3,499 at
  Sharaf DG has no invoice. Upload it so the warranty is tracked?" (AED first, the original
  currency next to it). It is a debit counting as spend (not a duplicate, instalment or reversal)
  whose category is under Electronics or Appliances, worth at least `NUDGE_MIN_AED` (default 500)
  in AED, made 7 to 90 days ago (so a year of statements uploaded at once doesn't flood the user),
  with no invoice linked or suggested. The daily reminder job (`assets.send_reminders`) sends it
  once per transaction (`reminders_sent` key `missing_invoice:<transaction id>`), linking to the
  upload page; the user turns it off in Settings (`users.notify_missing_invoice`).

## 11. Analysis

- **Purchase type** (per line item):
  - durable (one-time): category default + a price threshold
  - consumable (recurring): confirmed by history, i.e. the same product bought on 3+ days in the
    last 6 months, at any intervals (S-34.16; worked out after each document and nightly)
  - dining, service, travel, fee
  - every line of a travel booking (kind `flight_ticket` or `hotel_booking`, or read under the
    `travel` category) is travel, whatever its category, unless the user chose that line's
    category (S-22.1)
- **Products:** raw names are normalised to products (aliases, rapidfuzz, then a batched AI call)
  and cached so each raw name is classified once. A near-identical name is merged without the AI
  only when the words that differ are spelling: a differing word with a digit ("s23"/"s24",
  "size 4"/"size 5") or an opposite ("salted"/"unsalted", "with"/"without") is asked of the AI.
  `make split-products` undoes such merges saved before this rule. Keys compare word stems, so
  singular and plural ("Tomato", "Tomatoes") are one product; a weight range ("9-14 kg") is a
  variant, never the pack size (S-34.16).
- **Warranties:**
  - the warranty stated on the invoice, plus extended warranties bought as separate lines
    (linked to their item)
  - otherwise a category default (`WARRANTY_DEFAULT_MONTHS`, for durable items only)
  - the source is always labelled: invoice / default / user
  - serial or IMEI, return window, warranty card photos
  - reminder 30 days before expiry and before the return window closes
- **Recurring:**
  - (S-34.16) headline numbers for the items bought often: spent this month, average per complete
    month, and share of all spending over the last 6 months; their spend and quantity per
    category and sub-category per month, filterable by category; every product bought on 3+
    days in 6 months with times bought, quantity, total spent, average price and last bought,
    and "every N days" and "next due" when the gaps are steady
  - unit-price trends (per litre, kg or piece), one point per invoice over 12 months: the line's
    share of the invoice's AED amount divided by `qty x pack size` (else `qty` in the line's own
    unit, else pieces); lines in another unit than the product's are left out
  - the same product's price in different stores: over the last 90 days, AED paid divided by the
    quantity bought there, cheapest first
  - subscriptions with renewal dates (S-21.3), worked out on read: bills of kind or category
    `subscription`, lines mostly in "Subscriptions", or a merchant charging a steady amount monthly
    (last 3 charges) or yearly (last 2), utilities excluded; next renewal is the printed date, else
    last charge plus one period; ended after a grace period without a charge; a monthly-equivalent
    total of the running ones
  - contracts (S-21.4): a processed contract joins its provider's merchant. That merchant's
    subscription shows "Contract until <end of the minimum term>"; a merchant whose bills alone
    wouldn't make a subscription (utility and telecom bills) is shown because of the contract, but
    left out of the monthly total; a running contract with no bills is its own row ("No bills
    yet"), also left out. So uploading a contract never changes a total. The end of the term is the
    printed date, else start plus the term. Reminders: 30 days before the term ends, and a week
    before the notice deadline (end minus notice period) of a contract that renews on its own
- **Travel:**
  - PNR or booking reference links a booking site's invoice and the airline ticket (S-22.2,
    `app.documents.bookings`). Travel layer v2 reads the booking site's own ID
    (`booking_reference`) apart from the airline PNRs and hotel confirmation numbers it prints
    (`supplier_references`, each segment's `pnr`); all of them, normalised, are
    `invoices.booking_refs`. Documents sharing one, directly or through another, are one booking.
    The one with the fuller breakdown (lines, plus subtotal, tax total, base fare, taxes and fees,
    tax breakdown and add-ons) counts; on a tie the earliest uploaded. The others stop counting
    and point at it. Decided again whenever a document of the booking finishes or is deleted
  - refunds (kind `refund`: travel refunds and shop credit notes) are stored negative: an amount
    printed positive has every amount of the invoice and its lines negated, so the validators'
    sums hold and every total goes down. Lines already negative under a positive total keep their
    sign, and a line's unit price and tax follow its total (S-34.34). A refund keeps counting and links to the purchase it
    refunds: same booking reference, else same order number (the booking's counting document
    stands for the others); of several, the one whose number it prints as the original invoice
    (from its text layer, S-34.34), then the latest on or before the refund date. It is never an
    order's real invoice (S-18.1), a payment proof's target (S-18.2), or a near-duplicate of a
    purchase (S-17.4); its lines get no warranty and are never assets. On the Overview it is
    shared out over its negative lines, so it reduces the categories it refunds
  - trips (S-22.3, `app.trips`): the travel bookings that count (of a booking's documents, the one
    that counts) are anchors. A ticket's segments give its dates (first departure to last arrival)
    and destination (where the longest stay between legs begins; airport codes become cities
    through `app/trips/airports.json`); a hotel gives check-in to check-out and its city, which
    names the trip. Anchors whose dates overlap or are a day apart are one trip. Spend dated inside
    a trip joins it: abroad, anything in the destination country, in another currency than the home
    currency (from the user's home country, else the country of most of their invoices), or a ride
    or meal outside the home country; on a domestic trip, rides and meals only. Subscriptions,
    utility bills and online orders never join. A refund follows the purchase it refunds. Each item has a part of the split: flights, hotel or local. The total is
    worked out on read, as the Overview counts spend. Grouping runs when a document finishes or is
    deleted, and nightly (`trips.group`, `make group-trips`). The user's edits stay: a rename keeps
    its name, items the user added, moved or took out are never moved again, and a merged or split
    trip keeps its dates and loses nothing (new spend inside its dates still joins). Bank
    transactions join from M6. The admin sees trips (`admin_spending_trips`,
    `admin_spending_trip_items`), never the items a user took out
- **Travel: every flight** (S-34.20, `app.flights`): one `flights` row per flight segment, from
  the segments of `flight_ticket` invoices (the travel bookings that are processed or need review,
  not refunds) and of `travel_record` documents (§4.3), or added by hand. A ticket's passengers are
  on every segment; its price is the invoice's total shared evenly over its flights, only from
  the invoice that counts in totals. The same flight number on the same day (else the same route
  on the same day) is one flight when the booking references meet or one side has none, so a
  ticket and its boarding pass are one row; the row links every document it came from
  (`flight_documents`). The airline is the printed name, else the flight number's code
  (`app/flights/airlines.json`). Sync works out the whole list again when a document finishes or is
  deleted, and nightly with the trips (`make sync-flights`); rows the user added or changed keep
  their details, and rows they removed stay hidden. The Travel page (`GET /flights`) lists flights
  newest first by year, with totals (flights, countries, airlines, kilometres flown along the
  great circle between the airports, from `app/trips/airports.json`, OurAirports data) and filters
  by year, traveller (names read as "First Last", without titles), airline and country. A flight
  is never spend: its ticket is. Flights are the user's own data: no `admin_spending_*` view, and
  the API refuses "view as" (§13)
  Inside one booking (S-34.28): a flight printed without its number joins the numbered one of that
  day and route; of two flights from, or into, the same airport on one day for the same travellers,
  the one in the latest email stays (only emails are compared, by when they were sent); and a whole
  journey without a number goes when the booking's legs cover it. The flight that stays takes the
  other's documents, travellers and price. Travellers are compared by `app.flights.people`: titles,
  capitals, spaces, name order and usual spelling variants (dh/d, sh/s, ee/i, double letters) don't
  make a new person, "one letter apart" does; the most used spelling is shown.
- **Travel: trains, buses and cabs** (S-34.35): the same `flights` rows with another `mode`
  (`flight`, `train`, `bus`, `cab`), so Travel lists every way the user travelled. Each leg of a
  travel booking whose `booking_type` is `train` or `bus`, and each such leg of a travel record, is
  a journey with the booking's passengers and its share of the price; the same mode, day and route
  is one journey when the references meet or one side has none. The rules inside one booking
  (S-34.28) stay flights-only. A cab ride is one journey for each receipt (each ride, when a
  receipt lists several), never joined to another: a booking read as `cab`, or any invoice whose
  merchant is a ride app (`app/flights/ride_apps.json`; not its food arm, nor an invoice read as a
  restaurant's or grocer's), so rides read before this story are listed without an AI call, with
  no place until read again. Places: a flight's are airports; a train's or bus's station code or
  printed place is read by `app.trips.places` (`places.json`: GeoNames cities of 15,000 people or
  more, CC BY 4.0, and DataMeet's Indian railway station codes, CC0; built by
  `infra/scripts/build_places.py`), choosing between cities of one name by the invoice's country;
  the distance is the straight line between the two cities. A cab ride is placed in its `city`,
  else only in its receipt's country, and adds no distance; its pickup and drop-off are shown as
  printed and never looked up, so no address leaves the app. `GET /flights` takes `mode`, and
  gives each journey's `mode`, the count by mode and the modes to choose from; airlines are
  counted over flights only. The Travel page shows a mode icon on each row, a "How" filter once
  there is more than flights, and "Add journey" with the mode. As with a flight, a journey is
  never spend: its ticket or receipt is.
- **Travel: spend, and each traveller's share** (S-34.36): a journey's price is split evenly
  between its travellers, the last one taking the rounding cent, so the shares always add up to
  the price (`app.flights.service.split`); nothing is stored, the split is worked out on each
  read. `GET /flights` totals give the spend in AED over the filtered list (`spend_aed`), how
  many of its journeys have a price (`priced`) and each traveller's journeys and share
  (`by_person`, most spend first; journeys with nobody named come last under no name, shown as
  "Not known"). With the `person` filter each journey carries that traveller's share
  (`share_amount`, `share_aed`) and the spend is the sum of their shares. The Travel page shows a
  "Spend" total, a "By traveller" breakdown (a click on a name filters by that traveller), and
  with a traveller picked every price as their share, next to the journey's price.
- **Travel: map view** (S-34.37): a List / Map toggle (`?view=map` in the page URL) swaps the
  list for a map of the same filtered `GET /flights` answer, so every filter changes it. The map
  is drawn in the app as SVG from outlines bundled with it (Natural Earth 1:50m through the
  `world-atlas` package, projected with `d3-geo`): there are no map tiles, nothing is fetched and
  no place leaves the app. Each place the app knows carries `lat` and `lon` in the API (an
  airport, a station's city, a city, a cab ride's city; never a cab's pickup or drop-off).
  `web/lib/travel-map.ts` adds the journeys up: one line for each pair of places and mode,
  whichever way it was travelled (thicker the more journeys; blue and solid for flights, orange
  and dashed for trains, aqua and dotted for buses), a dot for each place, one bubble for each
  city's cab rides, and the countries visited a shade darker (`web/lib/country-ids.json` maps
  the outlines' ISO numbers to two-letter codes; `infra/scripts/build_country_ids.py` builds it).
  The world is projected once (Mercator); zoom and pan are a transform on top, which fits
  whatever is drawn and moves there over 0.7 s when the filters change (at once with reduced
  motion). Drag, pinch, Ctrl + scroll or the buttons move it. Hover, focus or a tap on a line,
  dot or bubble shows a card with its journeys, travellers and spend (a traveller's share when
  one is picked). Journeys with a place the app doesn't know are counted under the map. The map
  and its outlines load only when the Map view is opened.
- **Deleting documents** (S-34.28): a bulk delete, and disconnecting a Gmail account with its
  documents, is one commit that works out transfers, links, trips and flights once at the end. One
  pass per document would outlast the web proxy's 30 s limit.
- **Dining and merchants** (S-23.1, `app.insights`), counted as the Overview counts spend, over a
  date range:
  - dining is an invoice of category `restaurant`, or one whose lines are mostly dining
    (`purchase_nature = dining`, by line total); trips use the same rule for meals. It counts in
    full. A visit is one with a positive amount (a refund lowers spend, isn't a visit); the average
    bill is spend over visits. Tips and service charges are a restaurant bill's printed `tip` and
    `service_charge`, at the invoice's rate; monthly figures per calendar month
  - top merchants: the 10 known merchants with the most spend, with purchases, average and last
    visit
  - platforms: merchants naming a `platform`, grouped (case ignored) by platform and the invoice's
    country, with the printed amount when a country's invoices share one currency. The admin sees
    them through `admin_spending_merchants.platform` and the restaurant-only `restaurant_tip` and
    `restaurant_service_charge` of `admin_spending_invoices`
- **Tax paid** (S-23.2, `app.insights.tax`), over a date range, on the invoices the Overview
  counts: an invoice's tax is its printed `tax_total`, else the sum of its printed GST parts
  (`extras.type_fields`: `cgst`, `sgst`, `igst`, `cess`). The parts are kept apart; the rest is
  "GST, not split" (IN), VAT (AE) or tax (other countries), so the kinds always add up to the
  tax. A refund's parts take the sign of its `tax_total`. Grouped by country and currency, then
  by calendar month, as printed and in AED at the invoice's rate; also a CSV export. The admin
  sees the parts through `admin_spending_invoices.gst_*` (migration 0045), never GSTINs or other
  type fields
- **What changed** (S-34.17, `app.insights.changes`): the Insights tab is a one-screen report of
  what changed and why; the Overview owns how much and where, Recurring owns repeat purchases,
  and no panel repeats another page's. A range (default the last 12 months) is compared with the
  period of the same number of days just before it, both counted exactly as the Overview counts
  spend (no filters): spend, purchases, the average purchase and dining's share (percent change,
  points for the share); spend per top-level category now and before (Cash (unaccounted)
  included); and spend per ISO weekday and part of the month (days 1-7, 8-14, 15-21, 22 to the
  end). A category or heatmap cell opens what is behind it (§12, S-34.9; a cell is
  `behind=when:<weekday>:<part>`). The tax tables and their CSV moved to their own page
  (`/insights/tax`); Insights shows each country's total by kind

## 12. Dashboard tabs

| Tab | Contents | Admin view |
|---|---|---|
| Overview | Spend this month and year to date (AED), trend, by category / merchant / country, paid-from breakdown (user only), alerts; filters to leave out transfers, accounts, categories and merchants (S-34.4) | Yes (without paid-from details, and only the category and merchant filters) |
| Invoices | List with stopped documents, filters, select and delete or approve several, detail with viewer, editing, review queue | Yes, read-only (invoices only) |
| Upload and queue | Upload, phone scan, batches, rejected files with reasons | No |
| Assets and warranties | Durables, warranty status, invoice download, paid with | Yes (payment type only) |
| Recurring spend | Consumables, price trends, store comparison, subscriptions | Yes |
| Insights | One screen of what changed: headline changes, change by category, a weekday heatmap, dining, platforms, tax paid in short (tables on their own page), trips | Yes |
| Accounts (menu name since S-35.8; was "Accounts and statements") | Accounts, balances, income vs spend, due dates, fees, coverage, transactions | **No** |
| Email (Gmail) | Connected accounts, review screen, sync status | No |
| Invoice types (admin) | Registry, versions, test on sample, proposals | Admin only |
| Admin | Users, stats, view as user, audit log, AI cost | Admin only |
| Settings | Profile, display currency, accounts and cards, passwords, payees, warranty defaults, notifications, export | Own only |

**The user's today (S-36.10, `app.clock`):** "This month", the default 12-month range and a card's
"Due in N days" count from the calendar day where the user is, not UTC's. The web app sends the
browser's IANA time zone in `X-Time-Zone` on every API call; a missing or unknown zone means
`Asia/Dubai`. So at 01:00 in Dubai on the 1st, "This month" is already the new month.

**Staying live (S-36.10):** the live status stream (`GET /events`) reopens after any error, waiting
1 s, 2 s, 4 s… up to 30 s (at once when the device comes back online), and the page reloads what it
missed. An upload answered 429 is sent again after the server's `Retry-After`. Starting or ending
"view as" reloads the app's other open tabs (a `BroadcastChannel`). pdf.js loads its WebAssembly
decoders, character maps, standard fonts and colour profiles from `/pdfjs/<version>/` (copied from
`pdfjs-dist` by `web/scripts/copy-pdfjs-assets.mjs`); when it can't decode part of a page, the
viewer shows the page image the pipeline rendered instead.

**Overview filters (S-34.4, `app.overview.filters`):** besides the date range and country, the
Overview can leave out:

- **transfers**: rows typed `sent_to_others` or `wallet_topup`, and the cost of transfers between
  own accounts (`transfer_cost`). Own transfers and card bill payments never count anyway (§10.1).
- **accounts and cards**: the "Paid from" keys (an account, `cash`, `unlinked`). A statement, cash
  or transfer-cost line goes with its transaction's account. An invoice and its FX fee keep the part
  the other payers paid, as "Paid from" splits them (`app.accounts.attribution`).
- **categories**: a category goes with its sub-categories. `none` is uncategorised and `cash` is
  "Cash (unaccounted)". An invoice keeps its lines in the other categories (it is shared out over
  its lines as the category chart does).
- **merchants**: an invoice merchant (by id), or a statement-only name. A statement row printing a
  left-out merchant's name (case aside) goes too.

Each filter lists what is left out (`exclude_*` on `GET /overview` and `GET /accounts/paid-from`;
`no-*` in the page's URL), so a new account or category counts until it's left out. The filters
live only in the URL, so a filtered view survives a reload and can be bookmarked. Nothing is
stored. They are applied in the database (`split_lines`: the ledger with each invoice split over
its line items). The only part worked out in Python is an invoice's split between payers, which is
the same code as "Paid from", so the two always agree. Every figure follows the filters: the
cards, trend, breakdowns, recent purchases, "Paid from" and the alerts. The alerts don't follow the
country (as before), and a near-duplicate in "view as" isn't filtered, because the documents view
has no invoice. `GET /overview/options` lists what can be left out: categories, merchants with
spend in the range, and the user's accounts. Insights and Recurring don't follow the filters
(backlog).

**What is behind a row (S-34.9, `app.overview.behind`):** every row of Categories, Top
merchants, By country and "Paid from" opens what its amount adds up, in the same range, country
and filters: `GET /invoices?behind=<kind>:<value>` lists the invoices and
`GET /transactions?behind=…` the bank and card rows (statement, cash and transfer-cost lines).
Selectors: `category:<id>` (with its sub-categories), `category:<id>:own` (a drilled-into
category's own line), `category:none`, `category:cash`, `merchant:<id>`, `merchant:name:<printed
name>`, `merchant:unknown`, `country:<CC>`, `country:unknown`, `account:<id>|cash|unlinked` (the
user only), and `when:<weekday>:<part>` (an Insights heatmap cell, S-34.17). The lists are read from the same `split_lines` the Overview sums and grouped by the
same rules, so a row lists exactly what it counts; each row also carries `invoices` and
`bank_rows` counts. A row with invoices opens the Invoices tab (with "Also N bank and card rows ·
View in Transactions" when mixed), a row of bank rows only opens Transactions, and the rows of
what is missing (unknown merchant, uncategorised, unknown country, not linked to an account) show
"N to fix". The list shows the row as a chip that clears it. An undated invoice is listed by its
upload day, as the Overview counts it.

**Export (S-33.4, `app.export`, `GET /export.xlsx` and `GET /export.zip`):** the user's data as an
Excel workbook, one sheet each, or the same sheets as CSV files in a ZIP (UTF-8 with a byte order
mark). Sheets: Summary (AED spend and purchases per calendar month from the spend ledger, the
Overview's sums), Invoices, Line items, Transactions, Spend ledger, Warranties and Trips (the
Insights totals). Amounts are numbers with two decimals, dates are dates. Accounts show as their
name and last 4 digits; digit runs of 12 or more and IBANs in a statement row's description,
merchant or reference are cut to their last 4. Text is always stored as text, and a CSV field
starting with `=`, `+`, `-` or `@` gets a leading `'`, so nothing from a document runs as a formula.
During "view as" the same endpoints export the viewed user's spending only, from the admin views:
Summary, Invoices, Line items, Spend ledger (with payment type) and Trips; each such export is
written to the audit log (`export.spending`).

**Accounts and statements (S-29.2, `app.accounts.summary`, `GET /accounts/summary`):**

- **Who paid:** every spend-ledger line is given to who paid it:
  - statement, cash and transfer-cost lines go to their transaction's account
  - an invoice and its FX fee are split over its paying links' accounts, in proportion to what
    each charge paid
  - what the links don't cover goes to "Cash" (`payment_method = cash`), else to "Not linked to
    an account"
  - The Overview's "Paid from" (`GET /accounts/paid-from`, same filters) is this split, so it
    adds up to the Overview's spend. An account's spend is its slice.
- **Per active account, in a date range** (the last 12 months by default):
  - spend, and spend and income per month (income: credits with `spend_status` income)
  - the balance trend, for accounts that aren't credit cards: each month's last printed balance
    (a row's `balance_after` in printed order, or a statement's closing balance on its last
    day); months with nothing printed are left out
  - bank fees: fee rows, less a purchase's FX fee row
  - interest charged
  - FX fees: printed `fx_fee` on purchases, plus the ledger's `fx_fee` lines the account paid
  - money moved to and from the user's other accounts (`transfer_pairs`), with its cost
  - for a credit card, the latest statement's due date, total and minimum due and credit limit;
    it is paid when card payment credits since the statement date reach the total due
- **Card due reminder** (`app.accounts.reminders`, in the daily job):
  - sent from 3 days before the due date until that day, unless the card is paid
  - once per statement and due date (`reminders_sent` key `card_due:<statement id>:<due date>`)
  - it links to `/accounts?account=<id>`, which opens that card
  - the user turns it off with `users.notify_card_due`
- **Admin:** none of these answers during "view as" (§13).

**Transactions (S-29.3, `app.statements.reclassify`, `/transactions`, page
`/accounts/transactions`):**

- **List:** the user's statement rows, newest first, filtered by account, date, category, spend
  status and match status, and searched by merchant, description or exact amount. Match status,
  in this order: `excluded` (left out of spend), `linked` (an `auto` or `user` link pays an
  invoice), `suggested`, `statement_only` (spend or a refund no invoice explains); none for income
  or rows not typed yet.
- **Detail:** the raw description and what was read from it, the invoices it pays or is suggested
  for, its transfer pair, its card payment question (S-36.5, answered with
  `POST /transactions/{id}/card-payment`), its payee and the merchant rule that covers it. The
  list's `waiting` filter shows the rows the Overview says are waiting: `card_payment` or `type`.
- **Reclassify** (`PUT /transactions/{id}`): the user picks the type (every type but an
  instalment; the spend status follows §10.1) and, for a type that may add to spend, a category.
  Both become the user's (`txn_type_source` and `transactions.category_source` `user`): classifying
  again keeps them and the row never pairs. The row's status and the user's pairs are worked out
  again at once, so the ledger and every dashboard show it straight away; a row that leaves a
  pair is typed again by the rules.
- **"Always treat … as…"** (`POST /transactions/{id}/rule`): for a merchant, creates or updates
  the user's `merchant_rules` row (type and/or category, by the merchant's normalised name) and
  gives it to all their rows of that merchant (an instalment keeps its type, S-36.5: its purchase
  already counts the whole amount); `classify_rows` reads the user's rules before the
  shared rules, cache and AI. For money sent to others, creates or updates the payee (kind,
  counts as spend).
- **One change at a time:** classifying and pairing rewrite many of the user's rows, so they and
  every reclassify take a per-user advisory lock (`lock_transactions`) first; two at once
  deadlocked.
- **Admin:** never during "view as" (§13).

**Back and coming back (S-34.10, `web/lib/origin.ts`):**

- **Where Back goes:** a link into a detail page (statement, invoice, trip, product, contract,
  transaction, asset, invoice type, review queue) carries the page it was on, path and query, as
  `from`. Back returns there and is named by it ("Back to upload", "Back to statement"); links
  chain, so invoice → statement → upload goes back step by step. Without `from` (a notification,
  an email, a new tab) Back goes to the page's home tab. Only `/`-rooted paths of the app's own
  pages are followed, capped in length; the older form (`from` = a list's bare query) still works.
- **Where it was left:** the document open in a list's side panel is in the URL (`?doc=` on Upload
  and Invoices, `?document=` on Scan), so it reopens. The scroll (and Upload's open batches) is
  kept in `sessionStorage` per URL and put back only on a return (a Back link or the browser's
  Back) once the list has loaded; a visit from the menu starts at the top. Next.js keeps a page
  left behind alive but hidden (`cacheComponents`), so each time it is shown counts as an arrival.
- **A statement that doesn't add up** opens at its first failing row, chosen, open to edit and
  in view, with its page shown; with no failing row but a failing printed total, at that check.
- **Next to fix:** an invoice opened from the Invoices list, once a save leaves it out of review,
  offers the next invoice of that list (its filters and sort, from its first pages) still in
  review, in the order the list showed; none left says so, with Back.

**Text roles (S-35.1, `web/app/globals.css`):** a line of text is styled by what it is, not by a
size and a weight picked on the spot. Most important first:

| Role | Utility | Used for |
|---|---|---|
| Page title | `page-title` | The one `h1` of a page; nothing on the page is larger |
| Section title | `section-title` | A card's or panel's `h2` (`CardTitle`, `Panel`) |
| Body | (default, `text-sm`) | Values, rows, sentences; the leading value of a row is `font-semibold` |
| Label | `field-label`, `table-head` | What names a value: field labels (`Label`), column headers, a figure's caption. Smaller and grey, never louder than the value |

In a table the columns that identify the row (merchant, amount) are in the foreground colour and
the rest are grey. A page has at most one filled button, its main action. In the sidebar the page
being shown is filled and semibold; the other tabs are grey.

**Spacing (S-35.2, `web/app/globals.css`):** every gap, padding, margin, fixed height and offset is
a multiple of 8px; 4px is only for the inside of a control (icon to text, label to field), and
icons are 12, 16, 20 or 24px. The spacing of each job has a name, used as `p-page`,
`gap-section` and so on; anything else is a step of the grid (`2`, `4`, `6`, `8` ...), never a
half step, `3`, `5` or an arbitrary length.

| Name | Size | Used for |
|---|---|---|
| `page` | 16px, 32px from a tablet up | Padding around a page (`<main>`) |
| `section` | 24px | Between the sections of a page |
| `card` | 16px | Inside a card: its padding, and between its header and content |
| `row` | 8px | Between the rows of a card or a list |
| `field` | 4px | Between a label and its field |

Buttons, inputs and selects are 32px high, and 40px on a phone (and with `size="lg"`), so a touch
target is at least 40px; there are no smaller button sizes. `web/lib/spacing-grid.test.ts` fails
on a class or a literal inline style off the grid (widths are not checked), and
`web/e2e/grid.spec.ts` measures the cards and controls of every tab.

**Type (S-35.3, `web/app/globals.css`):** four sizes for the whole app, each with a line height on
the 8px grid. They keep Tailwind's names and the rest of its scale is removed, so `text-lg`,
`text-xl` or an arbitrary size draws nothing. A line height is never set on its own (`leading-*`).

| Class | Size / line | Role |
|---|---|---|
| `text-2xl` | 24 / 32px | Page title, and headline figures (`figure`) |
| `text-base` | 16 / 24px | Section title; also what is typed into a field on a phone (iOS zooms in below 16px) |
| `text-sm` | 14 / 24px | Body: the default, set on `<body>` |
| `text-xs` | 12 / 16px | Label: field labels, column headers, chips, chart ticks |

Two weights: regular and semibold. Medium belongs to the label roles only (`field-label`,
`table-head`, and `label-text` for a chip or a count), so no component asks for `font-medium`.
Buttons are regular; what leads a row (merchant, amount, a name) is semibold. A headline figure
needs room at 24px: figure cards are one column on a phone. `web/lib/type-scale.test.ts` fails on
a size, weight, line height or literal `fontSize` off the scale, and `web/e2e/type-scale.spec.ts`
measures the sizes, weights and line heights each tab draws.

**Surfaces (S-35.4, `web/app/globals.css`):** three levels, each with a utility that carries its
fill, border colour, shadow and backdrop blur. A component picks a level; it never builds a
surface from a fill and a blur of its own (`bg-card`, `bg-popover`, `bg-background/80`,
`backdrop-*`).

| Level | Utility | Look | Used for |
|---|---|---|---|
| Page | `surface-page` | Opaque; light grey, not white, so a card shows on it | `<body>` |
| Card or panel | `surface-card` | 80% fill, 8px blur, hairline border, small shadow | `Card`, and the bordered boxes a page is made of: tables, lists, figure tiles, forms |
| Floating | `surface-float` | About 70% fill, 20px blur, hairline border, larger shadow | Sidebar, phone header and bottom bar, menus, sheets, the selection bar, a map's or a chart's overlay |

The border's width stays with the element (`border`, `border-t`); the utility colours it. A panel
inside a card or panel is part of that level and draws its outline only. Tints (`bg-muted`,
`bg-accent`, `bg-secondary`) are 5% black in light mode, so they show on every level, and a box
tinted that way is content, not a level. Coloured banners (view-as, Gmail reconnect) and a
document's own page stay opaque. Where the browser can't blur what is behind, or the person asked
for less transparency (`prefers-reduced-transparency`), cards and floating surfaces are opaque and
unblurred, and keep their border and shadow. Text keeps 4.5:1 on every level, light and dark:
`--muted-foreground` is darker than shadcn's for that, and a chart's axis labels take it
(`AXIS_TICK` in `web/lib/chart.ts`). `web/lib/surfaces.test.ts` fails on a hand-made surface, and
`web/e2e/glass.spec.ts` measures the blur, the fallback and the contrast of every tab. Nothing in
the app switches to dark yet; the dark values exist and are tested.

**Ambient light (S-35.5, `web/app/globals.css`):** one layer behind every page, sign-in included,
drawn by the `ambient-light` utility on a `<div>` in the root layout. It is fixed to the screen
with a negative `z-index`, so content scrolls over it and the sidebar, header and bottom bar have
a colour to blur, and it takes no pointer events. Three radial gradients, each from one of
`--ambient-1`, `--ambient-2`, `--ambient-3` (blue top left, violet top right, warm bottom right)
to nothing; light and dark have their own values. No blur filter (a gradient that fades out is
already soft, and a blurred full-screen layer is slow on a phone), no animation and no transition,
so "reduce motion" has nothing to stop. A card picks the light up through `--surface-card-shadow`:
a top highlight and a shadow in the glow's blue instead of black. Text keeps 4.5:1 over the glow:
the contrast measure (`web/e2e/contrast.ts`, used by `glass.spec.ts`) takes the page to be each
colour it can be, bare, under each glow colour at its strongest and under all three at once, and
counts the lowest ratio. `web/lib/ambient.test.ts` holds the stylesheet (colours at most 50%
strong, fixed, no pointer events, still, used once) and `web/e2e/ambient.spec.ts` measures what
each tab draws.

## 13. Users, roles and admin visibility

- **Roles:** `user` and `admin`. The first admin is created from the command line.
- **Sign-in:** email + password (argon2), server-side sessions in Redis with an httpOnly secure
  cookie, and rate-limited login. Failures lock an email per client address (5), so nobody else can
  lock a user out, and over all addresses together (50); see `app.auth.lockout` (S-34.27).
- **Temporary passwords** (a new account, or an admin's reset): until the user chooses their own,
  only `GET /auth/me`, `POST /auth/password` and sign-out answer; every other endpoint is 403
  (`app.auth.temporary`, deny by default). A reset also ends the user's sessions and deletes their
  upload tokens; changing your own password keeps the tokens (S-34.27).
- **Admin abilities:**
  - create, disable and reset users
  - view any user's dashboard read-only (with a banner); every view is written to the audit log
- **The admin sees:**
  - spend totals, trends, categories and merchants
  - invoices, line items, warranties and trips
  - statement-only spend lines and cash spend
  - payment *type* only (card, bank, wallet or cash): `admin_spending_invoices.payment_type`
    (migration 0061) is `invoices.paid_by_type`, the account type of the transaction that paid
    the invoice (its oldest paying link; kept by the matching engine, and on an account's type
    change), else what the printed payment method stands for. Every spend ledger line in
    `admin_spending_ledger` (S-29.4, migration 0065) carries one too: an invoice's or its FX
    fee's as above, a statement row's from its account's type, `cash` for unaccounted cash. That
    view is the only one that reads accounts and transactions, and shows none of their columns
- **The admin never sees:**
  - balances, credit limits, due dates, income or salary
  - transfers, savings and investments, loans, money sent to others
  - statements, account or card details, passwords, Gmail contents
- **How it's enforced:**
  - The API connects as `app_user` for user requests and sets `app.user_id` per transaction.
    Row-level security covers every user-owned table. When `app.user_id` is unset, a query sees no
    rows and can't insert any.
  - Migrations run as `app_owner`, which owns the tables and so bypasses row-level security. It
    never serves requests. `app_user` gets access table by table in migrations and never
    TRUNCATE.
  - Admin "view as" uses the `app_admin` role, which can read only the `admin_spending_*` views
    and can't write.
    `app_admin` can't log in: the API switches to it for one transaction (`SET LOCAL ROLE`).
    `app_user` may switch but doesn't inherit its grants (`INHERIT FALSE`). The admin's users
    overview (S-15.1) reads the same views; its "spend this month" sums `admin_spending_ledger`, so
    it equals the user's own Overview (S-34.26) less money sent to others.
  - **Money sent to others** is in the user's totals (§10.1) but in no admin view (S-34.27,
    migration 0089): not its statement rows (`sent_to_others`), not a transfer confirmation read as
    an invoice (triage `money_moved` is `transfer`) or its fees, not either in a trip, and not the
    payee's name in `admin_spending_merchants` unless an ordinary bill or contract names it too. A
    migration that replaces `spend_ledger` must rebuild the admin ledger with 0089's
    `replace_admin_ledger`.
  - The views (migrations 0026, 0027, 0038, 0039, 0040, 0041, 0045, 0061, 0065, 0089): `admin_spending_invoices` (with the
    service, plan, period and renewal date of subscription bills only),
    `admin_spending_line_items` (with the matched product and pack size), `admin_spending_documents` (id, owner, status and time only) and
    `admin_spending_recurring_products` and `admin_spending_contracts` (provider, service, plan,
    fee and dates of processed contracts; never the account number, notice or early-termination
    terms, or the document), `admin_spending_ledger` (the spend ledger's lines, §10.1: kind,
    day, amounts, merchant name, category, country and payment type; a cross-currency own
    transfer's cost shows as an `fx_fee` with no invoice, so a transfer never shows) and
    `admin_spending_trips` / `admin_spending_trip_items` (statement items included, never the
    ones taken out) for spending, and `admin_spending_merchants`,
    `admin_spending_categories`, `admin_spending_products` and `admin_spending_fx_rates` for the
    names and rates a page needs. So a whole view-as read runs as `app_admin`.
  - The admin's AI cost page (S-33.2, §14) reads `admin_spending_ai_costs` (migration 0075) the
    same way: one row per AI call with its user, document id, stage, provider, model, status,
    tokens and cost. Never a prompt, an output or an error message. AI cost is what running the
    app costs, not a user's spending, so it shows no amount a user paid.
  - "View as" belongs to one admin session and is kept in Redis next to it. While it's open, only
    endpoints marked `@view_as_allowed` answer: `GET /overview` (with the category and merchant
    filters only: an account or transfer filter returns 403, S-34.4), `GET /overview/options`
    (no accounts), `GET /invoices`,
    `GET /invoices/facets`, `GET /invoices/{id}`, `GET /recurring`,
    `GET /recurring/products/{id}/prices`, `GET /auth/me`, `DELETE /admin/view-as`, and the
    spending-only export (`GET /export.xlsx`, `GET /export.zip`, S-33.4).
    Every other endpoint, every write included, returns 403 (`app.auth.deps`). The list is
    deny-by-default, so a new endpoint stays closed until it is marked. The invoice detail then
    leaves out card digits, validation, extras and the document itself.
  - Starting and ending a view-as are written to the audit log (`view_as.start`, `view_as.end`
    with its duration), and so is each export of the viewed user's spending (`export.spending`);
    signing out or in again ends an open one.
  - Automated tests check all of this.

## 14. AI layer

- **Provider interface** (`api/app/llm/`): `complete_structured(stage, messages, images, schema)
  → (data, usage)`.
- **Claude on Foundry:**
  - Anthropic SDK with base URL `https://<resource>.services.ai.azure.com/anthropic`
  - one tool whose input schema is the composed schema, with `tool_choice: auto` and parallel
    calls off (current Claude models reject forced tool use); a reply without the tool call fails
    schema validation
  - Azure-hosted deployments keep data inside Azure
- **GPT on Foundry:** OpenAI SDK with structured outputs (`json_schema`, strict) via the schema
  adapter.
- **Stages and the model size each uses:**

| Stage | Model class |
|---|---|
| triage, email_label, item_category, product_match, merchant, txn_type | small (e.g. Haiku-class / GPT mini-class) |
| extract, statement_extract, statement_columns | mid (e.g. Sonnet-class) |
| generate_type | strongest available |

- **Configuration:** provider and deployment per stage, from settings and `.env`. Prices per
  million tokens are in config.
- **Fallback:** each stage may name a fallback provider and deployment. It is tried once when the
  primary still fails after its retries, refuses (including an HTTP 400 that refused the content,
  such as Azure's `invalid_prompt` or `content_filter`), returns output that fails the schema, or
  gets a request too large for its limits; never on a configuration error (401/404) or another 400.
  Usual pairing: Claude primary with a GPT fallback for the document stages, and the reverse for
  the small classification stages; statements read with GPT take Claude as their fallback.
- **Logging and retries:** every call is logged in `llm_calls` (stage, provider, model, prompt
  version, tokens, latency, cost, status, and for a failed call the HTTP status, the provider's
  error code and a short reason, never the document's text). Retries back off on 429 and 5xx
  errors; a 400 that refused the content is retried once (S-34.23). A per-provider rate limiter
  protects bulk runs.
- **Limits (S-34.23):** before sending, each provider checks the request against its limits (image
  count, pixel size, with Claude's stricter size past 20 images, image and request bytes) and
  fails with a reason naming the limit instead of sending it.
- **AI cost and budgets (S-33.2):** the admin page shows AI cost by user, stage, provider and model,
  and by month (UAE calendar), the month's failed calls by stage, model and the provider's error
  code (never its message, S-34.23), with the average cost per document (the cost of calls made
  for a document, over the documents that had calls). Every figure is a sum of `llm_calls.cost_aed`;
  calls of a deployment with no price are counted with no cost. An admin may give a user a monthly
  budget in AED (`users.ai_budget_aed`, `app.budget`); it is refused while a configured deployment
  has no price in `LLM_PRICES` (S-36.7), as its calls would never add up. Once the month's cost
  reaches it:
  - a bulk upload (one upload that stored two or more documents) or Gmail import document waits
    as `paused` before its next AI stage (§4.2), and Gmail sync reads no new emails, so no quick
    read is made; it carries on from where it stopped later. A search the user starts lists its
    pages without the quick read (S-36.7)
  - single uploads (one file, a scan, a share or a Shortcut) carry on
  - the user and every admin are notified, once a month (`users.ai_budget_notified_month`)

  Paused documents go on, oldest first, when the user is under budget again: the admin raised or
  removed the budget (checked at once) or a new month began (`budget.resume_paused`, every 10
  minutes). A document already in an AI stage finishes it, so the cost may pass the budget by the
  calls under way.
- **PDFs:** always sent as page images plus their text layer.

## 15. Security and privacy

- **Encryption:** secrets are encrypted with Fernet using `APP_ENCRYPTION_KEY` from `.env`. This
  covers Google refresh tokens and statement passwords.
- **Never logged:** passwords, tokens, document contents. A failed query's message leaves out its
  parameters (`hide_parameters`, S-34.27), though PostgreSQL's own detail line may still name a
  duplicate key's value. Account and card numbers are masked to
  the last 4 digits everywhere. Accounts take only the last 4 digits; a full number is refused,
  and no validation error (422) repeats the values it rejected (S-24.1).
- **Never sent to the AI:** passwords or tokens. The samples the type generator sees have personal
  details removed (`app.registry.redact`: customer fields, emails, phones, Emirates IDs, PANs, and
  card and account numbers, spaced or not, to their last 4 digits).
- **Email:** bodies are not stored beyond processing. Skipped emails keep only their ID and the
  decision.
- **Uploads:** type and size limits, ZIP slip protection, and pixel limits against decompression
  bombs.
- **Sessions and web:** secure cookies, a CSP header, and rate limits on login and uploads. A
  session ends after 7 days without use and 30 days after sign-in however it is used (S-36.7).
- **Backups:** `pg_dump` + a tar of the storage volume, both encrypted.
- **Containers (S-36.8):** the public app (`make up-tunnel`, `make up-phone`) runs built images
  (`docker-compose.prod.yml`: no source mounts, no reload, `next build`). The app containers run as
  a normal user (uid 10001). None reads `.env` whole: each gets `.env` without its secrets
  (`infra/settings-env.sh`) and only the secrets its role needs (`app.config.ROLE_SECRETS`,
  checked at start with `python -m app.config --role …`). Migrations and role setup run in a
  one-shot `migrate` service, the only one with the superuser password apart from backups.
  Emails are printed to PDF by a `renderer` service. It runs Chromium's sandbox (seccomp profile
  `infra/chromium-seccomp.json`) with no secrets, no volumes, a read-only disk and an internal
  network without internet. API docs and the OpenAPI schema are served only when
  `APP_ENV=development`. The CSP has no `unsafe-eval` outside development. `cloudflared` is pinned
  by tag and digest. Setup: `docs/setup/production.md`.

## 16. Data model

User-owned tables have `user_id` and row-level security. Global tables are marked (G).

| Table | Purpose / key columns |
|---|---|
| `users` | email, password_hash, display_name, role, status, display_currency, home_country, notification switches (notify_warranty_expiry, notify_return_window, notify_contract_end, notify_missing_invoice, notify_card_due), ai_budget_aed and ai_budget_notified_month (S-33.2) |
| `audit_log` | actor, action, target_user, details, at |
| `notifications` | type, title, body, link, read_at |
| `batches` | source_channel, created_at, counts by status, mail_session_id and mail_page (one batch per Gmail review page, S-32.1) |
| `documents` | batch, source_channel, original_filename, mime, size, sha256, status, doc_kind, triage (JSONB), quality, extraction (JSONB: raw answer, prompt version, layers, repaired), rejection_reason, type_version, duplicate_of, not_duplicate_of, seq (upload order), merged_into, split_from, split_first_page and split_last_page (a part cut from a `split` document and the pages it holds, S-34.11), account_id (a statement's account, S-25.1), connected_account_id (the Gmail account it was imported from; disconnect deletes these or keeps them unlinked, S-30.3), mail_message_id, mail_part and source_email (the email and part it was imported from, unique per email and part; sender, subject and date, S-32.1), paused_stage (the AI stage a `paused` document waits before, S-33.2) |
| `document_pages` | page_no, file_path, width, height, source_kind, quality |
| `document_events` | from_status, to_status, at, details |
| `merge_suggestions` | batch, first document, second document, signal (strong/weak), state (suggested/merged/dismissed/split) |
| `llm_calls` | document, stage, provider, model, prompt_version, is_fallback, tokens in/out, latency_ms, cost in USD and AED (6 decimals: a call costs fractions of a cent), status, http_status, error_code and error (the provider's code and a short reason, S-34.23); `user_id` NULL for system calls |
| `merchants` (G) | name, platform, country, tax_id, aliases |
| `invoices` | document, type_version, merchant, doc_kind, invoice_no, order_no, booking_refs (every booking reference and PNR, normalised, S-22.2), date, country, currency, subtotal, tax_total, discount, shipping, grand_total, fx_rate, grand_total_aed, payment_method, card_last4, paid_by_type (card/bank/wallet from the paying link's account, S-28.3), extras (JSONB), raw_extraction (JSONB), validation (JSONB), review_status, provisional, counts_in_totals, linked_invoice (refunds, payment proofs) |
| `line_items` | invoice, description_raw, product, qty, unit, unit_price, line_total, tax_rate, tax_amount, hsn_code, category, purchase_nature, brand, model, serial_no, parent_line (extended warranty) |
| `corrections` | invoice, field_path, old_value, new_value |
| `invoice_types` (G) | key, family (invoice/statement), display_name, merchant_or_bank, country, category_or_account_type, doc_kind, status, origin |
| `invoice_type_aliases` (G) | type, alias |
| `invoice_type_versions` (G) | type, version, prompt, schema_ext, detection_hints, column_mapping (statement types: learned spreadsheet layouts, the one column that changes after saving), model_pref, eval_scores, shadow_results, activation, is_active, activated_at, rolled_back_at |
| `type_proposals` (G) | key, merchant, country, doc_kind, sample_documents, status (collecting / generating / testing / approval / active / failed), attempts |
| `fx_rates` (G) | date, base, quote, rate, source |
| `categories` (G) | parent, name, default_purchase_nature |
| `item_category_cache` (G) + `user_category_overrides` | normalised description → category |
| `products` (G) + `product_aliases` (G) | key (brand + variant), display name, category, base unit (L/kg/pcs); normalised raw name → product, match method. Line items carry `product_id`, `pack_size`, `pack_unit` |
| `recurring_products` | products bought often (3+ days in 6 months): purchases (distinct days), avg_gap_days, gap_cv, first/last bought; rewritten after each document and nightly |
| `warranties` | line_item, invoice, kind (standard/extended), start, end, period_months, source (invoice/default/user), provider, serial_no (serial or IMEI), return_by |
| `assets` + `asset_photos` | per line item: status (sold/disposed) and its date; photos of warranty cards or serial labels (JPEG file key, filename, size, width, height). Kept by line number when an invoice is read again |
| `trips` + `trip_items` | name (null: the destination), destination and country, start, end, user_edited (merged or split); per item: invoice or transaction (statement-only spend, S-29.1; exactly one, each in one trip at most), role (flight / hotel / local), source (auto / user), excluded (taken out by the user) (S-22.3) |
| `flights` + `flight_documents` | per journey (a flight segment, a train or bus leg, a cab ride): mode (flight / train / bus / cab, S-34.35), city (a cab ride's), date, departure time, origin and destination (IATA or station code, or as printed; a cab's pickup and drop-off), airline or operator, flight or train number, booking reference, cabin or class, passengers, price (amount, currency, rate, AED; null when no document gave one) and the priced invoice, match_key (the flight and day sync read it as), source (auto / user), user_edited, excluded (removed by the user); per link: flight, document (S-34.20) |
| `accounts` | bank, country, type, last4, currency, nickname, card_member, type_key, status |
| `account_aliases` | account, bank, type, last4: an account merged into this one, so its statements still match (S-34.18) |
| `document_passwords` | account or bank (exactly one; one row per account and per bank), encrypted_password (NULL when ask_every_time), hint, ask_every_time, last_used_at |
| `statements` | document and part_no (several statements joined in one PDF, S-34.7), account, period_start/end, opening/closing balance, totals, card fields, check result (check_status, checks) |
| `transactions` | statement, account, txn_date, post_date, description_raw, merchant, amount, direction, currency, foreign amount/currency, bank_fx_rate, fx_fee, balance_after, reference, duplicate_of (S-25.5), instalment no/total, instalment_of, reversal_of (S-25.6), channel, merchant location/city/country/source, upi_vpa, channel_ref (S-26.1), txn_type, txn_type_source (rule / ai / pair / user), category, spend_status, excluded_reason (S-26.2), loan (S-34.19) |
| `transfer_pairs` | debit_txn, credit_txn (each in one pair at most), kind (own_transfer / card_payment / cross_currency / exchange_house), cost_aed (S-27.2: what a cross-currency move cost) |
| `loans` | lender, loan_last4, kind (personal / car / home / other), currency, start_date, amount, monthly_payment, rate, status (active / closed), closed_on, closed_reason (paid_off / final_row / user), active_confirmed_on, match_keys (what detection groups rows by), edited (fields the user set) (S-34.19) |
| `card_payment_questions` | debit_txn (a purchase), credit_txn (a card's payment or a transfer in), kind (card_payment / own_transfer), status (open / yes / no) (S-36.5) |
| `transfer_prompts` | txn (unique), bank and last4 as the description names them, account (the user's account with them), status (open / added) (S-27.3) |
| `payment_links` | invoice, transaction (unique pair), allocated_amount (in the transaction's currency), score (0–1), status (auto / suggested / user / rejected) (S-28.1, S-28.2) |
| `payees` | name, pattern (normalised words, or a UPI VPA; unique per user), kind (own/family/friend/merchant), counts_as_spend (S-27.3) |
| `merchant_rules` | the user's "Always treat this merchant as…": pattern (normalised merchant name; unique per user), name, txn_type and/or category (S-29.3) |
| `merchant_aliases` | normalised merchant text → merchant name and location (from the user's AI answers, S-26.1; per user since S-36.7) |
| `merchant_categories` (G) | normalised merchant name → spending category (from AI answers, S-26.2) |
| `connected_accounts` | provider, email, encrypted_refresh_token, status, history_id, last_sync_at, sync_status (ok / failed), sync_error (S-32.3) |
| `mail_review_sessions` | account, preset, query, date range, next_page_token, page_no (pages loaded), estimate, status (loading / ready / failed), error (S-31.1), current_page, failed_label_pages (S-31.5), kind (search / sync, S-32.3) |
| `mail_messages` | account, gmail_message_id (unique per account), session, page_no, page_position, thread_id, from, subject, date, snippet, attachments meta (name, type, size, encrypted), body_text (until decided), ai_label (JSONB), ticked, sender_verified (S-36.7), group_key (S-31.3), markers (S-31.3), decision (processed / skipped), decided_at, decided_by (user / sender_rule) (S-31.5), import_status (queued / done / failed), imported_at, import_error (S-32.1), import_attempts (REVIEW H3), documents |
| `sender_rules` | sender address (lower case, unique per user), rule (always_process / always_skip) (S-31.5) |
| `upload_tokens` | token hash, label, last_used_at (iOS Shortcut) |
| `contracts` | document (unique), merchant, provider, service, plan, fee, currency, fee_period, fx_rate, fee_aed, start_date, min_term_months, end_date (+ estimated), notice_days, auto_renews, early_termination_fee, account_last4 (S-21.4) |
| `contract_corrections` | contract, field, old, new (S-21.4) |
| `statement_corrections` | statement, field (`closing_balance`, `rows.12.amount`), old, new (S-25.3) |
| `statement_page_reads` | document, page_no, prompt_version, request_hash, answer (JSONB), repaired: a page's answer kept until the statement is saved (S-34.23) |

**Views:**
- `spend_ledger` (§10)
- `admin_spending_*` (§13)

## 17. Testing and evaluation

- **Unit and API tests:**
  - pytest against a separate test database, migrated automatically
  - AI and Google calls are mocked or replayed from recorded fixtures
- **Isolation tests:** every user-owned table gets one. A final test lists all tables and fails if
  any is missing row-level security.
- **End-to-end:** Playwright covers login, upload → processed, review edit, admin view-as and the
  Gmail review (mocked). `make e2e` runs them against the production images in a Compose project
  of their own. Every AI call there goes to the fake provider (`LLM_FAKE`, `app/llm/fake.py`,
  S-36.11). It answers from recorded files in `app/llm/fake_responses/`, one per schema name,
  checked against the request's schema like a real model's output, and logged in `llm_calls` as
  provider `fake` at no cost. No Foundry key is passed in. Each file gets its own invoice number
  (a hash of the request), so uploads aren't duplicates of each other. Only the e2e stack
  (`E2E_STACK=true`) may set `LLM_FAKE`; the settings refuse it anywhere else.
- **CI** (`.github/workflows/ci.yml`): every push and pull request runs three checks, `lint` (with
  `make audit`), `test` (with `make check-migrations`) and `e2e`, with no AI, Google or backup
  keys. A newer push cancels the run it replaces. Playwright never retries: a flaky test is fixed.
- **Evaluation** (`make eval`):
  - **Samples:** real ones in `evals/private/<set>/<sample>/` with a hand-checked `expected.json`.
  - **Metrics:**
    - triage accuracy and not-a-bill precision/recall
    - field accuracy (exact for IDs and dates, ±0.01 for amounts, fuzzy for merchant)
    - line-item F1
    - for statements: transaction recall and precision, and balance-check pass rate
    - cost and latency per document
  - **Reports** in `evals/reports/` hold scores only, no values from documents.
- **Demo data:** `make seed-demo` creates synthetic users and a year of invoices and transactions
  without AI, so dashboards can be tested without real documents.
