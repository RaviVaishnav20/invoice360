# Backlog

These are ideas that were discussed but not scheduled. Claude Code adds a line here when something
comes up during a story that's outside its scope.

| Idea | Notes |
|---|---|
| Forwarding inbox | One shared mailbox (`invoices+<user>@…`) read over IMAP, for people who don't use Gmail |
| Outlook / Microsoft 365 connection | Same approach as Gmail, using Microsoft Graph |
| Cloud deployment | Azure Container Apps + Azure Database for PostgreSQL + Blob Storage; Gmail push via Pub/Sub instead of polling |
| Split several receipts in one photo | Today the user is asked to photograph them separately |
| Product similarity with pgvector | Better product matching across languages and brands |
| India Account Aggregator / UAE open finance | Fetch statements digitally instead of uploading PDFs |
| Offline capture queue on phone | Scan without signal; upload when back online |
| Email notifications | Warranty, due-date and nudge reminders by email as well as in-app |
| Budgets and alerts | Monthly category budgets with alerts |
| Arabic interface | Arabic UI and right-to-left layout |
| Eval templates check | Mount `evals/` read-only in the api container and test that every `evals/templates/*.expected.json` parses (with S-9.1) |
| E2E tests in CI | Run `make e2e` in `.github/workflows/ci.yml` (start the stack, install Chromium, seed the test users) |
| Delete a user | Today users are only disabled; deleting needs a plan for their documents and data (after S-2.4) |
| Audit users' own changes | S-2.3 logs admin actions only; a user's own password or profile changes could be logged too |
| Live notifications | The bell checks every 60 s; push new ones with server-sent events instead (architecture §3) |
| Promote a duplicate when its original is deleted | S-3.1 keeps duplicates (unlinked) when the original is deleted; one could become the original and be processed |
| Refuse oversized uploads earlier | S-3.1 checks the 25 MB limit per file after the request is received; a reverse-proxy body limit (Caddy, M4) would stop huge requests sooner |
| Clear finished uploads | The Upload tab's per-file rows stay until the page is reloaded; a "Clear finished" button would tidy long sessions (S-3.2) |
| Small thumbnails | S-3.2's recent list loads each photo in full as its thumbnail; a resized thumbnail from preprocessing (S-5.2) would load faster |
| Stream uploads past the web app | Next.js buffers each /api body in memory up to 100 MB (S-3.2); Caddy (S-16.1) could route /api straight to FastAPI |
| Sharp PDF zoom | S-3.3 draws each PDF page at twice its fitted size; past about 200% it softens. Redrawing at the zoom level would keep it sharp |
| HEIC preview in every browser | S-3.3 shows HEIC photos only where the browser can (Safari); a JPEG page from preprocessing (S-5.2) would show everywhere |
| Unlock a PDF in the viewer | S-3.3 says a password-protected PDF can't be shown; once passwords are saved (S-24.2) the viewer could open it |
| Strict tool use for Claude | S-4.1 sends the schema without `strict: true` (jsonschema checks the result instead); once S-4.2's schema adapter makes strict schemas, Claude could use them too |
| Tool description from a file | S-4.1's one-line tool description (`TOOL_DESCRIPTION` in `claude_foundry.py`) is in code because `schemas/` isn't mounted in the api container yet; move it when prompts are loaded from `schemas/` |
| Composer merges layers | S-4.2's adapter merges `allOf` for GPT only. An `allOf` of layers can't close objects (`additionalProperties: false` in one layer rejects the others' fields), and Claude may refuse a top-level `allOf` in `input_schema`; S-7.1's composer could emit the merged schema (reuse `schema_adapter`'s merge) |
| Append-only call log | S-4.3 grants app_user UPDATE and DELETE on `llm_calls` like every user table; the cost log could be insert-only so a user can't erase their own AI costs |
| Count retries of failed calls | S-4.3 logs `attempts` only when the model answered; an HTTP error after retries leaves it empty. Providers could report the attempts they made |
| Config test depends on test order | `test_app_refuses_to_start_without_required_variable` passes in the full suite but fails when `tests/test_config.py` runs alone (also on main; seen in S-4.4) |
| User retries their own failed document | S-5.1 gives only admins a Retry; a user could retry their own `failed` documents from the Upload tab |
| Recover stuck documents | S-5.1 re-delivers a stage after a worker crash, but a document whose message is lost stays in a stage status; a `maintenance` watchdog (§3) could re-queue documents stuck for too long |
| Fewer list reloads during bulk uploads | S-5.1 reloads the recent list for each event about a document not yet shown; a bulk upload could debounce these |
| Show why a document failed | S-5.2 stores a `rejection_reason` ("Image is too large to process.") but the Upload tab and viewer show only the status chip |
| Flaky admin e2e test | `admin.spec.ts` uses `getByRole("status")`, which also matches the Next.js dev "Compiling..." badge while a page compiles; scope it to the notice (seen in S-5.2) |
| Page limit for statements | S-5.3 refuses PDFs over `PDF_MAX_PAGES` (30) before the route is known; statements can be longer, so M6 needs its own limit (or the check moves after triage) |
| Tile count limit | S-5.4 tiles any tall image within `IMAGE_MAX_PIXELS`, so a 1080×90000 screenshot would become about 40 pages; a cap (or refusal) would bound triage and extraction cost |
| Show source kind in the API | S-5.4 stores `document_pages.source_kind` but `GET /documents/{id}` doesn't return it yet |
| E2E "Processed" test needs a bill | Since S-6.2 triage is a real AI call in `make e2e`, so `upload.spec.ts` "moves through the stages to Processed" sees its random-pixel PNG become "Not a bill"; upload a made-up receipt image instead (seen in S-6.3) |
| Retake from a needs-review document | S-6.3 offers Replace file only on stopped documents; a `needs_review` "several receipts in one photo" could offer "Split into separate uploads" |
| Triage categories vs category layers | Triage v1 can return `other` but not `retail` or `services`, which have layers since S-7.1; a triage v2 could add them (until then `other` gets no category layer) |
| Private samples in tests | S-7.1's `test_private_eval_samples_validate` skips in Docker because `evals/` isn't mounted in the api container; S-9.1 could mount it read-only |
| Retry extraction | S-7.2 fails a document whose extraction fails the schema after the repair retry; `failed` offers only Replace file, so a "Try again" that re-queues `extract` with the same pages would help |
| Stale invoice after a reprocess stops | S-7.3 replaces a document's invoice when extraction runs again, but if a replaced file then stops (`not_a_bill`, `unclear_image`, `failed`) the earlier invoice row stays; clear it when a document leaves the invoice route |
| Merchant name variants | S-7.3 keeps the first printed name of a merchant; recording other printed forms in `merchants.aliases` would help type resolution (§5.3) and search |
| Provider 400 reasons | S-7.3 testing hit a Claude HTTP 400 whose reason ("input_schema does not support allOf at the top level") was hidden by the provider layer; logging the API error message for 4xx (it describes the request, not the document) would make these one-step fixes |
| Validate earlier invoices | S-7.4 validates new extractions only; invoices saved before it have no `invoices.validation` until reprocessed. A one-off `maintenance` task could validate them (and move failures to `needs_review`) |
| Effective VAT check | S-7.4 checks printed line rates only; a UAE receipt whose `tax_total` is far above 5% of the subtotal (and prints no line rates) isn't caught |
| Admin invoice list | §12 gives admins a read-only Invoices tab; S-8.1 lists the signed-in user's own invoices only. The admin view needs the `admin_spending_*` views (§13) |
| Search line items | S-8.1 searches merchant name, invoice number and order number; searching line-item descriptions ("milk") would need a join or a trigram index |
| Upload e2e expects Processed | `upload.spec.ts` "moves through the stages to Processed" uploads a random-noise PNG, which real triage now (correctly) calls `not_a_bill`; it fails on a stack with a live AI key. Use a fake-AI mode for e2e, or assert on a stopping status |
| TanStack Query | The stack lists TanStack Query but the web app fetches with `callApi` + `useEffect` (S-8.1 follows that); adopt it in one pass if caching or refetching becomes needed |
| Unsaved changes on the detail page | S-8.2 doesn't warn when leaving an invoice with unsaved edits; a "Leave without saving?" prompt would stop lost fixes |
| Corrections history | S-8.2 records every correction but shows only a count; a small "Changes" list on the detail page (field, old → new, when) would help users and the admin's improvement loop |
| Edit extras | S-8.2 shows category and type fields read-only; editing them (GSTIN, TRN, service charge) would let users fix tax-ID and restaurant-charge failures from the page |
| Live review queue | S-8.3 loads the queue once; an invoice that comes back to `needs_review` after "Reprocess with…" shows only after a reload. Listen on `GET /events` and reload the queue |
| Reprocess from the detail page | S-8.3 offers "Reprocess with…" only in the review queue and only for extraction; the detail page and other stages (triage) could use the same `llm_override` |
| Parallel eval runs | S-9.1 runs samples one after another; a `--workers N` option would cut a 150-sample run from tens of minutes to a few |
| Price for every deployment | S-9.1's first run showed the configured triage deployment has no `LLM_PRICES` entry, so its cost shows as "unpriced"; `make check-config` could warn about configured deployments without a price |
| Seed types at start | S-10.1 seeds the registry only with `make seed-types`; the api container could run it after migrations, so a fresh `make up` has types without an extra step |
| Fallbacks for other countries | S-10.1 seeds `generic.{ae,in}.*` only; S-10.2 reads a document from another country with the generic prompt file and records no type version. Seeding `generic.xx.*` would give those invoices a version too |
| Resolve by detection hints | S-10.2 resolves on triage's merchant and platform only; a type's `keywords` and `tax_ids` hints (e.g. a known seller TRN) could break ties or catch merchants triage names oddly |
| New types from the UI | S-10.3 edits existing types only; the admin could create a type (key, display name, category) from the Invoice types tab instead of adding files under `schemas/types/` |
| Enable or disable a type | S-10.3 shows a type's status but can't change it; a Disable / Enable button would let the admin stop a bad type without rolling back every version |
| Edit hints and examples | S-10.3's editor changes the prompt and extension schema only; detection hints, few-shot examples and the model preference are copied from the base version |
| Upload e2e on real triage | `upload.spec.ts` "status chip moves … to Processed" uploads random noise; since triage calls a real model in the dev stack it ends `not_a_bill`, so the test fails. Upload a made-up receipt or stub triage for e2e |
| Re-read after a rollback | S-11.4 rolls a bad type version back for new documents only; invoices already read with it (provisional, untouched) could be re-extracted with the version now in use, as S-11.3 does on switch-on |
| Improvement scores in the UI | S-11.5 stores how a drafted improvement scored against the current version in `eval_scores`; the type's version page could show it (fields right, per-version) beside the background test results |
| Improvement redelivery | S-11.5: if a worker dies after an improvement saved its draft but before it was scored, the redelivered task drafts another version. Harmless (an extra draft), but a check for an unscored newest draft could skip the second call |
| Notification actions | S-11.4's switch-on notice links to the type page for Roll back; notifications could carry an action button that calls the API directly |
| Stale-rate warning | S-12.1 uses a rate up to `FX_MAX_AGE_DAYS` (31) old without saying so; the Exchange rates tab could flag currencies entered by hand whose newest rate is older than a week, and alert the admin when the daily ECB update hasn't run for several days |
| Shared system session helper | S-12.1 borrows `app.registry.admin.system_session` for `fx_rates` writes; it could move to `app.db` now that two modules use it |
| Apply a fix to past items | S-13.2 remembers a recategorised item for later uploads only; the same choice could also move the user's existing items with that description (not those they set by hand) |
| Recategorise when the tree changes | S-13.2 leaves items uncategorised when their category is deleted, and the cache keeps answers given against the old tree; an admin action could re-run categorisation for uncategorised items, or clear the cache after a big change to the tree |
| Purchase type in the UI | S-13.3 returns `purchase_nature` on each line item, but the invoice detail page doesn't show it yet, and the user can't change it by hand |
| Natures when a category changes | S-13.3 sets an item's purchase nature when it is categorised or edited; changing a category's default nature (or renaming Electronics or Appliances) doesn't update existing items until then |
| Overview in the user's time zone | S-14.2 works out "this month", "year to date" and an undated invoice's day in UTC; near midnight a UAE or India user can see the wrong month |
| Flaky e2e: "same image again" | Fails on `main` too: the 16 px test image stops at `unclear_image` before the second upload, so re-uploading it re-runs the original (`RERUN_ON_REUPLOAD`) and replies `stored`, not `duplicate`; the test needs an image that passes quality, or to upload both copies together |
| E2e needs stubbed triage | "Status chip moves to Processed" fails locally when `.env` points triage at a real model, which calls random noise "Not a bill"; `make e2e` could run the stack with recorded triage answers |
| View-as end when a session expires | S-15.2 writes `view_as.end` on Exit, sign-out and a new sign-in; a session that simply expires leaves only the start entry |
| Admin e2e expects "Coming in" | `admin.spec.ts` expects the placeholder after a new user's first sign-in, but they now land on the real Overview (S-14.2); fails on `main` too |
| Flaky e2e: invoice list "Clear filters" | `invoices.spec.ts` sometimes keeps the Status filter after "Clear filters" when the search is typed straight away (search delay vs. navigation); seen once in S-15.2, passes on repeat |
| Coarser batch rows | S-14.3 shows one batch per upload request; many small uploads in a row could be grouped by time on the Upload tab |
| Upload queue across pages | S-16.2's Scan uploads keep going if the user leaves the page, but their progress bars are lost; a queue held by the app shell could show them on every tab |
| Flaky e2e: batch counts | `upload.spec.ts` "uploading 10 files" reads "Unclear image N" while the counts are still moving and sometimes sees fewer than 10; fails on `main` too (3 of 6 runs in S-16.2). It could wait for the batch to finish before reading |
| E2e duplicate test after triage | `upload.spec.ts` "the same image again shows 'Already uploaded'" gets "stored": its first upload stops as `not_a_bill` with real triage, and a stopped file uploaded again runs again (S-6.3); fails on `main` too (seen in S-16.3) |
| API tests read the dev `.env` | An https `APP_BASE_URL` in `.env` (phone hostname) made every signed-in API test fail; S-16.3 pins it in `tests/conftest.py`. Other `.env` values could leak into tests the same way; conftest could start from `.env.example` |
| Skipped files the browser refused | S-17.1 lists a batch's skipped files from the server, but a file the Upload tab refuses before sending (over 25 MB), or one rejected before the batch exists (the first files of a folder, sent until one is stored), shows only in the upload rows, not on the batch |
| ZIP in "These are one invoice" | S-17.1: a ZIP among combined photos gets the generic "not a supported file type"; a message saying to upload the ZIP on its own would be clearer |
| Merge before extraction | S-17.3 merges once both photos are extracted, so each merged photo costs one extraction call that is thrown away. A reference number in triage would let strong matches merge before extraction |
| Split from more places | S-17.3 offers "Split" only in the batch view, and it splits off every merged part. The document panel and invoice detail could offer it too, and split off one part |
| Duplicate check after an edit | S-17.4 checks for near-duplicates when the pipeline finishes; an invoice the user edits (e.g. fixes the invoice number) isn't checked again, so a match made by the edit goes unnoticed |
| Merchant aliases in duplicate checks | S-17.4 needs the same merchant row; "Amazon.ae" and "Amazon" (or the same shop read under two countries) aren't matched. Merchant aliases could join them |
| Screenshot counts again when its invoice stops counting | S-18.1 counts a replaced order screenshot again only when the invoice's document is deleted; if that invoice is merged, marked a duplicate, or re-read with another order number, the screenshot stays replaced. Re-check the link when a document leaves `processed`/`needs_review` |
| Screenshot link after an edit | S-18.1 matches order numbers when the pipeline finishes; fixing an order number on the detail page doesn't link or unlink a screenshot |
| Screenshot rule in merchant and generated prompts | S-18.1 adds "ignore the status bar and app chrome" to the generic prompt (v3) only; the seeded merchant types and the type generator's `type_prompt.md` don't have it yet (S-10.4 could add it) |
| Payment proof link after an edit or deletion | S-18.2 matches proofs when a document finishes; editing an invoice's amount, date or merchant doesn't link or unlink a proof, and a proof whose invoice is deleted counts again without looking for another invoice |
| Cross-currency payment proofs | S-18.2 compares amounts only in the same currency; a card payment in AED for an INR bill (or the reverse) isn't linked. The AED amounts with a wider tolerance could match them |
| Payment rule in merchant and generated prompts | S-18.2 adds how to read a payment confirmation to the generic prompt (v4) only, like the screenshot rule of S-18.1 |
| Link a payment proof by hand | S-18.2 links proofs automatically only; a "Link to invoice" / "Unlink" action on the detail page would fix a wrong or missed match |
| Show and fix products on the detail page | S-19.1 matches line items to products in the background only; the invoice detail page doesn't show an item's product or pack size, and a wrong match can't be changed or split by hand |
| Product matching at scale | S-19.1 loads every product key into memory for rapidfuzz on each run; fine for 1–10 users, but a large catalogue would want a pg_trgm prefilter |
| Backfill skips settled invoices | `make match-products` revisits every invoice with a line still without a product, including fee, service, dining and travel lines that never get one |
| Demo products outlive the demo | S-19.2 matches demo line items to products; `make clear-demo` removes demo users and merchants but leaves those global products (and their aliases) behind |
| Recurring detection right after a purchase | S-19.2 marks recurring products nightly only; a new purchase that completes the pattern shows as recurring the next morning |
| Warranty defaults per user | S-20.1 reads category defaults from `WARRANTY_DEFAULT_MONTHS` for everyone; architecture §12 puts warranty defaults on each user's Settings tab |
| Assets tab while viewing as a user | Architecture §12 shows admins the Assets tab (payment type only); S-20.2 leaves it closed during "view as" until an `admin_spending_assets` view exists |
| Photo files of dropped lines | When an edit deletes a line, or a re-read has no line with that number, its `asset_photos` rows go but the files stay under the document's folder until the document is deleted |
| Brand and model on line items | Architecture §16 lists `line_items.brand` and `model`; nothing extracts them yet, so the Assets tab shows the matched product name instead |
| Product name casing | S-19.1 title-cases product names word by word, so units and codes read oddly on the Recurring tab ("Vitamin D3 1000Iu", "Ors 4S") |
| Consumables beyond groceries | S-21.1 counts every `consumable` line, so fuel ("Super 98", "Petrol") sits in the monthly figure and tops "Bought regularly"; a groceries-only filter or a split by category would separate them |
| Provider aliases for contracts | A contract joins its provider's subscription by the same merchant resolution as invoices (normalised name + country). "Etisalat by e&" on a contract and "Emirates Telecommunications" on its bills become two merchants; today the user fixes it by editing the contract's provider. Merchant aliases (§16 `merchant_aliases`) would join them on their own (S-21.4) |
| Contract eval set | Triage v2 (`contract`) and `contracts/v1` have recorded test fixtures only; add labelled contract and T&C-leaflet samples to `evals/` and compare triage v1 with v2 (S-21.4) |
| Em dashes in UI copy | About 40 older UI strings still use "—" (e.g. `lib/upload.ts`, `lib/batches.ts` failure reasons and empty placeholders); replace with a plain dash or reword, and update the tests that assert the text (found in S-21.4) |
| Travel eval set | Triage v3 (boarding pass) and `travel.v1` have recorded test fixtures only; add labelled e-tickets, hotel bookings and boarding passes to `evals/`. The scorer compares list fields (segments, passengers) as a whole; per-item scoring would show which segment was misread (S-22.1) |
| Credit notes by original invoice number | S-22.2 links a refund to its purchase by booking reference or order number. A shop credit note that prints only the original invoice's number isn't linked (it still counts as a negative); an `original_invoice_no` base field (base v2) would link it |
| Refund eval set | `refund` documents (travel cancellations, shop credit notes) have recorded test fixtures only; add labelled samples to `evals/`, checking `supplier_references` and segment `pnr` on booking-site invoices (S-22.2) |
| Regroup trips after an invoice edit | S-22.3 groups trips when a document finishes or is deleted, and nightly. Editing an invoice's date or amounts moves it between trips only at the next nightly run; regrouping right after the edit would show it at once |
| Make or delete a trip by hand | S-22.3 trips come from flight and hotel bookings. A road trip with no booking can't be made by hand, and a trip whose items were all taken out is only hidden, not deleted |
| More airports | `app/trips/airports.json` maps about 120 airport codes to cities; an unknown code shows as printed ("XQZ"). A fuller table, or the hotel or invoice city as a fallback, would name more trips (S-22.3) |
| Repair the end-to-end suite | S-24.1 fixed the `input[type=file]` locators (upload, viewer) and the stale "Coming in" checks (admin). Left, as of 2026-12-22: two upload tests (status chip reaches Processed, "Already uploaded") expect the old stub pipeline, but `make up` runs real triage, which calls a random-noise PNG "Not a bill"; they need a fake-AI mode for e2e or a real invoice image. "Lists, searches, filters and sorts invoices" passes alone but fails in the full parallel run (3 rows expected, 1 seen after "Clear filters"), so another spec using the E2E user interferes. Then run `make e2e` in CI or before each merge |
| Three-letter months in dates | `formatInvoiceDate` uses en-GB, which writes September as "Sept" ("22 Sept 2026") while chart labels say "Sep"; seen on the Insights merchants list (S-23.1) and everywhere dates show |
| Dining share by line | S-23.1 counts a dining bill in full and others not at all; a grocery bill with a cafe meal on it could add its dining lines' share instead |
| Line-level GST when no total split is printed | S-23.2 shows an Indian invoice's tax as "GST, not split" unless the type extension prints `cgst`/`sgst`/`igst`; lines' `tax_type` ("CGST+SGST") or the GSTIN state codes could split it |
| Tax paid in the demo PDFs | Demo Indian tax invoices now carry a GST split (S-23.2), but their PDFs still print one tax line |
| Validation errors without input everywhere | S-24.1 drops `input` and `ctx` from every 422 so a pasted card number or password is never repeated. Web forms still show a generic "Check the form" for 422; field-level messages could map `loc` to the field |
| Accounts suggested from invoices | Invoices already read `card_last4`; S-24.1 could offer "Add ENBD ••4821?" when an unknown card shows up on an invoice, before statements arrive |
| Retry "password needed" documents after saving a password | S-24.2 unlocks new uploads only; documents already at `password_needed` for that bank could be queued again when a matching password is saved (S-24.3 adds the per-document prompt) |
| Bank or account choice at upload | §9.2 names the user's upload choice as a way to know the bank; S-24.2 reads it from the file name only, then tries the user's other saved passwords. A picker on the upload screen would make it exact |
| More bank short names | `app/passwords/banks.py` knows short names of common UAE and Indian banks (ENBD, FAB, HDFC…); a bank it doesn't know matches only by its full name in the file name |
| Generate statement types | S-25.1 records proposals for bank statement types (`emiratesnbd.ae.credit_card`) but holds generation: the generator and the background test check invoices. Once S-25.3 adds the balance checks, let the generator draft statement types and test them with those checks as validators (§5.4) |
| Re-route statements parked before S-25.1 | Statements uploaded before S-25.1 stay `processed` with "Statements supported in M6"; a one-off script, or a "Read again" action, could send them back to `triage` so they are matched to their accounts |
| Proxy connection resets | Seen once on 2026-12-22 during S-24.2's e2e run: the web app's `/api` pass-through logged `Failed to proxy http://api:8000/passwords Error: read ECONNRESET` and the page showed "Something went wrong". Not reproduced (24 requests at uvicorn's 5 s keep-alive boundary). If it comes back, try uvicorn `--timeout-keep-alive` above the proxy's idle timeout |
| Re-read only the failed pages | S-25.2 reads every page again when one page hits a rate limit or fails; page answers could be kept until the statement is saved, so a retry reads only what's missing |
| Keep transaction links when a statement is read again | S-25.2 deletes and re-inserts a statement's transactions on a re-run; once invoices, transfers or overrides point at them (S-27, S-28), match the new rows to the old ones (date, amount, description) and keep their links |
| Photographed statements | S-25.2 labels every part "Page i of n"; photos of a statement that overlap repeat rows that are dropped only when a printed balance shows them to be the same |
| Approve a statement as is | S-25.3 leaves a statement that can't reconcile (a bank's odd totals) in `needs_review`; an "Approve as is" on its review screen, like the invoice review queue's, would accept it without changing a value |
| Statements needing review in a list | S-25.3 links a statement's review screen from its document panel only; the Accounts and statements tab (S-29.2) could list the ones that don't add up |
| Keep review edits when a statement is read again | Reading a statement again replaces its rows, losing what the user fixed on the review screen; `statement_corrections` could be applied again to the new rows |
| Old Excel `.xls` statements | S-25.4 reads CSV and `.xlsx`; HDFC and SBI still export the old binary `.xls`, which needs `xlrd` (one more dependency) to read |
| Spreadsheet statement row view | S-25.4 shows "no page to show" next to a CSV/XLSX statement's rows; the review screen could show the file's own row (its line number is known) instead |
| Spend ledger skips repeated rows | S-25.5 marks a row an earlier statement already printed (`transactions.duplicate_of_id`); the ledger, transactions list and matching (S-28.1, S-29.1, S-29.3) must leave those rows out |
| Undo a wrong overlap match | S-25.5 matches repeats automatically; two genuinely separate equal transactions on different statements' overlapping days can't be told apart yet, and the review screen could offer "Not a repeat" |
| Foreign currency and instalments in CSV/XLSX | S-25.6 reads the original amount, currency, rate, fee and "n/N" from PDF rows; the `statement_columns` mapping (S-25.4) has no such columns yet, so spreadsheet rows only get instalments from their description |
| Spend ledger uses `counts()` | S-25.6 adds `app.statements.special.counts()` (no repeat, no reversal pair, no linked instalment or plan booking); S-29.1's ledger should build on it rather than restate the rules |
| Undo a wrong instalment or reversal link | S-25.6 links instalments and reversals automatically; the review screen could offer "Not this purchase" / "Not a reversal" |
| Rename a transaction's merchant | S-26.1 names merchants by rules, cache and AI only; the transactions list (S-29.3) could let the user rename one, kept as a per-user override for that text (like `user_category_overrides`) |
| UAE instant transfers and more bank formats | S-26.1 parses POS, UPI, NEFT, IMPS, RTGS and ATM; UAE Aani/IPP instant transfers, `FT`/`TT` remittances and cheque rows fall through to the AI as plain text, and could get rules once real samples show their layouts |
| Admin edits to the merchant cache | `merchant_aliases` keeps the first AI answer for a text forever; the admin could correct a wrong answer, or clear it so it's asked again |
| Grow the brand list from the cache | S-26.1's `rules.json` lists ~80 UAE and Indian brands; the most frequent AI answers in `merchant_aliases` could be reviewed and added to a v2 rules file |
| Change a transaction's type or category by hand | S-26.2 sets them from rules, the cache and the AI only; the user could change them on the statement review or transactions list, with the choice remembered per merchant for that user (like `user_category_overrides` for line items) |
| Unaccounted cash in "view as" and other tabs | S-27.4 adds "Cash (unaccounted)" to the user's Overview only; the admin's "view as" (no access to transactions), Insights, Recurring and Trips pick it up when they read the spend ledger (S-29.1) |
| Refunds linked to their credits | S-28.1 matches invoices only to debits; a refund or credit note could be matched the same way to the card's credit row, so the spend ledger shows the refund once |
| Payment references as a matching signal | S-28.1 scores amount, date, merchant and card; a UPI reference or `channel_ref` printed on both a payment proof and the bank row would tie them for certain |
| Resolve chains of equal charges | S-28.1 only suggests when two same-amount charges at one merchant fall inside each other's 5-day window (fuel a few days apart); an invoice whose only possible charge is taken by a certain link could then be linked too |
| Suggest split charges | S-28.2 links a charge to several invoices by hand only; the engine could suggest a charge whose amount is the sum of two or three same-merchant invoices a few days before it (split shipments) |
| A split charge in the demo statement | The demo card statement has no charge covering two invoices; one (two Amazon.ae orders charged together) would show S-28.2 without uploading anything, once the demo's link-rate test allows for it |
| Isolate the e2e tests | Pre-existing on main (seen while testing S-28.2): `invoices.spec.ts` "lists, searches…" expects 3 rows but parallel tests that approve or fix the same e2e user's invoices change them, and the two `upload.spec.ts` live-status tests depend on the running worker reading the test image as a bill (it says "Not a bill"). Each spec could get its own seeded user and a mocked triage |
