# M4 — Phone, bulk upload and screenshots

**Goal:** scanning from a phone is effortless, big batches run unattended, and screenshots and
payment confirmations are handled without double counting.

**Demo at the end:**
- Install the app on your phone and scan a long receipt in 3 parts: it becomes one invoice.
- Upload a ZIP of 50 files: they all finish unattended.
- A UPI payment screenshot links to its invoice instead of being counted twice.

---

## E16 — Phone app

### S-16.1 HTTPS hostname for phone access
**Depends on:** S-2.2 · **Size:** M · **Refs:** §7, §8.1

**Story:** As a user, I want to open the app securely on my phone over home Wi-Fi.

**Tasks**
- [x] Caddy service in a compose profile `phone`. Two documented options in
  `docs/setup/phone.md`:
  - **(a)** a real hostname, e.g. `invoices.yourdomain.com`, pointed at the laptop's network IP by
    local DNS or the router, with a real certificate from a DNS challenge
  - **(b)** a Cloudflare Tunnel to that hostname
- [x] Settings: `APP_BASE_URL`, secure cookies on HTTPS, CORS for the hostname.
- [x] The same hostname will be used later as the Google redirect address.

**Acceptance criteria:** a phone on the same Wi-Fi opens `https://<hostname>` with no certificate
warning and signs in.

**Test it:** follow `docs/setup/phone.md`, then open the hostname on your phone and sign in.

### S-16.2 Installable app and Scan screen
**Depends on:** S-16.1, S-3.2 · **Size:** L · **Refs:** §7

**Story:** As a user, I want to install the app and photograph a bill in two taps.

**Tasks**
- [x] Web app manifest, icons, and a service worker that caches the app shell only (never invoice
  data). Install prompt.
- [x] Scan screen with a large **Scan** button (`<input type="file" accept="image/*"
  capture="environment">`) and a **Choose files** button (photos, PDFs, screenshots).
- [x] Compress in the browser before upload (long edge 2000px, quality ~0.8). Upload in the
  background, with progress and a list of recent scans.

**Acceptance criteria**
- The app installs on Android and iOS home screens.
- Scan opens the rear camera.
- A 4 MB photo uploads as about 400–600 KB.

**Test it:** install from your phone's browser menu, tap Scan, photograph a receipt, and watch it
process.

### S-16.3 Several pages per invoice from the camera
**Depends on:** S-16.2, S-7.5 · **Size:** M · **Refs:** §7

**Story:** As a user, I want to photograph a long or multi-page invoice in parts and have it saved as
one invoice.

**Tasks**
- [x] After each shot, a strip of thumbnails with **Add page**, **Retake** and **Done**.
- [x] Drag to reorder and delete pages.
- [x] A hint: "Long receipt? Shoot top to bottom with a little overlap."
- [x] Done uploads everything as one document (`combine=true`).
- [x] When one page fails the quality check, the notification opens straight to "Retake page N".

**Acceptance criteria:** a 3-part capture becomes one document with 3 pages, and retaking page 2
re-runs the pipeline.

**Test it:** capture a long receipt in 3 parts, then deliberately blur part 2 and retake it from the
notification.

### S-16.4 Sharing into the app
**Depends on:** S-16.2 · **Size:** M · **Refs:** §7

**Story:** As a user, I want to send a PDF or screenshot from WhatsApp or email straight to the app.

**Tasks**
- [x] Android: Web Share Target in the manifest, posting multipart to `/share`, which creates a
  batch.
- [x] iOS:
  - `upload_tokens` table: personal tokens that can be revoked, created in Settings
  - `POST /upload-token/documents`
  - `docs/setup/ios-shortcut.md` with the steps to build the Shortcut

**Acceptance criteria:** sharing a PDF from an Android app creates a document; the iOS Shortcut
uploads a screenshot using a token; a revoked token stops working.

**Automated tests:** token auth, revocation, isolation.

---

## E17 — Bulk upload and duplicates

### S-17.1 Folder and ZIP upload
**Depends on:** S-3.2 · **Size:** M · **Refs:** §7, §15

**Story:** As a user, I want to upload a whole folder or ZIP of old bills at once.

**Tasks**
- [ ] Folder picker (`webkitdirectory`) and ZIP upload.
- [ ] Safe unzip on the server:
  - ZIP slip protection
  - file count, total size and compression-ratio limits
  - unsupported files skipped and listed
- [ ] Everything goes into one batch.

**Acceptance criteria:** a ZIP of 50 mixed files creates a batch listing what was skipped, and a
malicious ZIP (path traversal) is refused.

**Automated tests:** zip-slip fixture; limits.

### S-17.2 Throughput controls
**Depends on:** S-17.1, S-4.3 · **Size:** M · **Refs:** §7, §14

**Story:** As a user, I want big batches to finish on their own without hitting AI rate limits.

**Tasks**
- [ ] Worker concurrency per queue, from settings.
- [ ] A token-bucket rate limiter per provider (requests and tokens per minute), shared in Redis.
- [ ] Backoff and requeue on 429.
- [ ] The batch view shows estimated time left.

**Acceptance criteria:** a 50-file batch completes with no failures from rate limits, even with low
limits configured.

**Automated tests:** rate-limiter unit tests.

### S-17.3 Combining and merging pages
**Depends on:** S-17.1, S-6.2 · **Size:** M · **Refs:** §7

**Story:** As a user, I want images that belong to one invoice merged, even in a bulk upload.

**Tasks**
- [ ] After triage, look at consecutive documents in a batch:
  - same merchant and same invoice/order number → merge automatically into one document (pages in
    order) and re-extract
  - weaker signals (same merchant, the first has no total, the next has no header) → a "Merge?"
    suggestion in the batch view
- [ ] "Split" action to undo a merge.

**Acceptance criteria:** two photos of the same invoice in a ZIP become one invoice; a suggested
pair can be merged or dismissed.

### S-17.4 Near-duplicate detection
**Depends on:** S-7.3 · **Size:** S · **Refs:** §4.1

**Story:** As a user, I want the same invoice uploaded twice in different forms counted once.

**Tasks**
- [ ] Same merchant + invoice number, or same merchant + date + total (±1%) → `duplicate`, linked
  to the original.
- [ ] "Not a duplicate" override.
- [ ] Possible duplicates show in the Overview alerts.

**Acceptance criteria:** the emailed PDF and a phone photo of the same Amazon invoice end up as one
invoice.

---

## E18 — Screenshots and payment confirmations

### S-18.1 Screenshot handling
**Depends on:** S-5.4, S-6.2 · **Size:** M · **Refs:** §7

**Story:** As a user, I want screenshots of invoices and order pages accepted and handled sensibly.

**Tasks**
- [ ] For screenshots, the quality gate relies on triage's "total visible" instead of the blur
  check.
- [ ] `order_screenshot` invoices are provisional (`counts_in_totals = true`). When a real invoice
  with the same order number arrives, it replaces the screenshot, which is then linked and
  excluded.
- [ ] The prompt ignores the status bar and app chrome.

**Acceptance criteria:** an Amazon order-page screenshot counts until the real invoice arrives,
then it's replaced.

### S-18.2 Payment confirmations
**Depends on:** S-18.1 · **Size:** M · **Refs:** §10.1

**Story:** As a user, I want UPI, card or bank payment screenshots linked to their invoices, never
counted twice.

**Tasks**
- [ ] `payment_proof` invoices hold merchant, amount, date and method.
- [ ] Matching to invoices: same amount (±1%), merchant similarity, date ±2 days.
  - match → link (`linked_invoice_id`) and exclude the proof from totals
  - no match → the proof counts, marked "no item details"
- [ ] When a matching invoice arrives later, the links update.

**Acceptance criteria:** a GPay screenshot for a restaurant bill that's already uploaded adds
nothing to spend, and an unmatched one adds its amount.

**Automated tests:** linking and re-linking scenarios.
