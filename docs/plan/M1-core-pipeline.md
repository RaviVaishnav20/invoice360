# M1 — Core pipeline

**Goal:** an uploaded photo, PDF or screenshot is checked, classified, extracted with the generic
schema, validated and shown for review.

**Demo at the end:**
- Upload an Amazon invoice, a blurry photo and a selfie.
- The invoice ends up `processed` (or `needs_review` with the problem fields marked).
- The blurry photo says "too blurry", and the selfie says "not a bill".
- `make eval` prints accuracy for your samples.

---

## E5 — Worker and preprocessing

### S-5.1 Worker, document states and live progress
**Depends on:** S-3.1 · **Size:** L · **Refs:** §4

**Story:** As a user, I want uploads processed in the background with live status, so I can keep
working.

**Tasks**
- [x] Add a `worker` service (Celery, Redis broker) to compose, with queues `pipeline`, `llm` and
  `maintenance`.
- [x] A base task class: retries, and runs as the document's user (sets `app.user_id`).
- [x] Document state machine from §4.2:
  - guarded transitions
  - a `document_events` row per change
- [x] Upload queues the pipeline. Each stage is a no-op stub for now that moves to the next state.
- [x] `GET /events` (server-sent events) streams the user's document status changes, using Redis
  pub/sub.
- [x] Status chips in the UI update live.
- [x] Admin action "Retry" on `failed` documents.

**Acceptance criteria**
- An upload moves through every stub state to `processed` without refreshing the page.
- An invalid transition raises an error and is logged.
- One user's events never reach another user.

**Automated tests:** state machine transitions; event isolation; task runs as the right user.

**Test it**
1. Upload a file and watch its chip move through the stages to "Processed".
2. Run `make logs` and see the worker messages.

### S-5.2 Image preprocessing
**Depends on:** S-5.1 · **Size:** M · **Refs:** §4.1

**Story:** As a user, I want phone photos straightened and resized, so the AI reads them reliably and
cheaply.

**Tasks**
- [ ] Fix EXIF rotation.
- [ ] Convert HEIC to JPEG (pillow-heif).
- [ ] Strip EXIF GPS and other personal metadata.
- [ ] Resize to a long edge of 2000px (setting).
- [ ] Pixel limit against decompression bombs.
- [ ] Write page images to storage and fill `document_pages`.

**Acceptance criteria**
- A sideways iPhone HEIC ends up as an upright JPEG page with no GPS data.
- Huge images are rejected cleanly.

**Automated tests:** fixtures for a rotated JPEG, a HEIC, and an oversized image.

**Test it:** upload an iPhone HEIC photo taken sideways, and check the viewer shows it upright.

### S-5.3 PDF preprocessing
**Depends on:** S-5.1 · **Size:** M · **Refs:** §4.1

**Story:** As a user, I want PDFs read page by page, using their built-in text when there is some,
for accuracy.

**Tasks**
- [ ] PyMuPDF: render pages at about 200 DPI, and extract the text layer for each page.
- [ ] Mark each page digital or scanned (text character threshold).
- [ ] Encrypted PDF → status `password_needed`, with reason "Password protected". Unlocking comes
  in M6.
- [ ] Page limit setting (default 30 for the invoice route).

**Acceptance criteria**
- A digital Amazon PDF has text stored for every page.
- A scanned PDF is marked scanned.
- A protected PDF stops at `password_needed`.

**Automated tests:** fixtures for digital, scanned and encrypted PDFs.

### S-5.4 Tall screenshot tiling
**Depends on:** S-5.2 · **Size:** S · **Refs:** §4.1, §7

**Story:** As a user, I want long scrolling screenshots read in full, so the text isn't shrunk until
it's unreadable.

**Tasks**
- [ ] If height ÷ width > 2.5 (setting), split the image into tiles with 10% overlap, stored as
  pages in order.
- [ ] Record `source_kind = screenshot` when there's no camera EXIF data and the file is PNG or a
  phone screenshot size.

**Acceptance criteria:** a 1080×6000 screenshot becomes 3–4 overlapping pages.

**Automated tests:** tiling maths; screenshot detection.

---

## E6 — Quality gate and triage

### S-6.1 Local quality checks
**Depends on:** S-5.2 · **Size:** M · **Refs:** §4.1

**Story:** As a user, I want bad photos caught immediately with a reason, without paying for AI.

**Tasks**
- [ ] Per page, compute: Laplacian variance (blur), mean brightness and contrast, and resolution.
- [ ] Thresholds are settings. Each page gets pass / borderline / fail with a reason code:
  `blurry`, `too_dark`, `too_bright`, `too_small`.
- [ ] Screenshots skip the blur check.
- [ ] If any page fails → `unclear_image`, with the failing page numbers recorded. Borderline pages
  continue, flagged.
- [ ] `make tune-quality` runs the checks on `evals/private/negatives` and the good samples, and
  prints a confusion table to help set thresholds.

**Acceptance criteria:** a clearly blurry photo is rejected as "blurry", and sharp samples pass.

**Automated tests:** fixtures for a sharp, a blurred and a dark image.

**Test it:** upload a deliberately shaken photo and see "Too blurry — hold steady and retake".

### S-6.2 Triage call
**Depends on:** S-6.1, S-4.3 · **Size:** M · **Refs:** §4.1, §4.3

**Story:** As a user, I want the app to tell an invoice from a selfie, and to know what kind of bill
it is.

**Tasks**
- [ ] `schemas/triage/v1/prompt.md` and `schema.json` with these fields:
  - `is_bill`, `doc_kind` (§4.3), `not_a_bill_reason`
  - `legibility`, `missing_parts`
  - `merchant_name`, `platform`, `country`, `currency`, `language`, `category`
  - `receipts_in_image`, `source_kind`
- [ ] Triage runs on the small-model stage with all page images, plus text for digital PDFs.
- [ ] The result is stored in `documents.triage`, with key fields copied to columns.
- [ ] Routing:
  - `not_a_bill` → stop
  - `bank_statement` / `card_statement` → status `processed` with the note "Statements supported
    in M6" (parked)
  - everything else → extraction stub
  - `receipts_in_image > 1` → `needs_review` with "Several receipts in one photo — please
    photograph separately"

**Acceptance criteria:** with real calls, the selfie and menu samples become `not_a_bill`, and the
invoices are classified with the right merchant and country.

**Automated tests:** recorded-fixture tests for each routing branch.

**Test it**
1. Upload a selfie, a restaurant menu and an Amazon invoice.
2. Check: Not a bill / Not a bill / continues to extraction.

### S-6.3 Rejection and retake experience
**Depends on:** S-6.2 · **Size:** S · **Refs:** §7

**Story:** As a user, I want to know why a file was rejected and fix it in one step.

**Tasks**
- [ ] Friendly messages for each reason code and for `not_a_bill` reasons.
- [ ] "Replace file" on rejected documents. It uploads a new file for the same document and runs
  the pipeline again.
- [ ] "It is a bill — process anyway" on `not_a_bill`.
- [ ] For a multi-page document, "Retake page N" replaces only that page.

**Acceptance criteria:** replacing a blurry photo with a sharp one finishes processing on the same
document.

**Test it:** upload a blurry photo, then replace it with a sharp one from the document panel.

---

## E7 — Extraction and validation

### S-7.1 Base, category and region schemas
**Depends on:** S-4.2 · **Size:** M · **Refs:** §5.1, §6.1

**Story:** As the developer, I want the shared schema layers as versioned files with one composer,
so every extractor fills the same core fields.

**Tasks**
- [ ] `schemas/base/invoice.v1.json` with the fields from §5.1.
- [ ] Category files: `schemas/categories/{ecommerce,grocery,restaurant,retail,fuel,pharmacy,utility,services}.v1.json`.
  Travel and subscription come in M5.
- [ ] Region rules: `schemas/regions/ae.md` and `in.md`.
- [ ] `compose_schema(base, category, type_ext)` joins the layers with `allOf`. The strict adapter
  (S-4.2) works on its output.
- [ ] A Pydantic model for the canonical part.
- [ ] `schemas/README.md` describes every field.

**Acceptance criteria:** the composed schemas validate the sample `expected.json` files and pass
the strict adapter.

**Automated tests:** composition and validation tests.

### S-7.2 Generic extraction
**Depends on:** S-7.1, S-6.2 · **Size:** L · **Refs:** §4.1, §5

**Story:** As a user, I want any invoice read into structured data, even before it has its own
extractor.

**Tasks**
- [ ] A generic prompt template in `schemas/types/generic/v1/prompt.md`, filled with the category
  and region rules. Rules: null when not visible, never guess, amounts as printed.
- [ ] The extract stage sends every page image + text layer with the composed schema.
- [ ] One repair retry with the validation errors.
- [ ] The raw JSON is saved on the document.
- [ ] `payment_method` and `card_last4` are extracted when printed.

**Acceptance criteria:** the Amazon, grocery and restaurant samples produce complete JSON with no
invented values.

**Automated tests:** recorded-fixture extraction; the repair retry path.

### S-7.3 Save invoices and line items
**Depends on:** S-7.2 · **Size:** M · **Refs:** §16

**Story:** As a user, I want extracted data stored in proper tables, so it can be searched and
charted.

**Tasks**
- [ ] Tables:
  - `merchants` (global)
  - `invoices`, `line_items`, `corrections`, with row-level security
- [ ] Map canonical fields to columns, and everything else to `extras`.
- [ ] Idempotent upsert per document: running it again replaces, never duplicates.
- [ ] Find or create merchant by normalised name + country.

**Acceptance criteria:** reprocessing a document leaves exactly one invoice with its line items.

**Automated tests:** idempotency; isolation for `invoices`, `line_items` and `corrections`.

### S-7.4 Validators
**Depends on:** S-7.3 · **Size:** M · **Refs:** §6.3

**Story:** As a user, I want obvious mistakes caught and pointed out, not silently saved.

**Tasks**
- [ ] Totals check (§6.3 tolerance) and line-sum check.
- [ ] Dated tax-rate table: UAE VAT 5%; India GST 5/12/18/28% before 22 Sep 2025, and 5/18/40%
  from that date; special rates listed.
- [ ] Date checks, and currency vs country.
- [ ] GSTIN format + checksum; UAE TRN as 15 digits.
- [ ] Results go to `invoices.validation` per field. Any failure → `needs_review`, otherwise
  `processed`.

**Acceptance criteria:** a sample with a deliberately wrong total is flagged on `grand_total`, and
correct samples pass.

**Automated tests:** a unit test for each validator, including GST dates either side of
22 Sep 2025.

### S-7.5 Multi-page and multi-image invoices
**Depends on:** S-7.2 · **Size:** S · **Refs:** §7

**Story:** As a user, I want an invoice photographed in parts read as one invoice, without counting
any line twice.

**Tasks**
- [ ] Pages are labelled "part i of n; parts may overlap". The prompt says not to repeat
  overlapping lines.
- [ ] The totals validator catches double counting.
- [ ] A per-page quality failure marks only that page for retake (uses S-6.3).

**Acceptance criteria:** a long receipt shot in 3 overlapping parts gives the right line count and
total.

**Test it:** photograph a long supermarket receipt in 3 overlapping parts, upload with "These are
one invoice", and compare the total.

---

## E8 — Review and invoice list

### S-8.1 Invoices tab: list and filters
**Depends on:** S-7.3 · **Size:** M · **Refs:** §12

**Story:** As a user, I want to see all my invoices and find one quickly.

**Tasks**
- [ ] Table with columns: date, merchant, country, category, total (original currency; AED arrives
  in M3), status, source.
- [ ] Filters: date range, merchant, country, category, status. Text search. Sorting and
  pagination.
- [ ] A needs-review count badge.

**Acceptance criteria:** filters combine correctly, and 500 demo rows load fast (<1s).

**Automated tests:** API filter tests; Playwright list smoke test.

### S-8.2 Invoice detail and editing
**Depends on:** S-8.1, S-3.3 · **Size:** L · **Refs:** §4.1

**Story:** As a user, I want to check an invoice against its image and fix mistakes.

**Tasks**
- [ ] Detail page: the viewer on the left, the form on the right (header fields, editable
  line-item table, extras shown read-only).
- [ ] Validation problems are highlighted, with messages.
- [ ] Save:
  - writes `corrections` rows (field path, old, new)
  - re-runs the validators
  - sets `review_status = reviewed`

**Acceptance criteria:** fixing a wrong total clears the warning and records a correction.

**Automated tests:** a correction is recorded; the validators re-run.

**Test it:** open a `needs_review` invoice, fix the flagged field, save, and watch the status change
to Processed.

### S-8.3 Review queue
**Depends on:** S-8.2 · **Size:** S

**Story:** As a user, I want to go through everything that needs review, one after another.

**Tasks**
- [ ] A "Review" view with next / previous through `needs_review` items.
- [ ] "Approve as is".
- [ ] For admins: "Reprocess with…", which picks a provider for that stage.

**Acceptance criteria:** approving the last item shows "All caught up".

---

## E9 — Evaluation

### S-9.1 Evaluation runner and metrics
**Depends on:** S-7.4, S-1.4 · **Size:** L · **Refs:** §17

**Story:** As the developer, I want to measure accuracy on real samples, so prompt and model changes
are based on numbers.

**Tasks**
- [ ] `make eval [SET=…] [STAGE=triage|extract|all] [PROVIDER=…]` runs the stages on
  `evals/private`, using a temporary database.
- [ ] Metrics from §17. Reports go to `evals/reports/<timestamp>.md` with scores only, no values
  from documents.
- [ ] `make eval-draft-labels SET=…` writes `expected.draft.json` from the current extraction. You
  check it and rename it to `expected.json`, which saves typing.

**Acceptance criteria:** running on the collected samples prints a per-set table of the metrics,
plus cost.

**Test it**
1. `make eval-draft-labels SET=amazon_in`, then correct the drafts by hand.
2. `make eval SET=amazon_in` and read the report.

### S-9.2 Provider comparison
**Depends on:** S-9.1 · **Size:** S · **Refs:** §14

**Story:** As the admin, I want Claude and GPT compared on my own samples, so I choose per stage
with evidence.

**Tasks**
- [ ] `make eval-compare` runs both providers on the same sets.
- [ ] It writes a side-by-side report (accuracy, cost, latency per stage) with a suggested setting
  for each stage.

**Acceptance criteria:** the report shows both providers for triage and extraction.
