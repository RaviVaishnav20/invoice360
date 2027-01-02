# Backlog

These are ideas that were discussed but not scheduled. Claude Code adds a line here when something
comes up during a story that's outside its scope.

| Idea | Notes |
|---|---|
| Forwarding inbox | One shared mailbox (`invoices+<user>@…`) read over IMAP, for people who don't use Gmail |
| Outlook / Microsoft 365 connection | Same approach as Gmail, using Microsoft Graph |
| Cloud deployment | Azure Container Apps + Azure Database for PostgreSQL + Blob Storage; Gmail push via Pub/Sub instead of polling |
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
| Spend ledger skips repeated rows | S-25.5 marks a row an earlier statement already printed (`transactions.duplicate_of_id`); the ledger, transactions list and matching (S-28.1, S-29.1, S-29.3) must leave those rows out. Matching and the ledger do (S-29.1 reads `spend_status`, which excludes them); the transactions list (S-29.3) still must |
| Undo a wrong overlap match | S-25.5 matches repeats automatically; two genuinely separate equal transactions on different statements' overlapping days can't be told apart yet, and the review screen could offer "Not a repeat" |
| Foreign currency and instalments in CSV/XLSX | S-25.6 reads the original amount, currency, rate, fee and "n/N" from PDF rows; the `statement_columns` mapping (S-25.4) has no such columns yet, so spreadsheet rows only get instalments from their description |
| Spend ledger uses `counts()` | S-25.6 adds `app.statements.special.counts()` (no repeat, no reversal pair, no linked instalment or plan booking); S-29.1's ledger should build on it rather than restate the rules. S-29.1 reads `spend_status` instead, which `status_of` already sets with the same rules (and the exclusions), so the view restates nothing |
| Undo a wrong instalment or reversal link | S-25.6 links instalments and reversals automatically; the review screen could offer "Not this purchase" / "Not a reversal" |
| Rename a transaction's merchant | S-26.1 names merchants by rules, cache and AI only; the transactions list (S-29.3) could let the user rename one, kept as a per-user override for that text (like `user_category_overrides`) |
| UAE instant transfers and more bank formats | S-26.1 parses POS, UPI, NEFT, IMPS, RTGS and ATM; UAE Aani/IPP instant transfers, `FT`/`TT` remittances and cheque rows fall through to the AI as plain text, and could get rules once real samples show their layouts |
| Admin edits to the merchant cache | `merchant_aliases` keeps the first AI answer for a text forever; the admin could correct a wrong answer, or clear it so it's asked again |
| Grow the brand list from the cache | S-26.1's `rules.json` lists ~80 UAE and Indian brands; the most frequent AI answers in `merchant_aliases` could be reviewed and added to a v2 rules file |
| Change a transaction's type or category by hand | S-26.2 sets them from rules, the cache and the AI only; the user could change them on the statement review or transactions list, with the choice remembered per merchant for that user (like `user_category_overrides` for line items) |
| Unaccounted cash in "view as" and other tabs | S-27.4 adds "Cash (unaccounted)" to the user's Overview only; the admin's "view as" (no access to transactions), Insights, Recurring and Trips pick it up when they read the spend ledger (S-29.1). S-29.1 moved it into the ledger; "view as" gets it with S-29.4 |
| Refunds linked to their credits | S-28.1 matches invoices only to debits; a refund or credit note could be matched the same way to the card's credit row, so the spend ledger shows the refund once |
| Payment references as a matching signal | S-28.1 scores amount, date, merchant and card; a UPI reference or `channel_ref` printed on both a payment proof and the bank row would tie them for certain |
| Resolve chains of equal charges | S-28.1 only suggests when two same-amount charges at one merchant fall inside each other's 5-day window (fuel a few days apart); an invoice whose only possible charge is taken by a certain link could then be linked too |
| Suggest split charges | S-28.2 links a charge to several invoices by hand only; the engine could suggest a charge whose amount is the sum of two or three same-merchant invoices a few days before it (split shipments) |
| A split charge in the demo statement | The demo card statement has no charge covering two invoices; one (two Amazon.ae orders charged together) would show S-28.2 without uploading anything, once the demo's link-rate test allows for it |
| Isolate the e2e tests | Pre-existing on main (seen while testing S-28.2): `invoices.spec.ts` "lists, searches…" expects 3 rows but parallel tests that approve or fix the same e2e user's invoices change them, and the two `upload.spec.ts` live-status tests depend on the running worker reading the test image as a bill (it says "Not a bill"); seen again in S-30.2, with `transactions.spec.ts` on phone finding its transfer marked "probably to your own account" instead of paired. Each spec could get its own seeded user and a mocked triage |
| Ledger FX tolerance from the setting | The `spend_ledger` view (S-29.1) treats links covering all but 4% of an invoice as paying it all, through the AED amounts; that is `MATCH_FX_TOLERANCE`'s default, written into the view. A changed setting isn't followed until the ledger becomes a materialised table worked out in Python |
| Statement merchants as merchants | S-29.1 shows a statement-only merchant by its printed name, joined to an invoice merchant only when the names match exactly (case aside); the merchant names S-26.1 gives could be linked to `merchants` rows (with aliases), so "Carrefour" and "Carrefour Hypermarket" are one |
| Date range on the Accounts tab | S-29.2's tab always shows the last 12 months; `GET /accounts/summary` already takes `date_from` and `date_to`, so the tab could get the Overview's range picker |
| Cash receipts under the account they were withdrawn from | "Paid from" (S-29.2) puts cash-paid invoices under "Cash"; the money came out of a bank account by an ATM withdrawal, so they could be shown under that account, as the cash pool (§10.3) already ties them to the month's withdrawals |
| Merchant rules in Settings | S-29.3 creates and updates "Always treat this merchant as…" rules from a transaction; Settings could list them and delete one (its rows would then be classified again) |
| API reload stuck on open event streams | In `make up` the API's `--reload` waits for open `/events` streams to close ("Waiting for connections to close") and answers nothing meanwhile (seen in S-30.2); `--timeout-graceful-shutdown` in the API's command would bound the wait |
| Retry a failed quick read | S-31.2 marks a page's labels `failed` when the `email_label` call fails, and the page then shows without labels; the review screen could offer "Read again" to queue `google.label_page` once more |
| Group an order across pages | S-31.3 groups emails with the same order number or PNR only within one page of 50; an order whose invoice was on an earlier page (or already processed) could mark its later shipping or payment emails as part of a known order |
| AED amounts on the Email tab | S-31.4 shows each email's amount in the currency the email states (the quick read has no exchange rate); an INR or USD bill could show its AED amount first, from the day's rate, as the rest of the app does |
| Show a search's earlier pages | S-31.4 shows the newest page of a search; once S-31.5 adds "Next 50", going back to an earlier page of the same search could help when an email was missed |
| Sender rules by domain | S-31.5 matches a rule to one sender address; a rule for a whole domain (`noon.com`) could cover senders that use several addresses, with care for domains that also send promotions |
| Manage sender rules in Settings | S-31.5 sets a sender rule from a row's menu and undoes it from the notice that follows; a list in Settings could show every rule and remove one later (`GET /mail/sender-rules` and `DELETE` exist) |
| Ask before leaving undecided emails | S-31.5 lets "Next 50" move on with emails neither processed nor skipped; they stay undecided and can show again in a later search. The screen could offer to skip them first |
| E2E suite needs a clean, warm stack | Seen in S-31.5: the full `make e2e` run right after `make up` fails many sign-ins (the dev server compiles `/overview` past the 5 s wait with 5 workers), and repeated runs on the same dev database leave state behind (notification counts, uploads) that later runs trip over. Warm the pages first and reset the e2e users' data in `seed-e2e` |
| Score statements in `make eval` | S-33.1's `make eval-all` covers triage, extract and validate for invoices; statements (transaction recall and precision, balance check, §17) aren't scored yet, and `statement.expected.json` labels are ignored |
| Gate automatic switch-ons on reviewed invoices too | S-33.1 gates only the admin's Activate; versions switched on automatically (background test S-11.3, improvements S-11.5) keep their own checks, which don't use the type's other reviewed invoices |
| Show users their own AI budget | S-33.2 tells a user by notification when their budget is reached; Settings could show how much of this month's budget is used, and paused documents could offer "Process now" for one that matters |
| Cost for calls logged without a price | S-33.2 counts calls of a deployment missing from `LLM_PRICES` with no cost (the page says how many); a command could fill in their cost once the price is added, from their stored tokens |
| Show the last backup in the admin console | S-33.3 logs each backup in the `worker-maintenance` logs only; the admin console could show when the last one was made, its size, and a warning when `BACKUP_KEY` is unset or a backup failed |
| Keep more than one backup | S-33.3 keeps only the latest file, as asked; a data loss noticed after the next weekly run would already be in it. A rotation (for example the last 4 weekly files) would cover that |
| Warranties in the admin's export | §13 lets the admin see warranties, but there is no `admin_spending_warranties` view, so S-33.4 leaves them out of the admin's spending export; a view (migration) would let it add the sheet |
| E2E without real AI | `make e2e` runs against the dev stack; when Foundry is configured in `.env`, uploads go through real AI triage (real cost) and a random test image is "Not a bill", so the upload, invoice and transaction specs fail (8 failures on `main`, seen in S-33.5). E2E needs the stub stages, e.g. a flag the API reads, or its own stack without Foundry settings |
| Rate limits behind a direct `localhost:3000` | S-33.5 takes the client IP from the last `X-Forwarded-For` entry. Through Caddy or the tunnel that's the real client; a request sent straight to `localhost:3000` can set it, so local scripts can dodge the IP limits (the port is bound to 127.0.0.1) |
| "Don't count" an invoice | Asked at the start of S-34.1: Delete is enough for now. A user-set "leave it out of totals" that keeps the file (from the queue and the detail page) would need a flag the totals read, like `counts_in_totals` |
| Line prices in app-written order-confirmation types | Seen in S-34.3: the type the app wrote for Flipkart order confirmations (`flipkart.in.order_confirmation`, `generated`) asks for each item's description and quantity but not its price, and says not to infer prices from the total. S-34.3 prices a one-item order from its total; an order with several items stays without prices. If those confirmations print a price beside each item, a new version of the type (and the type generator's guidance) should read it |
| Insights and Recurring follow the Overview filters | Asked at the start of S-34.4: the filters (transfers, accounts, categories, merchants) apply to the Overview and its "Paid from" only. Insights (dining, merchants, tax) and Recurring read the same ledger and could take the same `exclude_*` parameters |
| Saving from the prompt opens the bank's other waiting files | Seen in S-34.5: saving a password in Settings queues the user's "password needed" documents again, but saving one with "Save for this account or bank" in a document's prompt opens only that document. Another statement from the same bank, waiting too, could be queued again in the same way |
| Parallel `make e2e` under load | Seen in S-34.5: with another Docker project running (load average 12–18), the e2e user's first `/overview` after sign-in takes more than the 5 s the specs wait, and most specs fail at sign-in; `--workers=1` passes. The sign-in helper could wait longer for the shell, or the warm-up could load `/overview` as the e2e user too |
| Select every row matching the filters | S-34.6 ticks the rows of the page shown (up to 50); a "Select all N matching" could act on every page of a filtered list at once, with the count in the question |
| Retry several stopped documents at once | S-34.6 deletes or approves ticked rows; documents stopped at `failed` or `unclear_image` are fixed one at a time from the document panel. A "Try again" for the ticked ones could queue them together |
| Split a yearly statement by text before reading it | S-34.7 cuts a PDF of joined statements after every page is read; telling the months apart from the text layer first could show progress per month, and let a user drop months already uploaded before paying for their pages |
| Open a statement's review screen at its own pages | S-34.7 saves a joined PDF's months as statements of their own, but each review screen's viewer still shows the whole PDF from page 1; it could open at the month's first page |
| E2E: upload pipeline tests fail on main | Seen while testing S-34.10, the same on `main`: in `e2e/upload.spec.ts`, "the status chip moves through the stages to Processed" ends at "Not a bill", and "the same image again shows 'Already uploaded'" gets `stored` instead of `duplicate` |
| Next to fix on Transactions | S-34.10 offers Next to fix on an invoice opened from the Invoices list (an Overview row's list included); the Transactions list could step through its rows still to sort the same way |
| Split invoice PDFs longer than the invoice page limit | S-34.11 splits a PDF of several invoices only up to `PDF_MAX_PAGES` (30), since triage sees only the first 5 pages of a longer one; a long order PDF of many one-page invoices still fails as "PDF has too many pages" |
| Tune receipt detection on real photos | S-34.12 finds receipts' paper outlines with thresholds tuned on made-up photos only (receipts on a dark table); with real photos of several receipts in `evals/private/`, check light tables, shadows and receipts touching, and add a case to `make eval` |
| Keep a cropped PDF page's text | S-34.12 reads a receipt cropped from a digital PDF page from its image only; the text layer inside its box could be kept with PyMuPDF's clip |
| Read repeat banks' PDF statements by code | Suggested with S-34.24: like the CSV layouts of S-25.4, save a bank's PDF column positions (word coordinates) once and read its later statements without an AI call, checked by the balance checks |
| Sort on phones | S-34.13 sorts tables by their column headers, which show only on wider screens; on a phone the card lists keep the URL's sort but have no control to change it (a "Sort by" select above the list) |
| Merge products that now share a stem | S-34.16 matches "Tomato" and "Tomatoes" as one product from now on; two products saved as separate ones before it stay apart until their lines and aliases are pointed at one |
| Drop the unused top merchants from Insights' API | S-34.17 took Top merchants off Insights (the Overview has it); `GET /insights/merchants` still works out and returns the top 10, which nothing reads now |
| Transfer signals for merged accounts | S-34.18 keeps a merged account's last 4 as an alias for matching statements only; transfer pairing (`shows_digits`) and probable-transfer hints still look at the account's own last 4, so a later transfer naming the alias digits isn't recognised as the kept account |
| Merge archived accounts | S-34.18 offers the merge on the Accounts tab, which lists active accounts only; an archived account can be merged after restoring it |
| Fix the flaky e2e specs | Found with S-34.18: a full `make e2e` fails 8-13 tests that pass in other runs, on `main` too (upload status chip, 'Already uploaded', transactions reclassify, sorting, scan, split-order, statement-parts, view-as); mostly timeouts while the worker is busy |
| Read lender loan statements | S-34.19 finds loans in bank statement rows only; a lender's own loan statement (PDF: principal, interest, balance, tenure) isn't read yet, so the amount left is before interest |
| Split EMIs into principal and interest | S-34.19 shows what is left of a loan's amount before interest; with the rate and tenure known, each EMI could be split and the true balance shown (and interest counted if the user wants) |
| Read old boarding passes again | S-34.20 reads boarding passes and itineraries as travel records from triage v6 on; ones uploaded before stay `not_a_bill` until replaced or uploaded again. A one-off "triage `not_a_bill` documents again" command would bring them in |
| Cancelled flights on Travel | S-34.20 lists every segment of a flight ticket, even when a refund later cancelled the booking; a fully refunded booking's flights could be hidden or marked cancelled |
| Train and bus in the demo data | S-34.35 added no train or bus booking to `make seed-demo` (the demo plan is drawn from one random sequence, and its tests pin the totals); its Uber rides do show as cabs after `make sync-flights` |
| Read old cab receipts again | A ride app receipt read before S-34.35 is a cab ride by its merchant, with no city, pickup or drop-off until read again by hand; a one-off command could read them again with travel layer v4 (AI cost) |
| Metro, ferry and car rental on Travel | S-34.35 covers trains, buses and cabs; metro top-ups, ferries and car rentals aren't journeys |
| Station codes outside India | `app.trips.places` knows Indian railway station codes only; elsewhere a train's place is read by its city name |
| Travel record eval set | Triage v6's `travel_record` and `travel_record/v1` have recorded test fixtures only; add labelled boarding passes, itineraries and airline emails to `evals/` |
| Region rules for a contract picked on upload | S-34.21 skips triage for a file the user says is a contract, so its terms are read without a country's date rules (`no_region`); the user's `home_country` could stand in |
| Fake AI in the e2e stack | `make e2e` sends triage and extraction to the real Foundry models from `.env` (an upload of random pixels is really classified), so specs that go past the quality gate cost AI calls and can only check that a result arrives. A provider answering from recorded fixtures when `E2E_STACK=true` would make them exact |
| Save a statement when one page is refused for good | S-34.23 fails the whole document when a page is still refused after the requeues (and the fallback, when set); the pages read could be saved, the refused page named on the review screen, and the statement left `needs_review` |
| Text-first for borderless tables | S-34.24 takes only ruled tables as markdown tables; borderless ones are sent as column-aligned text. PyMuPDF's `pymupdf_layout` package, or a column finder of our own, could turn them into tables too |

From the full scan of 2026-12-27 (each needs its own story):

- Run the web app as a production build (`next build` + `next start`), not `next dev`, for the tunnel.
- Widen `llm_calls.prompt_version` (64): long type keys lose the call's cost row (6 lost so far).
- Celery: cap redeliveries of a task that kills its worker, and add task time limits.
- One bad email (over 8 MB, or with a NUL) blocks its account's Gmail sync.
- A corrected exchange rate doesn't reconvert a contract's fee in AED (found with S-34.26).
- Statements that print only 2 card digits (SBI Card) get no account.
- A refused scan loses its photos; a stale invoice form can overwrite newer data; live status and
  Gmail reading stop after one failed request; sign-out can fail silently.
- `.gitattributes` with `* text=auto eol=lf`: `make lint` fails on Windows checkouts.
- PostgreSQL's detail line ("Failing row contains (…)", a duplicate key's value) is still in a
  database error's text, so an uncaught one can put document values in the API or worker log; strip
  it in a log filter (found with S-34.27).
- Flight tickets from Gmail stop at review for two harmless reasons: the email prints no invoice date
  (use the date it was sent), and INR on a booking read as from the UAE (found with S-34.28).
- On Amazon.in credit notes the AI sometimes reads the original invoice number as the note's own, or
  a wrong tax total. Two notes of one order then look like copies; read both from the text layer
  (found with S-34.34).
- Travel map: a cab ride whose receipt gives only a country has no bubble; place it on the
  country. And a year slider that plays the journeys in order (found with S-34.37).
- The live stack's dev server can keep serving browser scripts built from older code after a pull
  (hydration errors showing classes from two stories back). Find out whether the build cache kept
  in the `.next` volume is the cause, and run the live stack on a production build (found with
  S-35.3).
- Nothing in the app ever sets the `dark` class, so the dark theme is never seen: a switch in
  Settings, or following the system setting (found with S-35.4).
- A field or an outline button directly on the page has no fill and looks sunk next to one on a
  card; give controls a fill of their own (found with S-35.4; planned in S-35.8).
- In one full `make test` run, 56 tests of `tests/test_admin_spending.py` errored in setup and the
  rest passed; the file passes when run alone. Find what an earlier test leaves behind (found with
  S-35.4).
- Recheck L4 (per-user locks held during AI calls) from the code review of 2026-12-31.
- Deleting invoices and documents can't be undone: keep them for a while and offer "Undo" (UX check
  of 2026-12-31).
- Trips are on Insights, away from the journeys on Travel: show them on Travel too, or move them
  (UX check of 2026-12-31).
- Read the printed time on invoices and receipts (a new base schema version), so the near-duplicate
  check can tell two equal purchases on one day apart by time, not only by line items (S-36.4).
- `merchant_categories` is still a global cache keyed by merchant names, which for transfers can
  be a person's name: make it per user like `merchant_aliases` (S-36.7).
- A generated type waiting in `approval` could switch on by itself once a second user's sample
  arrives, instead of waiting for the admin (S-36.7).
- A Gmail search over the AI budget shows "Couldn't sort these emails"; say the budget is used up
  instead (S-36.7).
- The full `make e2e` run fails 7 phone tests that pass on their own (back-to-origin, mark-receipts,
  password-source, split-order, statement-parts). The Upload panel lists the 20 newest batches, and
  the batches the upload tests add during the run push the seeded ones off that first page. The
  tests should open their seeded document by address, or the seed should reload before each spec
  (S-36.8).
- The Chromium seccomp profile (`infra/chromium-seccomp.json`) is Docker's default of 2027-01; take
  Docker's new default and add `chroot`, `clone`, `setns`, `unshare` again when Docker changes it
  (S-36.8).
- Recurring spend (`recurring.utc_today`) and the reminders still count days in UTC; they could take
  the user's `X-Time-Zone` as the Overview and card due dates do (S-36.10).
