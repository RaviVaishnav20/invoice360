# M9 - Feedback from live use

**Goal:** fix what got in the way once real bills from Gmail, UAE and Indian shops and bank
statements were in the app: removing an invoice from the review queue, knowing which password a
locked PDF needs, prices on Indian assets, and an Overview that can leave things out.

**Demo at the end:**
- From the review queue, an unwanted invoice is deleted without leaving the queue.
- A "password needed" PDF from Gmail shows the email it came from (sender, subject, date).
- An SSD bought on Flipkart shows its price on the Assets tab, in AED with the INR amount next to
  it.
- On the Overview, own transfers, one bank account and one category are left out, and every
  figure on the page changes to match.
- A statement stuck at "Password needed" opens by itself once its bank's password is saved in
  Settings, or with a saved password picked from the upload row.
- On the Invoices tab, filtering by Failed shows the stopped documents, and three ticked rows are
  deleted at once.
- A yearly card statement of 60 pages, twelve months joined, becomes twelve statements with their
  own balances.
- A noon PDF with four invoices, one per page, becomes four invoices; a photo of three receipts
  becomes three.
- Every table sorts by a click on a column; Assets has filters.
- An email saved as PDF from the browser is read, not stopped as "unclear image".
- Email review goes back with "Previous 50".
- Recurring lists the groceries bought often and their spend by category.
- Insights is a one-screen visual report that repeats nothing from the Overview.
- Two accounts that are really one are merged, and the one left is renamed.
- Personal loans found in bank statements show paid, left and closed.
- Travel lists every flight since 2017 with route, airline and travellers.
- An upload can say what the file is; Groww and UAE broker reports become an Investments page.
- A one-year statement is read; digital statements are read from their text.

---

## E34 - Feedback from live use

### S-34.1 Delete an invoice from the review queue
**Depends on:** none · **Size:** S · **Refs:** §4.1 (detail page, review queue), §12

**Story:** As a user, when a "needs review" notification brings me to an invoice I don't want
(for example a card bill payment, or a bill imported twice), I want to delete it from the review
queue instead of only "Approve as is" or "Reprocess".

**Tasks**
- [x] The review queue offers **Delete invoice** next to "Approve as is" and "Reprocess with…",
  with the same question the detail page asks.
- [x] After a delete, the queue moves on to the next invoice (or says the queue is empty), and the
  "needs review" count goes down.
- [x] Not offered in admin "view as".
- [x] Ask when the story starts: is a "Don't count" (keep the file, leave it out of totals) also
  wanted, or is Delete enough? Delete is enough; "Don't count" is in the backlog.

**Acceptance criteria:** Playwright: open the queue, delete the current invoice after confirming,
the next one shows, and the deleted one is gone from the Invoices list; cancelling keeps it.

### S-34.2 Show where a "password needed" document came from
**Depends on:** none · **Size:** S · **Refs:** §8.4, §9.2, §16 (`documents.source_email`)

**Story:** As a user, when a PDF is stuck at "Password needed", I want to see which email and
sender it came from, so I know which bank's password to save.

**Tasks**
- [x] `GET /documents/{id}` returns the source email (sender, subject, date) and the Gmail
  account for a document imported from Gmail; never the email body.
- [x] The upload row and the document panel show it for Gmail documents (all statuses, but most
  visible on "Password needed"); an upload shows its filename as today.
- [x] The password prompt (S-24.3) shows the same sender and subject, and suggests the bank when
  the sender's domain matches a known bank.
- [x] Not shown in admin "view as" (email contents are private, §13).

**Acceptance criteria:** pytest: the detail includes the source email for the owner only.
Playwright: a seeded password-needed Gmail document shows its sender and subject.

### S-34.3 Prices for assets bought in India
**Depends on:** none · **Size:** M · **Refs:** §6.2, §11 (assets), `app.assets.service`

**Story:** As a user, I want every asset to show its price, including items bought on Flipkart
or other Indian shops, shown in AED with the INR amount next to it.

**Tasks**
- [x] Reproduce first with the user's Flipkart invoice: find whether its lines have no
  `line_total` / `qty` × `unit_price` (an extraction gap in the Indian layout, e.g. "Taxable
  value" and "Total" columns), or whether the price is there but not shown.
- [x] Fix the cause found: map the Indian invoice columns to the line total in the Indian types'
  prompts or schemas (new versions, not edits of live ones), and/or fall back to the invoice's
  grand total for an invoice with a single item.
- [x] Re-read or repair the user's existing Indian invoices so their assets get a price (a
  `make` command if a repair is needed, like `make split-products`).
- [x] A missing AED rate shows the INR amount instead of a blank, when the INR amount is known.

**Acceptance criteria:** pytest with a recorded Flipkart extraction: the asset has a price and an
AED price. The Assets list shows AED first and INR next to it for that item.

### S-34.4 Overview filters: leave out transfers, accounts, categories and merchants
**Depends on:** none · **Size:** L · **Refs:** §10.1, §10.2, §11, §12

**Story:** As a user, I want to choose what the Overview counts, for example leave out money I
moved to myself, one bank account or card, some categories or merchants, so the Overview
answers the question I have right now.

**Tasks**
- [x] Ask when the story starts:
  - which transfers to myself still count today (to an account that isn't in the app, or ones
    not paired)
  - whether the choices are kept between visits or only in the link
  - whether the other tabs follow the same filters

  Answers: "transfers" leaves out what still counts (sent to others, wallet top-ups, transfer
  costs), since own transfers and card payments never count; the filters live only in the URL;
  only the Overview (and its "Paid from") follows them, the other tabs are in the backlog.
- [x] Filters next to the date range and country:
  - include or leave out own transfers and card bill payments
  - accounts and cards: tick which count
  - categories: tick which count
  - merchants: leave out chosen ones
- [x] Every figure on the Overview follows the filters:
  - totals
  - trend
  - by category / merchant / country
  - paid from
  - alerts
- [x] The filters live in the URL, like the date range, so a filtered view can be reloaded and
  shared with yourself; **Clear filters** resets them.
- [x] `GET /overview` takes the filters and applies them in the database. An admin "view as" can
  use category and merchant filters, never account ones (§13).

**Acceptance criteria:** pytest: each filter changes the totals by exactly the left-out amounts,
and other users' data never shows. Playwright: leaving out a category and an account changes the
totals and the category chart, and survives a reload.

### S-34.5 Open "password needed" documents with a saved password
**Depends on:** none · **Size:** M · **Refs:** §9.2 (S-24.2 unlocking, S-24.3 asking the user)

**Story:** As a user, when statements from Gmail stopped at "Password needed" and I then save my
bank's password in Settings, I want them to open without typing it again. When I click one, I want
to pick a password I already saved, or add a new one there, once.

**Tasks**
- [x] Reproduce first: a Gmail statement at `password_needed`, its bank's password saved in
  Settings afterwards; the document stays stopped and its prompt only offers typing a password.
- [x] Saving or replacing a password (Settings, `POST`/`PUT /passwords`) queues the user's
  `password_needed` documents again, so the saved passwords are tried (no AI call before
  unlocking). One that still doesn't open goes back to `password_needed`, without counting a try.
  Never twice at once for the same document.
- [x] The password prompt starts with **Use a saved password**: a dropdown of the user's saved
  passwords (account or bank, and hint; never the password; none of those set to "ask every
  time"), with the bank the file seems to be from picked first. **Open** tries it on the server;
  a saved password that doesn't open the file says so and doesn't use up one of the five tries.
- [x] The last option, **Enter a new password**, shows today's form. It is the only choice when
  nothing is saved.
- [x] "Save for" lists the banks of saved passwords too, not only the banks of accounts.
- [x] Not offered in admin "view as" (passwords are private, §13).

**Acceptance criteria:** pytest: saving a password re-queues only that user's `password_needed`
documents, and one the password opens moves on; opening with a saved password by id works for the
owner only, never returns the password, and a wrong one leaves `password_attempts` unchanged.
Playwright: a seeded password-needed PDF opens by picking a saved password from the dropdown.

### S-34.6 Invoices: stopped documents, more status filters, select and act on many
**Depends on:** none · **Size:** L · **Refs:** §4.1 (Invoices tab), §6.3 (stopped documents), §13

**Story:** As a user, I want every bill in one list: invoices and the documents that stopped
(failed, password needed, not a bill, unclear image, paused), filtered by any status, and I want
to tick several and delete or approve them at once, instead of one at a time.

**Tasks**
- [x] `GET /invoices` also lists the user's stopped documents that have no invoice and no
  statement (`kind: "document"`, labelled by the source email or the filename, dated by upload).
  In-progress and merged documents stay on the Upload tab. Not in admin "view as" (§13).
- [x] The Status filter offers Failed, Password needed, Not a bill, Unclear image and Paused too
  (view as: only Processed, Needs review, Possible duplicate).
- [x] A stopped row opens the document panel with its fixes (password, replace, process anyway).
- [x] A checkbox on each row, "N selected" with Select all / Clear all for the page, and a sticky
  action bar: **Delete N selected** (asks first) and **Approve N as is** (needs-review invoices
  only). A notice says what was done. Not offered in admin "view as".
- [x] `POST /documents/delete` deletes up to 100 of the user's documents with their files; ids
  already gone are counted, not errors.

**Acceptance criteria:** pytest: stopped documents are listed and filtered by status, in-progress,
merged and statement documents are not, view as shows none; bulk delete removes only the user's
own documents (user B can't delete user A's), counts missing ids, and is refused in view as.
Playwright: filtering by Failed shows a stopped document; ticking two invoices and cancelling keeps
them, confirming deletes both; approving a needs-review invoice from the bar clears the badge.

### S-34.7 Long statements: up to 200 pages, split by period
**Depends on:** none · **Size:** L · **Refs:** §4 (preprocess limits), §9.3 (reading statements)

**Story:** As a user, I want to upload a whole year's bank or card statement in one PDF, even one
with many pages, and get its transactions; when the PDF is twelve monthly statements joined
together, I want twelve statements, each with its own balances and checks.

**Tasks**
- [x] `STATEMENT_MAX_PAGES` (default 200): a PDF passes preprocessing up to it. After triage, a
  document over `PDF_MAX_PAGES` that isn't a bank or card statement still fails with "PDF has too
  many pages", before any extraction call.
- [x] Triage reads only the first 5 pages (images and text), and is told the full page count.
- [x] After the pages are read, a page printing a period different from the one before (and not
  inside it) starts a new statement; each part is joined, saved and checked on its own.
- [x] A document can hold several statements (`statements.part_no`); reading it again replaces
  them without duplicates. The document is `needs_review` when any part fails a check, and its
  note says how many statements and months were read.
- [x] The document panel links to each statement of the document.

**Acceptance criteria:** pytest: a 40-page invoice fails without an extraction call; a 3-month
joined PDF saves 3 statements with their own balances, again 3 after a second run; a month
already uploaded is marked as repeated rows in the yearly copy; isolation of the parts.
Playwright: the document panel of a seeded 2-part statement links to both.

### S-34.8 Transfers to check: pick the account it went to
**Depends on:** none · **Size:** M · **Refs:** §10.2 (transfers between own accounts)

**Story:** As a user, when a transfer looks like it went to my own account but its description
doesn't say which, I want to pick that account (or add it) right in the prompt, instead of being
sent to Settings with no way to link the two.

**Tasks**
- [x] `POST /statements/{id}/transfer-prompts/{pid}/account` with `account_id`: the prompt is
  answered with one of the user's own accounts (not the row's own account, not another user's):
  it waits for that account's statement, as after "Yes, add it". 400 for the row's own account,
  404 for an account the user doesn't have. Not in admin "view as" (§13).
- [x] Every open prompt offers **Which account?**: the user's active accounts (bank, name, last 4),
  the one the description names first when it names one, then **A new account…**. "Yes, add it"
  stays when the description names the bank and last 4. "Add it in settings" goes.
- [x] **A new account…** opens the add-account form of Settings inside the prompt; saving it
  answers the prompt with the new account.
- [x] A waiting prompt names its account and can be changed (**Change**) or answered "Not mine".
- [x] When that account's statement arrives, the pairing takes the row as before and the prompt
  goes.

**Acceptance criteria:** pytest: picking an account answers the prompt and keeps the row out of
spend; the row's own account and another user's account are refused; a pairing with the picked
account's statement removes the prompt; a refresh of the prompts keeps the answer. Vitest: the
picker lists active accounts other than the row's, the named one first. Playwright: a prompt with
no account details is answered by picking an account, then by adding a new one in the prompt.

### S-34.9 Overview: every row opens the invoices behind it
**Depends on:** none · **Size:** L · **Refs:** §12 (dashboard tabs), S-34.4 (Overview filters)

**Story:** As a user, I want to click any row of the Overview (a category, a merchant, a country,
an account it was paid from) and see the invoices behind that amount, already filtered, so I can
open them and fix what is missing, such as an unknown merchant or an uncategorized purchase.

**Tasks**
- [x] Every row of Categories (leaf ones too, Uncategorized, Other, Transfers to others), Top
  merchants (Unknown merchant too), By country (Unknown too) and Paid from (Not linked to an
  account too) is a link, keeping the Overview's date range and filters.
- [x] The Invoices tab filters by these, including what is missing: merchant unknown,
  uncategorized, country unknown, not linked to an account. The filter shows as a chip that can
  be cleared ("Merchant: Unknown ✕").
- [x] An amount made only of bank and card rows (such as Transfers to others) opens the
  Transactions tab with the same filter; a mixed one opens Invoices with "Also N bank and card
  rows · View in Transactions".
- [x] An invoice can be linked to the card or account it was paid with ("Paid with"); the
  payment matching then looks for its row in that account's statements.
- [x] The rows that need fixing show how many ("Unknown merchant · 12 to fix").

**Acceptance criteria:** pytest: each new Invoices filter (merchant, category, country, account
and their missing values) lists exactly the invoices the Overview counted for that row, in the same
date range; isolation. Vitest: the link of each kind of row. Playwright: clicking Unknown merchant
on the Overview lists only those invoices; fixing one moves its amount on the Overview.

### S-34.10 Back takes you where you came from
**Depends on:** none · **Size:** L · **Refs:** §12 (dashboard tabs)

**Story:** As a user, I want Back to take me to the page I came from, where I left it (filters,
list page, scroll, open panel), and to go from one item to fix to the next without searching
again, so I don't waste clicks and scrolling.

**Tasks**
- [x] Back on every detail page (statement, invoice, trip, recurring payment, invoice type)
  returns to the page it was opened from, labelled by it ("Back to upload"); opened from outside
  the app (a notification, an email, a new tab), it goes to the page's home tab as today.
- [x] Coming back restores the list's filters, page, scroll position and open document panel.
- [x] "Open statement" from a check that doesn't add up opens the statement at that check and
  its page.
- [x] After fixing an item opened from a list, **Next to fix** opens the next one in that list.
- [x] Similar issues found while building it (a fixed back link, a list that forgets its place)
  are fixed too and listed in the report.

**Acceptance criteria:** Vitest: the back target and label from each kind of origin, and the home
tab without one. Playwright: Upload → Open statement → Back returns to Upload with the same
document panel open; Invoices filtered and scrolled → invoice → Back keeps both; Next to fix opens
the next invoice to review.

### S-34.11 One upload, several invoices on separate pages: split by page
**Depends on:** none · **Size:** L · **Refs:** §4.1 (triage), §4.2 (statuses), §7 (bulk: merge and split)

**User task:** before planning, ask the user for the noon PDF (four pages, one invoice per item,
each with its own invoice number) and any other samples; they go in `evals/private/`. Reproduce
the bug with it first: today it stops at the "Several receipts in one photo" message.

**Story:** As a user, when I upload a PDF or a phone scan that holds several invoices (a noon order
with one invoice per item, each on its own page with its own invoice number), I want each invoice
read and counted on its own, without doing anything, instead of being told to photograph them
separately.

**Why it happens today:** triage counts separate bills across the whole document
(`receipts_in_image`), and any count above 1 is routed to `needs_review` with the photo message.
An invoice belongs to exactly one document (`uq_invoices_document_id`), so the document has to be
split, not read as several invoices.

**Scenarios**
| Upload | Result |
|---|---|
| PDF, one invoice per page (noon, 4 items) | 4 invoices |
| PDF, invoices of different lengths (pages 1-2, 3, 4-6) | 3 invoices, by page range |
| PDF, one invoice over several pages | not split, as today |
| Phone scan of several pages holding different receipts | same as the PDF cases |
| A page with several receipts on it, alone or inside a longer PDF | that page becomes one part in `needs_review` until S-34.12 crops it |

**Tasks**
- [x] Triage v4 (`schemas/triage/v4/`; v3 stays for the evaluation comparison): for each separate
  bill, its page range, and for each page how many receipts are on it.
- [x] Bills on separate pages split the document: each becomes a new document in the same batch
  with only its pages, and goes on through extraction, validation and enrichment on its own.
- [x] New status `split` for the original: it points at its parts (`split_from` on each part), is
  never counted, and shows in the batch list and document panel as "Split into 4 invoices" with a
  link to each part. Each part's panel links back to the original.
- [x] Running triage or the split again never makes more parts; an exact re-upload of the same PDF
  is still caught as a re-upload.
- [x] Parts of one split are never auto-merged or suggested as a merge with each other (S-17.3),
  and are not near-duplicates of each other when their invoice numbers differ.
- [x] The "several receipts" message no longer says "photo" for a PDF.
- [x] New columns and statuses get RLS where they hold user data, and an isolation test.
- [x] Add the noon-style case to the triage evaluation (`make eval`).

**Acceptance criteria:** pytest: a recorded 4-page triage result with 4 ranges gives 4 documents of
one page each, and still 4 after a second run; ranges 1-2, 3, 4-6 give 3 parts with the right
pages; a 3-page single invoice is not split; one page with 2 receipts stays `needs_review`; parts
of one split are neither merged nor marked duplicates of each other; user B can't see user A's
parts. Playwright: a seeded split document shows "Split into 4 invoices" in Upload, and each link
opens its part.

**Test it:** upload the noon PDF. Upload shows one "Split into 4 invoices" row; Invoices shows 4
invoices, each with its own number and amount. Upload the same PDF again: it is a re-upload, and no
new parts appear.

### S-34.12 Several receipts in one photo or page: crop each one
**Depends on:** S-34.11 · **Size:** L · **Refs:** §4.1 (quality, triage), §5 (preprocessing)

**User task:** before planning, ask the user for 2-3 photos of several receipts together (and a PDF
page with more than one receipt, if they have one); they go in `evals/private/`.

**Story:** As a user, when I photograph several receipts together on a table, or a PDF page has
more than one receipt on it, I want each one read on its own, not a request to take the photo
again.

**Tasks**
- [x] Find each receipt's box with OpenCV (paper outlines against the background) and check the
  count against triage's; when they disagree, use the boxes from the model (a v4 triage field).
- [x] Crop and deskew each box; each becomes a part (`split_from` plus its box) that goes through
  the quality gate and the normal pipeline. Works on a page handed over by S-34.11 too.
- [x] When boxes overlap, the counts still disagree, or a crop fails the quality gate, the document
  is `needs_review` with "Mark the receipts": draw or adjust a box on the image; saving the boxes
  makes the split.
- [x] The same boxes never make new parts; changed boxes replace the parts.
- [x] The "photograph separately" message is gone.

**Acceptance criteria:** pytest: fixture photos of 2 and 3 receipts give 2 and 3 crops; disagreeing
counts give `needs_review`; saved boxes replace earlier parts without duplicates; isolation of the
parts. Playwright: drawing 2 boxes on a seeded photo makes 2 parts.

**Test it:** photograph three receipts on a table and upload it: Upload shows "Split into 3
invoices" and each opens its own crop. For a photo where one receipt isn't found, "Mark the
receipts" lets you draw it.

### S-34.13 Assets filters, and click a column to sort any table
**Depends on:** none · **Size:** L · **Refs:** §11 (assets), `web/components/assets/asset-list.tsx`

**Story:** As a user, I want to filter the Assets tab, and on every table in the app click a
column header to sort by it: A to Z for text, low to high for numbers and amounts, old to new for
dates, and click again to reverse.

**Tasks**
- [x] Ask when the story starts: which Assets filters are wanted. Proposed: search (name, brand,
  model), category, shop, bought between, price between, beside the warranty chips there today.
  Decided 2026-12-26: all five; a first click sorts ascending on every column (Invoices too);
  phones keep the URL's sort without a control of their own (backlog).
- [x] Assets filters live in the URL like the warranty chip, and "Clear filters" resets them.
- [x] One shared sortable header (`web/components/ui/`): an arrow shows the column and direction,
  a third click goes back to the table's default order, and the header is a button with
  `aria-sort`. Text sorts with `localeCompare` (case and accents ignored), amounts by the AED
  amount, dates by the date, blanks last in both directions.
- [x] Tables that load every row (Assets, Insights, Statement review, Invoice types, FX rates,
  admin tables) sort in the browser. Paged tables (Invoices, Transactions) sort on the server,
  so the whole list is sorted, not only the 50 rows shown: the API takes `sort` and `order` for an
  allowed list of columns.
- [x] The sort is kept in the URL, so Back (S-34.10) returns to the same order.

**Acceptance criteria:** Vitest: the sort helper orders text, numbers, dates and blanks as
described. pytest: `/invoices` and `/transactions` sort by each allowed column both ways, and an
unknown column is a 400. Playwright: on Assets, a filter narrows the list; clicking "Price" twice
sorts high to low; on Invoices, sorting by amount sorts across pages.

**Test it:** on Assets, search for a brand and filter by price; click "Price" and "Bought" headers.
On Invoices, click "Amount" and go to page 2: the amounts keep going down.

### S-34.14 Emails saved as PDF stopped as "unclear image"
**Depends on:** none · **Size:** M · **Refs:** §4.1 (stage 3, quality), §5, `app.pipeline.quality`

**User task:** the samples are four PDFs in `~/Downloads/unclear issue/`; copy them to
`evals/private/unclear/` (never committed).

**Story:** As a user, when I upload an email or an order page saved as PDF from the browser, I
want it read, not stopped with "too blurry" or "too bright".

**Tasks**
- [x] Reproduce first: the four samples through preprocessing and the quality checks as the
  pipeline runs them. `amazon`, `amazon-india` and `email` (rendered by the app from Gmail, Chromium
  producer) fail on their last page, a near-blank footer (blur 21 to 34, contrast 3 to 4); the
  contract fails on page 5, a sharp but sparse scanned page (too bright, contrast 16).
- [x] Likely cause, to confirm (confirmed, plus the sparse scanned page): a browser-printed PDF ends on an almost empty page (a footer
  such as "2/2", fewer than `PDF_TEXT_MIN_CHARS` characters), which is then treated as a scan,
  and a white page with a few characters fails the brightness and blur checks. A contract can
  also carry scanned pages after its digital ones.
- [x] Fix the cause found (blank PDF pages skipped when another page isn't blank,
  `QUALITY_BLANK_CONTRAST`; a sharp scanned PDF page with some ink is only borderline when
  bright), for example: a page of a PDF whose other pages are digital, and that
  is almost blank, is skipped by the blur and lighting checks (only a blank page from a scanner
  is still graded); and a digital document never fails as a whole because one scanned page in it
  is borderline. Settings, not magic numbers.
- [x] The documents already stopped this way can be run again from the document panel ("Try
  again", new: `POST /documents/{id}/try-again`, for `unclear_image` and `failed`) and go through.
- [x] Add the case to `make eval`'s quality set (`quality_tune`) so it stays fixed: the four
  samples are labelled `processed` in `evals/private/unclear/` (git-ignored), and the tuner grades
  pages with the same `grade_pages` as the pipeline.

**Acceptance criteria:** pytest: a fixture PDF with two text pages and an almost blank last page
passes the quality stage; a blurry photo still fails; a PDF that is only blank scanned pages still
fails. The four samples pass the quality stage locally (not committed).

**Test it:** upload `amazon.pdf`, `amazon-india.pdf`, `email.pdf` and `1679639271_eContract.pdf`
from `~/Downloads/unclear issue/`: none stops at "Unclear image".

### S-34.15 Email review: previous 50
**Depends on:** none · **Size:** S · **Refs:** §8.3, `app.google.review`, `email-review.tsx`

**Story:** As a user reviewing Gmail 50 emails at a time, I want "Previous 50" next to "Next 50",
to go back to a page I've already seen and change a decision there.

**Tasks**
- [x] "Previous 50" shows the page before the one in view, from the emails already saved
  (`mail_messages.page_no`), with no Gmail call; hidden on page 1.
- [x] The page in view (`current_page`) moves back; "Next 50" then shows the following saved page
  at once, and only asks Gmail when going past the last page fetched.
- [x] Decisions made on an earlier page show as they were saved and can be changed there.
- [x] The page number shows ("Page 2 of at least 3" style, with Gmail's estimate).

**Acceptance criteria:** pytest: going back and forward between saved pages never calls Gmail and
never duplicates emails; going back on page 1 is a 409. Playwright: next, previous, and next again
show the same emails as before.

**Test it:** on Email, search, press "Next 50" twice, then "Previous 50": page 2 shows the same
emails and ticks as before.

### S-34.16 Recurring: what I buy often, consumption by category
**Depends on:** none · **Size:** L · **Refs:** §11, §12, `app.products.recurring`, `app.recurring`

**Story:** As a user who uploads my noon grocery invoices, I want the Recurring tab to show the
items I buy often (tomatoes, diapers and so on), how much of each I use and spend, and my
consumption by category (groceries, vegetables, baby care), so I can see what my regular
purchases cost.

**Tasks**
- [x] Reproduce first with the user's 10 to 15 noon grocery invoices: find why their items aren't
  listed (product names not normalised to the same product, the gap-regularity rule
  `RECURRING_MAX_CV` too strict for online orders, detection only run nightly, or the lines not
  extracted). Fix the cause found.
- [x] "Bought often": every product bought on at least 3 days in the last 6 months, whether or
  not the gaps are regular, with times bought, total quantity, total spent, average price and last
  bought. Products with a steady rhythm keep their "every N days" and "next due" hints.
- [x] Consumption by category: spend and quantity per category and sub-category of these items,
  per month, with a filter by category; clicking a category opens its products.
- [x] Headline numbers: spent on recurring items this month, average per month, and share of all
  spending.
- [x] Redesign the page around these: numbers at the top, the category chart, then the products
  table (sortable, S-34.13 header when it's done), then subscriptions. Keep each product's detail
  page.
- [x] Recurring products are worked out again after a document is processed, not only nightly.

**Acceptance criteria:** pytest: products bought on 3 days at irregular gaps appear under "bought
often"; per-category sums match the line items; normalised names group "Tomato 1kg" and
"Tomatoes - 1 kg". Playwright: the seeded demo shows the numbers, the category chart and the
products table, and a category click filters it.

**Test it:** open Recurring: tomatoes and diapers appear with how often and how much; filter by
Groceries; check the monthly spend against two of the noon invoices.

### S-34.17 Insights: a visual report that doesn't repeat the Overview
**Depends on:** S-34.16 · **Size:** L · **Refs:** §11, `web/components/insights/`,
`web/components/overview/`

**Story:** As a user, I want the Insights tab to be a visual report, like a Power BI page, that
tells me something new about my spending, not the same charts and lists as the Overview, and not a
long scroll of text.

**Tasks**
- [x] List every panel on Overview, Insights and Recurring, and what each shows; agree with the
  user (at the start of the story) which page owns what, so no chart or list appears twice.
  Proposed: Overview answers "how much and where this month"; Insights answers "what changed and
  why"; Recurring owns repeat purchases.
- [x] Proposed Insights panels: a row of KPI tiles with change against the previous period;
  month-on-month change by category (what grew, what shrank); spending by weekday and time of
  month (heatmap); dining and delivery; platforms; tax paid; trips. Top merchants moves out if the
  Overview already shows it.
- [x] Text is cut to short labels and one-line takeaways; explanations go in tooltips.
- [x] A one-screen layout on desktop (grid of panels, no long scroll), stacking on the phone; every
  chart opens the invoices behind it (as S-34.9 does on the Overview).
- [x] Every sum is worked out by the API, with the display currency as today.

**Acceptance criteria:** Vitest for the new panels' formatting; pytest for any new API sums (the
change by category and the weekday heatmap match the ledger). Playwright: Insights loads, has no
panel with the same title or data as the Overview, and a heatmap cell opens its invoices.

**Test it:** open Overview and Insights side by side: nothing is repeated; Insights fits on one
screen on a laptop; click a category's change to see its invoices.

### S-34.18 Merge two accounts into one
**Depends on:** none · **Size:** L · **Refs:** §9, §10, §16 (`accounts`), `app.accounts`

**Story:** As a user who ended up with two accounts that are really one (here "ADCB saving
account" and "ADCB Islamic saving account", which are both my ADCB current account), I want to
merge one into the other, then rename the one left and change its type, with every statement,
transaction, invoice and saved password following it.

**Tasks**
- [x] On an account's page, "Merge into another account": pick the account to keep, see what
  will move (statements, transactions, invoices paid from it, passwords), and confirm.
- [x] One transaction moves every row that points at the merged account to the kept one:
  `statements`, `transactions`, `invoices`, `documents`, `document_passwords`, `transfer_prompts`,
  and any other table with an `account_id` (checked from the models, with a test that fails if a
  new one is missed). Then the merged account is deleted.
- [x] Own transfers between the two accounts become nothing (a transfer from an account to
  itself); transfer pairs, matches and the ledger are worked out again for the kept account.
  Statements that overlap after the merge are shown in coverage (S-25.5), not silently dropped.
- [x] The kept account can then be renamed and its type changed (savings to current) from the
  existing edit form; check the type change is allowed and its rules (card fields) hold.
- [x] Not offered in admin "view as"; written in the audit log; both accounts must be the user's.

**Acceptance criteria:** pytest: after a merge every row points at the kept account and the
totals are unchanged; transfers between the two disappear; a merge across users is a 404; the
merged account is gone; isolation. Playwright: merging two seeded accounts leaves one with both
statements.

**Test it:** on Accounts, open "ADCB Islamic saving account", merge it into "ADCB saving
account", then edit that one: name "ADCB current account", type Current. Its statements and
transactions are all there, and the Overview total is the same as before.

### S-34.19 Loans from bank statements
**Depends on:** none · **Size:** L · **Refs:** §9, §10 (transaction types, spend status), §13,
`app.categorise`, `app.ledger`

**Story:** As a user with personal loans, some paid off and some still running, I want them found
in my bank statements: when each started, how much, the monthly payment, what's paid and what's
left, and which are closed.

**Tasks**
- [x] Ask when the story starts: should a loan payment count as spending (all of it, only the
  interest when known, or none, like a card bill payment)? Proposed: not spend; shown on the Loans
  page. And are there loan statements (PDFs from the lender) to read too, or only bank statement
  rows? Decided (2026-12-26): not spend; bank statement rows only (lender PDFs in the backlog).
- [x] New transaction types `loan_disbursal` (money in) and `loan_payment` (EMI out), from the
  versioned rules (descriptions such as "LOAN REPAYMENT", "PL EMI", the loan account number) and
  the model, as for the other types; a new version of the rules, not an edit of the live one.
  A disbursal is never income, a payment never spend.
- [x] A `loans` table (user_id, RLS, isolation test): lender, masked loan number (last 4), type
  (personal, car, home, other), start date, amount, monthly payment, rate when known, status
  (active, closed). Payments and the disbursal link to their loan; a loan is made from the first
  ones found and the user can edit or merge it.
- [x] A loan is closed when the paid total reaches the amount, when a "final" or "settlement" row
  is seen, or when the user marks it; otherwise payments missing for 2 months ask the user.
  Built as: paid total reaching the amount closes it only once the payments also stopped (EMIs
  carry interest, so they reach the amount early); "stopped" is measured against the paying
  account's statement coverage, not today.
- [x] Loans page (under Accounts): each loan with paid, left, next payment and a payments chart;
  closed loans in their own list. Re-reading the user's existing statements finds past loans
  (`make detect-loans`).
- [x] Admin never sees loans (§13): not in the `admin_spending_*` views or any admin API.

**Acceptance criteria:** pytest: fixture statement rows give one loan with its disbursal and
payments; payments are not spend and the disbursal is not income; a loan paid off is closed;
running detection twice adds nothing; isolation; the admin API can't read loans. Playwright: the
Loans page lists an active and a closed seeded loan.

**Test it:** run `make detect-loans`, open Accounts then Loans: your personal loans show with
paid and left, finished ones under Closed; the Overview total no longer counts the EMIs.

### S-34.20 Travel: every flight I've taken
**Depends on:** none · **Size:** L · **Refs:** §6 (`flight_ticket`), §11 (trips),
`app.trips`, `schemas/categories/` (travel)

**Story:** As a user, I want a Travel page listing every flight I've taken since 2017: from and
to, dates, airline and flight number, who travelled, the price when known, and totals such as
flights per year, countries and airlines, whether or not a flight is linked to an invoice.

**Tasks**
- [x] A `flights` table (user_id, RLS, isolation test): one row per flight segment, with date,
  from and to airport (IATA, with city and country from `airports.json`), airline, flight number,
  booking reference, cabin, passengers' names, and the price and currency when known. A booking
  for several people or legs is one row per segment, with its passengers.
- [x] Filled from documents read as `flight_ticket`: their segments and passengers (already in
  the travel category's fields); the price is the booking's, shared over its segments when it
  isn't given per leg.
- [x] Also from documents that aren't bills: boarding passes, itineraries and booking
  confirmations with no price (today `not_a_bill`), and old Gmail airline emails back to 2017. A
  new triage kind `travel_record` reads their flights without counting any spend (new versions of
  the triage and travel prompts).
- [x] The same flight from two documents (ticket and boarding pass) is one row (booking reference,
  flight number and date).
- [x] Travel page: a timeline by year, filters (year, person, airline, country), totals (flights,
  countries, airlines, distance from airport coordinates), and a list where each flight opens its
  documents. Add or edit a flight by hand.
- [x] Gmail: an "Airline emails since 2017" search preset for the Email tab.

**Acceptance criteria:** pytest: a ticket fixture with 2 passengers and 2 legs gives 2 flights
with both names; a boarding pass with no price adds a flight and no spend; the same flight from
two documents is one row; isolation. Playwright: the Travel page shows the seeded flights by year
and filters by person.

**Test it:** on Email, search "Airline emails since 2017" and process them; upload an old
e-ticket; open Travel: each flight shows its route, airline, date and travellers.

### S-34.21 Upload: say what the file is
**Depends on:** none · **Size:** M · **Refs:** §4.1 (triage), §5, `web/components/upload/`

**Story:** As a user, when I upload a file I want to pick what it is from a short list (Detect
automatically, Invoice or receipt, Bank or card statement, Investment statement, Flight or travel
document, Contract, Other), so it's read the right way, with "Detect automatically" as today.

**Tasks**
- [x] A "What is it?" choice on the Upload screen, for the whole batch, defaulting to "Detect
  automatically"; the last choice is remembered on this device.
- [x] Saved on the document (`user_kind`), shown in its panel, and changeable there with "Read
  again as…".
- [x] Triage is told the user's choice (a new prompt version) and follows it unless the file
  clearly isn't that kind, which goes to `needs_review` saying so; a statement or contract chosen
  skips the guess and goes to its own reading.
- [x] Choices for features not built yet (investment, travel) are hidden until their story is.

**Acceptance criteria:** pytest: a chosen kind is saved and sent to triage; "Statement" goes to
statement reading; a mismatch goes to review. Vitest: the choice is remembered. Playwright:
uploading with "Bank or card statement" shows it on the document.

**Test it:** upload a bank statement with "Bank or card statement" picked: it's read as a
statement; upload a receipt with "Detect automatically": nothing changes from today.

### S-34.22 Investments: stocks and funds from Groww and the UAE broker
**Depends on:** S-34.21 · **Size:** L · **Refs:** §9 (statements), §10 (`investment` type),
§12, §13

**User task:** before planning, ask the user for one export of each kind from Groww (holdings,
and trades or the P&L report; CSV, XLSX or PDF) and from the UAE broker ("YO" in the request:
confirm which app, for example Wio Invest), in `evals/private/investments/`.

**Story:** As a user who invests through Groww in India and a broker in the UAE, I want to upload
their reports and see my holdings, what I put in, what they're worth and the profit or loss, in
AED with the original currency next to it.

**Tasks**
- [ ] Tables `investment_accounts`, `holdings`, `investment_trades` (user_id, RLS, isolation
  tests): broker, masked account, instrument (name, ISIN or ticker, kind: stock, fund, ETF), units,
  average cost, buy and sell trades with dates and amounts, and the report's date.
- [ ] Read the reports: CSV and XLSX by column mapping (as S-25.4), PDFs through a new
  `schemas/investments/` type per broker; uploaded as "Investment statement" (S-34.21) or
  recognised by triage (`investment_statement`, a new kind).
- [ ] A newer holdings report replaces the holdings it covers; the same trade from two reports
  is one row.
- [ ] Value: the report's own value and date when it gives one (no live prices; a price feed goes
  in the backlog). Profit and loss = value - cost; amounts in AED at the report date's rate with
  INR or USD next to it.
- [ ] Investments page: totals (invested, value, profit or loss), by broker and by kind, a
  holdings table and the trades list; bank rows typed `investment` (money sent to the broker) are
  shown as money in, not spending.
- [ ] Admin never sees investments (§13).

**Acceptance criteria:** pytest: Groww and UAE broker fixture reports (made up, not the user's)
give the right holdings and trades; uploading the same report twice adds nothing; a newer report
replaces holdings; isolation; no admin access. Playwright: the Investments page shows seeded
holdings and totals.

**Test it:** download the holdings report from Groww and upload it with "Investment statement":
Investments shows each stock with units, cost, value and profit; then upload the UAE broker's.

### S-34.23 Yearly statement fails with "HTTP 400": survive one page's refusal
**Depends on:** none · **Size:** M · **Refs:** §9.3, §14, `app.llm`, `app.statements.extract`

**Found while planning (2026-12-26):** the user's two HDFC one-year statements (12 pages each, in
`evals/private/statements/hdfc/`, password `STATMENT_PASS` in `.env`) are scanned: no text layer
on any page. In the user's run, 11 page calls to GPT (`gpt-6.1-terra`) succeeded and one got
HTTP 400; the stage then failed the whole statement. Replaying all 24 page calls and a repair call
with the same prompt, schema and images gave 200 every time, so the 400 is intermittent on Azure's
side (for example an `invalid_prompt` safety flag or a prompt content filter), not a request we
build wrong. What we do wrong: the provider's error code and message are dropped (only "GPT
returned HTTP 400" is kept), a 400 is never retried, no fallback is set for statement reading, and
one page's failure throws away the pages already read.

**Story:** As a user, when I upload a one-year statement, I want it read even if the model refuses
one page once, and when something does fail, a reason that says why.

**Tasks**
- [x] Both providers keep the provider's error code, type and message (Azure's `code`,
  `innererror.code` and content filter categories) in the error and in `llm_calls.error`, cut
  short; never the document's text.
- [x] A 400 whose code says the content was refused (`invalid_prompt`, `content_filter`) is
  retried once, then goes to the stage's fallback when one is set (`should_fall_back`). Other 400s
  (a request we built wrong) are not retried. `.env.example` suggests Claude as the fallback for
  statement reading.
- [x] Page answers already read are kept for the document (per page and prompt version), so a
  stage put back on the queue, or "Try again", reads only the pages that failed.
- [x] A page still refused after that: the stage is put back on the queue like a rate limit, up to
  `LLM_REQUEUE_MAX`; then the document fails with "Page 7 couldn't be read by the AI model" and
  "Try again".
- [x] Before a call, the provider layer checks the request against each provider's limits (image
  count and size, request bytes) and fails with a clear reason instead of sending it (Claude
  refuses images over 2000 px in a request with more than 20 images, which triage can send).
- [x] The admin's AI costs page lists the month's failed calls by stage, model, HTTP status and
  the provider's error code; the code only, never the message (agreed 2026-12-26).

**Acceptance criteria:** pytest (recorded and mocked answers only): a page whose first call gets a
400 `invalid_prompt` is read on the retry; one refused twice goes to the fallback; with no
fallback, the other pages' answers are kept and a second run calls only the failed page; a 400 with
another code is not retried; the error code is in `llm_calls`. The user's statements read through
locally (not committed).

**Test it:** open the failed one-year HDFC statement and press "Try again" (S-34.14): it's read,
with its months and balances; on Settings then AI costs, any refused call shows its reason.

### S-34.24 Read digital statements from their text, image only as backup
**Depends on:** S-34.23 · **Size:** L · **Refs:** §9.3, `app.statements.extract`,
`app.statements.checks` (S-25.3)

**Story:** As a user, I want bank-made PDF statements read from the text in the PDF as tables, so
long statements are cheaper, quicker and exact to the fils, with the page image used only when the
text doesn't add up.

**Tasks**
- [x] Note: the user's HDFC statements (S-34.23) are scanned, with no text layer, so they keep
  being read from images; this story helps bank-made (digital) PDFs only.
- [x] For a digital page (`pdf_kind = digital`), turn the page into markdown with PyMuPDF (text
  in reading order, and tables from `find_tables()` with their column headers kept); kept on the
  page at preprocessing, never logged.
- [x] The statement extract call for a digital page sends that markdown only, no image (a new
  user prompt version saying the table is the page's own text).
- [x] After the page is read, the balance checks (S-25.3) run on it: running balance, and the
  page totals when printed. A page that fails is read again with its image as today; both calls
  are logged, and the page records which way it was read.
- [x] Scanned pages, photos and screenshots go on as today.
- [x] `make eval` compares text-first and image reading on the statement samples: rows found,
  amounts right, balance checks passed, tokens and cost per page. Text-first is the default only
  if it is at least as accurate. (Built; `STATEMENT_TEXT_FIRST` stays off until `make
  eval-statements` runs on unlocked digital samples.)

**Acceptance criteria:** pytest: a fixture digital statement page becomes a markdown table with
its columns; a text-first page that passes the checks makes no image call; one that fails is read
again with its image; scanned pages are unchanged; isolation is unaffected. The eval report shows
both ways on the samples.

**Test it:** upload a one-year bank PDF: it's read with no page images sent except for pages that
didn't add up (shown on the statement's review screen), and its balances match.

### S-34.25 Count every payment once

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §9.3, §10.1 ·
**Files:** `app.statements.overlap`, `app.statements.special`, `app.documents.duplicates`

**Story:** As a user, I want a payment printed on two statements, a second copy of an invoice, or a
loan EMI never to add to my spending twice or by mistake.

**Tasks**
- [x] Rows of two statements of one account with the same direction, amount and running balance are
  the same transaction, even when worded differently (up to 4 days apart; 15 with equal wording).
- [x] Instalment plans are looked for on credit cards only: on a bank account "EMI 03/36" is a loan
  payment and "IPP" an instant payment.
- [x] When a copy of an invoice is marked as a duplicate, payments are matched again without it.

**Acceptance criteria:** pytest covers each task; existing overlap, instalment, duplicate and
matching tests still pass.

**Test it:** upload a six-month statement that covers months already uploaded: Overview doesn't
change. Upload a photo of an invoice already linked to a card charge: it's marked as a duplicate
and the total stays the same.

### S-34.26 Correct the remaining money totals

**Status:** Done · **Size:** M · **Depends on:** S-34.25 · **Architecture:** §6.2, §10.1, §10.3,
§10.4, §13

**Story:** As a user, I want my totals to leave out money I only moved, count an instalment
purchase once, and follow a corrected exchange rate; as the admin, I want "spend this month" to
match what each user sees.

**Tasks**
- [x] Triage v8: a card bill payment confirmation (CRED, "Payment received on your credit card")
  is `not_a_bill`, with the reason shown; "Process anyway" still works.
- [x] A transfer confirmation (Remitly, a bank transfer) sent to the user's own name doesn't count.
  The name is compared in code and never sent to the model. One to somebody else counts under
  "Transfers to others".
- [x] Instalments whose purchase isn't on a statement are linked to the invoice they pay off
  (instalment × count = total, same currency, and the same card or merchant), so only the invoice
  counts. Unsure matches are suggested, not linked.
- [x] After a rate changes, every statement row that used it is converted again, then transfer
  costs and payment links are worked out again.
- [x] A cash receipt paid by a linked charge, or by an account the user picked, no longer draws
  down the cash pool (migration: `spend_ledger` and `admin_spending_ledger` rebuilt together).
- [x] `make leave-out-moved` lists the card bill payments and own transfers read before, and leaves
  them out only when asked (agreed with the plan; no AI).
- [x] The admin's "spend this month" is summed from `admin_spending_ledger`.

**Acceptance criteria:** pytest covers each task; running each step twice changes nothing; the
admin figure equals the user's own Overview for the month; the two ledger views still agree; the
admin still sees no transfers, accounts or income.

**Test it:** upload a "payment received on your credit card" screenshot: it's marked as not a
bill. Change an exchange rate by hand: statement rows of that currency and day show the new AED
amount. Compare "spend this month" in Admin with that user's Overview.

### S-34.27 Close the privacy and sign-in gaps

**Status:** Done · **Size:** M · **Depends on:** S-34.26 · **Architecture:** §7, §13, §15

**Story:** As a user, I want the admin never to see whom I send money to, and nobody else to be
able to lock me out or keep using my account's old tokens; as the admin, I want a temporary
password to be good for one thing only: choosing a new one.

**Tasks**
- [x] Money sent to others is hidden from the admin in the database: statement rows typed
  `sent_to_others` and transfer confirmations (triage `money_moved` = `transfer`) are left out of
  every `admin_spending_*` view that shows them or their payee (new migration; `spend_ledger` and
  the user's own pages don't change). "Spend this month" in Admin says it leaves them out.
- [x] While `must_change_password` is set, the API answers only `GET /auth/me`,
  `POST /auth/password` and sign-out; everything else, the live status stream included, is 403.
- [x] An admin's password reset deletes the user's upload tokens, in the same transaction.
- [x] The sign-in lock counts failures per email and client IP, so failures from one address don't
  lock the user out at another. A higher limit per email over all addresses still stops guessing
  from many. A password reset clears both.
- [x] Database errors leave out query parameters (`hide_parameters=True` on every engine the app
  and the migrations make). PostgreSQL's own detail line is a backlog item.

**Acceptance criteria:** pytest covers each task: in view-as no payee name, amount or line of money
sent to others appears in Overview, Insights, Invoices, Trips or the export; the admin's figure
equals the user's Overview less money sent to others; an endpoint sweep shows every signed-in route
but the allowed ones refuses a temporary password; a reset token gets 401 and other users' tokens
still work; the lock at one IP doesn't stop another; a failed query's message has no parameters.

**Test it:** as admin, view a user who sent money to someone: no such line or name appears. Reset
that user's password: their Shortcut upload stops working, and after signing in they can only
choose a new password. Fail sign-in 5 times on the phone's mobile data: the laptop on Wi-Fi can
still sign in.

### S-34.28 One row per flight and per traveller, and quick bulk deletes

**Status:** Done · **Size:** M · **Depends on:** S-34.27 · **Architecture:** §7, §11, §15

**Story:** As a user who imports a year of travel emails, I want each flight and each traveller
once, whatever the emails call them, and I want to delete many documents without an error.

**Found on 2026-12-27 (live data):** deleting takes about 4 s a document, because every delete
works out transfers, payment links, trips and flights again; the web proxy gives up after 30 s and
shows an error, though the API finishes the deletes. Flights are told apart by number, else by
route, so one flight shows twice when only one email prints its number; a whole journey (BBI to
AUH) shows next to its legs; `IX0` was read as a flight number; and a revised booking shows its old
and new flights. Travellers are compared by exact spelling.

**Tasks**
- [x] Bulk delete removes every document first, then works everything out again once, so 100
  documents take about as long as one.
- [x] A flight number of zero is no number. A flight without a number joins the numbered one of
  the same booking, day and route.
- [x] A whole journey without a flight number is dropped when the same booking has all its legs;
  its documents stay linked to them.
- [x] Revised bookings: when one booking has two flights from the same airport, or into the same
  one, on the same day, for the same travellers, the one in the latest email stays. The price paid
  and the documents of the old one move to it.
- [x] Travellers: titles, order, spaces and common spelling variants (dh/d, sh/s, ee/i, double
  letters) don't make a new person. The most used spelling is shown everywhere, the filter included.
- [x] Two groups on the same flight with different bookings and travellers stay two rows.

**Acceptance criteria:** pytest covers each task with made-up emails, and running the sync twice
changes nothing; rows the user added or edited keep their details; a bulk delete of 50 documents
works things out once; after `make sync-flights` the existing flights follow the new rules.

**Test it:** run `make sync-flights` and open Travel: each flight is listed once, and the traveller
filter has each person once. Tick 20 documents in Invoices and delete them: no error.

### S-34.29 No promotions in the email list

**Status:** Done · **Size:** S · **Depends on:** S-34.28 · **Architecture:** §8.3

**Story:** As a user who reviews 50 emails at a time, I don't want promotions among them.

**Found on 2026-12-27 (live data):** 96 of the 150 emails the searches loaded were promotions, none
of them processed. Only known senders' promotions were left out, so any offer that says "invoice"
or "receipt" got in.

**Tasks**
- [x] Every preset, and sync, leaves out what Gmail files under Promotions, except an email with a
  PDF or one also under Purchases. A custom search is sent as typed.
- [x] An email the quick read calls a promotion is hidden, with the skipped ones, behind "Show
  hidden", and isn't counted as waiting in "New from Gmail". A ticked one stays on screen.

**Acceptance criteria:** pytest covers the query of every preset; Vitest covers what is hidden and
counted; Playwright shows and hides a promotion.

**Test it:** on the Email tab start a new "All bills" search (an old one keeps its old query): the
list has no promotions, and "Show hidden" shows any that got past Gmail.

### S-34.30 Search email between two dates

**Status:** Done · **Size:** S · **Depends on:** S-34.29 · **Architecture:** §8.3

**Story:** As a user looking for one period's bills, I want to search Gmail from one day to
another, not only the last 12 months, 3 years or all time.

**Tasks**
- [x] "Dates" has "Custom dates", with From and To (To starts at today). Both days are included,
  with any preset but one that fixes its own start date, and with a custom Gmail search.
- [x] The day's edges are midnight in Dubai, sent to Gmail as Unix seconds, since Gmail reads plain
  dates in Pacific time.
- [x] A missing date, From after To, or From in the future is refused with a short message, in the
  browser and by the API.

**Acceptance criteria:** pytest covers the query, the day edges and the refusals; Vitest covers the
form's check; Playwright sends a custom-date search and a preset-range one.

**Test it:** on the Email tab press "New search", choose "Custom dates" and a From and To a few
weeks apart, and search: every email listed was sent between those days.

### S-34.31 One failed page doesn't fail the statement

**Status:** Done · **Size:** M · **Depends on:** S-34.23 · **Architecture:** §9.3

**Found in use (2026-12-28):** a 16-page one-year statement failed because Foundry's guardrail
refused its last page, which holds only the account holder's details. The fallback model is behind
the same guardrail, so it is refused too. The 15 pages read were kept but nothing was saved.

**Story:** As a user, when one page of a statement can't be read, I want the rest saved and to be
told which page failed, so I can retry only that page or go on without it.

**Tasks**
- [x] A page refused, or still failing the schema after its repair, no longer fails the statement
  when other pages were read: it is saved from those, the unread page counting as an empty page so
  page numbers stay right, and the document ends `needs_review` with "Page 16 couldn't be read by
  the AI model." A statement with no page read fails as before.
- [x] Refused pages put the stage back on the queue at most `STATEMENT_REFUSED_REQUEUE_MAX` times
  (default 2, in `.env.example`), not `LLM_REQUEUE_MAX`: a guardrail refuses the same page every
  time.
- [x] "Retry page 16" (`POST /documents/{id}/retry-pages`) reads only the unread pages again,
  reusing the kept answers; a page still refused is listed again at once, with no requeue.
- [x] "Continue without it" (`POST /documents/{id}/skip-pages`) leaves the pages out: the document
  settles on its balance checks with "Page 16 left out.", and a later reading keeps it left out.
- [x] The document panel shows both buttons; its statement bar says balances don't add up only
  when a check failed.

**Acceptance criteria:** pytest (mocked answers): a refused or failing page is saved without it;
every page refused fails naming them; the requeue cap; page numbers after a missing middle page;
retry reads only that page; continue settles the document; both answer 409 with nothing waiting.
Vitest covers the parsing and the button labels.

**Test it:** open the failed 16-page statement and press "Try again": after about a minute it is
"Needs review" with "Page 16 couldn't be read by the AI model." and the other pages' transactions.
Press "Continue without it": it becomes "Processed" with "Page 16 left out." (Or press "Retry page
16" to send only that page again.)

### S-34.32 Text files as documents

**Status:** Done · **Size:** M · **Depends on:** S-34.31 · **Architecture:** §4.1, §11

**Story:** As a user whose travel bookings exist only as text copied from Flipkart, I want to
upload a `.txt` file like any other bill.

**Found on 2026-12-28 (live data):** 29 Flipkart travel bookings are saved as text. Their flights
print no year, and the booking date isn't printed at all; both follow from the booking ID.

**Tasks**
- [x] A `.txt` file with readable text and a number in it is accepted by upload, ZIP and replace
  file. A line of notes is still refused, CSV content is still a statement, and a text file can't be
  a page of a combined document.
- [x] It is drawn as pages, with its text as their text layer, and goes through the usual stages.
- [x] A Flipkart travel booking in a text file is dated from its booking ID, and each flight gets
  the first year on or after that date.

**Acceptance criteria:** pytest covers what is accepted, the drawn text (₹ included), the failure
reasons and the dates; Vitest covers the picker and the viewer.

**Test it:** upload a Flipkart travel `.txt` file: its flights, travellers, PNR and total are read,
and the flights show in Travel in the right year.

### S-34.33 Fees that are also shipping count once

**Status:** Done · **Size:** S · **Depends on:** S-34.32 · **Architecture:** §6.3

**Story:** As a user, I don't want correct Flipkart invoices in review.

**Found on 2026-12-28 (live data):** 44 Flipkart invoices stopped at review because their fee is a
line and the shipping, and the totals check added both (224.03 for a printed 112.01).

**Tasks**
- [x] When the shipping amount is also one of the lines, the totals check also tries the total
  without adding it again. Shipping that isn't a line must still be in the total.

**Acceptance criteria:** pytest covers a fee invoice with and without a subtotal, a wrong total, and
shipping that isn't a line.

**Test it:** upload a Flipkart order PDF with a delivery or platform fee invoice: it isn't in review.

### S-34.34 Credit note signs and links

**Status:** Done · **Size:** S · **Depends on:** S-34.33 · **Architecture:** §11

**Story:** As a user, I want a credit note saved with the right signs and linked to the invoice it
refunds, without correcting it by hand.

**Found on 2026-12-29 (live data):** the AI often reads an Amazon credit note's total as positive and
its lines as negative. Saving negated both, so the lines came out positive and the note stopped at
review. When an order had several invoices, the refund was linked to the nearest by date: 18 of 182
refunds had the wrong one.

**Tasks**
- [x] Under a positive total, lines that already add up to a negative amount keep their totals. A
  line's unit price and tax take the sign of its total.
- [x] A refund is linked first to the invoice of its order whose number it prints as "Original
  Invoice Number" (from the document's text). Without one, the nearest date still decides.

**Acceptance criteria:** pytest covers negative lines under a positive total, a fee kept back, mixed
signs in one line, a negative quantity, and the link with, without and with an unknown printed
number.

**Test it:** upload an Amazon.in credit note PDF of an order with two invoices, after both invoices:
it is "Processed", its lines are negative, and it links to the invoice it prints.

### S-34.35 Travel: trains, buses and cabs

**Status:** Done · **Size:** L · **Depends on:** S-34.28 · **Architecture:** §4.3, §11, §15

**Story:** As a user, I want my train, bus and cab journeys on the Travel page next to my flights,
whenever I have their tickets or receipts, so Travel shows every way I travelled.

**Found on 2026-12-30:** Travel lists flights only. Train and bus bookings are read with their legs
but dropped by the flight sync, and cab receipts (Uber, Careem, Ola) are read as plain receipts.

**Tasks**
- [x] `flights` gains `mode` (flight, train, bus, cab; existing rows are flights) and `city` (the
  city a cab ride was in). No new table.
- [x] Places for stations and cities (`app.trips.places`, built by
  `infra/scripts/build_places.py` from GeoNames cities and Indian Railways station codes), so a
  train or bus leg has its city, country and distance.
- [x] Sync: the legs of a train or bus booking become journeys with its travellers and its price
  shared over the legs. A cab receipt is one journey: from a booking read as a cab, or from a known
  ride app's receipt already in the app (no AI call). Flights' rows and rules don't change.
- [x] Reading: travel layer v4 (cab: pickup, drop-off, city), triage v9 (a ride receipt is
  travel), travel record v2 (trains and buses with no price are read too).
- [x] API: `mode` and `city` on every journey and on add or edit, a `mode` filter and counts by
  mode.
- [x] Travel page: a filter by how I travelled, an icon on each row, "Add journey" with the mode.
- [x] The e2e seed has a train and a bus ticket. (The demo data gains none: its Uber rides show
  as cabs after `make sync-flights`; a train and a bus there are in the backlog.)

**Acceptance criteria:** pytest: a train ticket for two with two legs gives two train journeys with
both names and the price shared to the cent; a bus ticket gives a bus journey; a cab receipt gives
one cab journey and no extra spend, by the travel layer and by the merchant alone; the mode filter
narrows the list and totals; syncing twice changes nothing; flights are untouched. Vitest: modes,
labels and the form. Playwright: filtering by trains shows only trains.

**Also done:** a cab ride added by hand needs only its date (a receipt often prints only the fare);
the year tables' columns line up with each other.

**Test it:** run `make sync-flights`, open Travel: train and bus tickets and cab receipts already
in the app are listed with their icon; pick "Trains" in the filter; upload a new Uber or Careem
receipt: it appears with its city, pickup and drop-off.

### S-34.36 Travel: spend, and each traveller's share

**Status:** Done · **Size:** M · **Depends on:** S-34.35 · **Architecture:** §11

**Story:** As a user, I want to see what my travel cost, and what each traveller's share is, for
whatever the filters show.

**Tasks**
- [x] A journey's price is split evenly between its travellers, the last one taking the rounding
  cent; a journey with no traveller named counts under "Not known".
- [x] `GET /flights` totals gain the spend in AED and a list by traveller (journeys and spend),
  both over the filtered list.
- [x] Travel page: a "Spend" total; with the Traveller filter on, every price and total is that
  person's share and says so; with it off, a "By traveller" breakdown next to the totals.

**Acceptance criteria:** pytest: the split to the cent, the shares add up to the price, and each
filter changes the spend. Playwright: picking a traveller changes the spend shown.

**Also done:** the spend says how many journeys it covers when some have no price; a click on a
name in the breakdown filters by that traveller; a phone row shows its price (it showed none); the
e2e seed's first flight to Goa has a price, typed as the user would.

**Test it:** open Travel, pick a year: spend and the breakdown follow; pick a traveller: prices
show their share.

### S-34.37 Travel: map view

**Status:** Done · **Size:** L · **Depends on:** S-34.36 · **Architecture:** §11

**Story:** As a user, I want to switch the Travel page to a map of everywhere I travelled, which
changes with every filter.

**Tasks**
- [x] A List / Map toggle, kept in the URL.
- [x] A vector world map drawn in the app from bundled Natural Earth outlines (`d3-geo`,
  `topojson-client`, `world-atlas`): no map tiles and nothing sent to anyone.
- [x] Routes as curved lines, thicker the more often travelled, styled by mode; a dot for each
  place; cab rides as one bubble per city with rides and spend; countries visited tinted.
- [x] The map fits whatever the filters leave and moves there smoothly; zoom and pan; a card on
  hover or tap with journeys, travellers and spend; light and dark; works on a phone.
- [x] The API gives each place its coordinates.

**Acceptance criteria:** Vitest: routes are added up and the bounds fitted. Playwright: the toggle
shows the map, and a filter changes the routes drawn.

**How it was built:** the 1:50m outlines (the 1:110m ones are too coarse for the UAE); a Mercator
projection, so a region zoomed into keeps its shape; each line bows by a fixed share of its
length (more for a flight than a train or bus, so two modes between the same places stay apart)
and is not the great circle; a route across the date line is drawn out of one edge and in by the
other. Journeys with a place the app doesn't know are counted under the map.

**Test it:** open Travel, switch to Map, pick a year, a traveller, a mode: the map redraws and
zooms to what is left.

---

## E35 A clearer, better-looking app

Five passes over the whole web app, one at a time and in this order. Each changes how the app
looks and nothing about what it does. Look at each on a laptop and on a phone.

### S-35.1 Visual hierarchy

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §12

**Story:** As a user, I want each page to show me at a glance what it is, what its parts are and
which numbers matter, instead of everything at the same weight.

**Tasks**
- [x] Text roles as utilities in `web/app/globals.css`: `page-title`, `section-title`,
  `field-label`, `table-head`. Pages use a role, not a size and a weight.
- [x] Every page has one page title (24px semibold), larger than anything else on it.
- [x] Card and panel titles are section titles (16px semibold), a clear step above their content.
- [x] Field labels and column headers are small, medium and grey: quieter than the value they name.
- [x] Invoices and Transactions: the merchant and the amount lead; date, country, category,
  account and source are grey.
- [x] Sidebar: the page being shown is filled and semibold, the other tabs grey.
- [x] Travel: "Add journey", the page's one action, is the filled button.

**Acceptance criteria:** Playwright (`e2e/hierarchy.spec.ts`): every tab has exactly one page
title and nothing in the page is larger; title, section title and label step down in size; a label
is smaller and greyer than its value; the sidebar marks the current page; no tab fails to hydrate.

**Test it:** open Overview, Invoices, Recurring, Settings and Accounts on a laptop and a phone. The
page title is the first thing you read, then the section titles, then the figures; labels and
secondary columns stay in the background.

### S-35.2 Eight-point grid

**Status:** Done · **Size:** L · **Depends on:** S-35.1 · **Architecture:** §12

**Story:** As a user, I want spacing that is even everywhere, so pages look ordered.

**Tasks**
- [x] Every gap, padding, margin and fixed height in the app is a multiple of 8px, with 4px
  allowed inside a control (icon to text, label to field). No `0.5`, `1.5`, `2.5`, `3`, `3.5`,
  `5` or arbitrary spacing values.
- [x] One spacing for each job, as named values: page padding, between sections, inside a card,
  between a card's rows, between a label and its field.
- [x] Controls (buttons, inputs, selects) are 32 or 40px high; phone touch targets at least 40px.

**Acceptance criteria:** a Vitest check over `web/app` and `web/components` that fails on a
spacing class off the grid. Playwright: on each tab the cards' padding and gaps measure as
multiples of 8.

**How it was built:** the rule is `web/lib/spacing-grid.ts` (0, 4px and multiples of 8; icons on
the 4px step up to 24px; lengths relative to the screen or the safe area are left alone; widths are
not checked, since columns follow their content). The static check can't tell the inside of a
control, so it allows 4px anywhere and the Playwright check holds cards to 8. 12px, the commonest
value off the grid, became 16px as a box's or a cell's padding and 8px between rows or neighbouring
controls. Button sizes `xs` and `sm` are gone: controls are 32px, and 40px on a phone. The email
list's tick, retry and menu targets are 48px (they were 44px), and the phone's bottom bar is 56px.
Left small on purpose: the remove buttons drawn on a photo or inside a chip (24px).

**Test it:** open each tab on a laptop and a phone: cards line up and gaps repeat.

### S-35.3 Four-size type scale

**Status:** Done · **Size:** M · **Depends on:** S-35.2 · **Architecture:** §12

**Story:** As a user, I want text in a few sizes only, so each size means something.

**Tasks**
- [x] Four sizes for the whole app, set in `globals.css` and carried by the S-35.1 roles: page
  title, section title, body, label. Headline figures use the page title size.
- [x] Two weights: regular and semibold (medium only inside the label role).
- [x] Remove every other size (`text-lg`, `text-xl`, `text-[10px]`, `text-[11px]`,
  `text-[0.8rem]`), with line heights on the 8-point grid.

**Acceptance criteria:** a Vitest check that fails on a text size outside the four. Playwright:
the visible text of each tab uses at most four font sizes.

**How it was built:** the sizes are Tailwind's own names with the rest of its scale removed
(`--text-*: initial` in `globals.css`): `text-xs` 12/16 label, `text-sm` 14/24 body (the default,
set on `<body>`), `text-base` 16/24 section title, `text-2xl` 24/32 page title. A class off the
scale draws nothing, and `web/lib/type-scale.ts` fails on one, on any `leading-*` (the line height
comes with the size), on `font-medium` or `font-bold` as a class, and on a literal `fontSize` off
the scale (chart ticks, the map's labels). Two roles are new: `figure` (a headline figure) and
`label-text` (a chip or a count: the label's size and medium weight, its own colour). What was
medium became semibold where it leads (merchant, amount, a name, a sub-heading) and regular on
buttons. Body lines went from 20px to 24px high, so table rows are 40px. A field on a phone keeps
16px text, because iOS zooms in on anything smaller. At 24px an amount no longer fits half a
phone's width, so the figure cards of Overview, Insights and Recurring are one column on a phone,
and Travel's spend has a row of its own above its four counts.

**Test it:** open each tab: no text looks slightly bigger or smaller than its neighbours.

### S-35.4 Layered glass

**Status:** Done · **Size:** L · **Depends on:** S-35.3 · **Architecture:** §12

**Story:** As a user, I want surfaces that sit visibly on top of each other, so I can tell the
page, a card and a menu apart.

**Tasks**
- [x] Three levels as named values: the page, a card or panel on it, and what floats over both
  (sidebar, phone header and bottom bar, menus, sheets, the selection bar).
- [x] Floating surfaces are translucent with a background blur, a hairline light border and a soft
  shadow; cards are a lighter version. A plain fallback where blur isn't supported or "reduce
  transparency" is on.
- [x] Text keeps a contrast of at least 4.5:1 on every level, light and dark.

**Acceptance criteria:** Playwright: the sidebar, bottom bar and an open menu have a backdrop
blur; text contrast on a card and on a menu is at least 4.5:1.

**How it was built:** the levels are `surface-page`, `surface-card` and `surface-float` in
`globals.css`, each carrying its fill, border colour, shadow and blur. The page went from white to
a light grey so a card shows on it. `Card` and the bordered boxes a page is made of (tables, lists,
figure tiles, forms: about sixty) are cards; one inside another draws its outline only. Boxes with
a tint, warnings and dashed empty states are content and were left. To hold 4.5:1 on the grey
page, label grey is darker (`--muted-foreground`), and the tints became 5% black so they show on
every level. Found by the dark check and fixed: chart axis labels used the chart library's own
grey, and the notification count was white on light red. `web/lib/surfaces.test.ts` fails on a
hand-made surface (`bg-card`, `bg-background/80`, `backdrop-*`). Outline buttons have no fill of
their own now, so they take the level they sit on. The sidebar is glass too, but nothing passes
under it until S-35.5 puts a glow behind the page. Nothing in the app switches to dark, so the
dark values are checked by the test only.

**Test it:** scroll a long page on a phone: content shows softly through the header and bottom
bar. Open a menu over a table.

### S-35.5 Ambient light

**Status:** Done · **Size:** M · **Depends on:** S-35.4 · **Architecture:** §12

**Story:** As a user, I want a soft light behind the app, so the glass has something to show and
the app feels less flat.

**Tasks**
- [x] A fixed, very soft colour glow behind every page (two or three blurred gradients), light and
  dark versions, that never reduces text contrast.
- [x] Cards pick the light up: a faint top highlight and a shadow tinted to match.
- [x] Still, not animated, unless it costs nothing; none of it moves with "reduce motion" on.

**Acceptance criteria:** Playwright: the glow is present behind each tab and takes no pointer
events; text contrast holds as in S-35.4.

**How it was built:** one `<div>` in the root layout with the `ambient-light` utility
(`globals.css`): fixed to the screen, under everything, no pointer events, so it is behind sign-in
too. Three radial gradients that fade to nothing, from `--ambient-1` (blue, top left),
`--ambient-2` (violet, top right) and `--ambient-3` (warm, bottom right), each at most 50% strong,
with their own dark values. No blur filter: a fading gradient is already soft, and a blurred
full-screen layer is slow on a phone. It is still, so "reduce motion" has nothing to stop. Cards
take the light through `--surface-card-shadow`: a slightly stronger top highlight and a shadow in
the glow's blue instead of black. "Never reduces contrast" is held as "never under 4.5:1": the
S-35.4 contrast measure moved to `e2e/contrast.ts` and now takes the page to be each colour it can
be (bare, under each glow colour at its strongest, under all three at once) and counts the lowest
ratio. `lib/ambient.test.ts` holds the stylesheet; `e2e/ambient.spec.ts` measures each tab.

**Test it:** open Overview on a laptop and a phone, light and dark.

### S-35.6 No lost edits, no misleading figures

**Status:** Done · **Size:** M · **Depends on:** S-35.5 · **Architecture:** §12

**Story:** As a user, I want what I type to be kept and every figure to mean what it says, so I
can trust the app.

From the UX check of 2026-12-31, on demo data: in Review, a changed merchant followed by "Approve
as is" approved the invoice and threw the change away.

**Tasks**
- [x] Review: once a field is edited, "Approve as is" becomes "Save and approve", which saves
  first and approves only if the save worked.
- [x] Ask before unsaved invoice edits are lost: Previous and Next in Review, a link or Back inside
  the app, closing or reloading the tab. No question when nothing was edited.
- [x] Overview bars: every row's track has the same width, with or without the sub-category arrow,
  so bar lengths compare.
- [x] Overview: keep the figures the date range doesn't change ("This month", "Year to date", the
  12-month trend) apart from the ones it does, and label each group.
- [x] Insights: when the period before has no spending, say "No earlier data to compare" once
  instead of "New" on every figure, and don't show "Change by category" as growth.
- [x] Loans: the loan's amount ("Of AED 30,000.00") goes under "Left", not "Next payment". An
  active loan whose next payment date has passed doesn't show it as upcoming.

**Decided (2027-01-02):** the 12-month trend ends on the range's last month, so it sits under "In
the range", titled "12 months to Mar 2026"; "Right now" holds "This month" and "Year to date". A
next payment that has passed reads "Not seen yet", with "Was due …" under it.

**Acceptance criteria:** Playwright: an edit followed by "Save and approve" is in the saved
invoice; leaving with an edit asks, and without one doesn't; all category bar tracks on the Overview
have the same width. Vitest: Insights with an empty period before shows no "New"; a past next
payment isn't shown as upcoming.

**Test it:** in Review, change a merchant and approve: the invoice has the new name. Change
another and press Next: the app asks first. On the Overview pick one past month: it is clear which
figures changed.

### S-35.7 Invoice page to read first, and invoice cards on phones

**Status:** Done · **Size:** L · **Depends on:** S-35.6 · **Architecture:** §12

**Story:** As a user, I want to see what a bill is before I'm asked to edit it, and to see amounts
in the list on my phone.

**Tasks**
- [x] The invoice page opens to read: merchant, total, date, status and items first, next to the
  document. "Edit" opens today's form; saving or cancelling goes back to reading.
- [x] "Paid with" and "Add to a trip" go below the invoice, on the invoice page and in Review.
- [x] An invoice that needs review opens ready to edit, with its failing fields shown.
- [x] On a phone the merchant and total are on the first screen, above the document.
- [x] Line items fit a laptop without scrolling sideways, category included; on a phone each item is
  a card.
- [x] Invoices on a phone: a card per invoice with merchant, amount, date and status, like
  Transactions. Ticking, bulk delete and approve, and a way to sort still work.

**Acceptance criteria:** Playwright: at 380px no part of the Invoices list or the invoice page
scrolls sideways, and each invoice card shows its amount and status; at 1440px the line items don't
scroll sideways; a processed invoice shows no input until "Edit" is pressed.

**Test it:** on a phone, open Invoices: amounts show without swiping. Open one: the merchant and
total are at the top. Press Edit, change the date, save.

### S-35.8 Plain words, shorter pages and one accent colour

**Status:** Ready for test · **Size:** L · **Depends on:** S-35.7 · **Architecture:** §12

**Story:** As a user, I want plain words, less scrolling and a colour that shows me what matters.

**Tasks**
- [x] Plain labels: "Processed" to "Done", "Statement only" to "No invoice", "Excluded" to "Not
  counted", "Batches" to "Uploads", "POS" to "Card machine", and the menu's "Accounts and
  statements" to "Accounts". Labels only: stored values don't change.
- [x] One set of category names: the Invoices list and filter use the Overview's names.
- [x] "Paid from": invoices waiting for a statement say "no statement yet", not "to fix".
- [x] Phones: the filters of Overview, Invoices, Transactions and Assets sit behind one "Filters"
  button that shows how many are on; search stays visible. Overview and Insights get "This month",
  "Last month", "This year" and "Last 12 months".
- [x] Upload: an open batch shows 20 documents, then "Show more". Documents that need something from
  the user come first.
- [x] Settings: a section menu that jumps to each part; existing `/settings#...` links still work.
- [x] A page-not-found page inside the app, with its menu and a link to the Overview. The question
  before deleting one invoice names its merchant and amount.
- [x] One accent colour for charts, the main button and the current tab, light and dark, at the
  contrast S-35.4 asks for. Fields get a fill of their own, so they show on the page.
- [x] Overview shows placeholders while it loads. Right-aligned column heads line up with the rest.

**Acceptance criteria:** Vitest: each new label; both category lists give the same names.
Playwright: a batch of more than 20 shows 20; an unknown address shows the menu; at 380px one
"Filters" button replaces the filter fields; the contrast test passes with the accent colour.

**Test it:** open Overview, Invoices, Upload and Settings on a phone and a laptop. Every label is
clear without help, and the figure or button that matters stands out.

**How it was built**
- An invoice's category is now the top-level spending category holding most of its lines' amount
  (`api/app/invoices/router.py`, `_Categories`). The Category filter finds an invoice under every
  top-level category it has a line in, as the Overview counts it. The reader's `extras.category`
  stays in the data but is no longer shown.
- "Paid from" puts an unlinked invoice dated after the newest statement day (its period's end, else
  its date, else its latest row) under "No statement yet" (`account:awaiting`), not "to fix".
- Phones: `components/ui/filter-sheet.tsx` draws the fields twice, in line from `sm` and in the
  panel with ids prefixed `sheet-`. The Overview has one "Filters" panel on a phone: its range and
  country sit above "What to count". Quick ranges are in `lib/date-presets.ts`; Tax keeps its own
  range without them.
- The accent is blue, `--primary` (`oklch(0.5 0.19 262)` light, `oklch(0.72 0.14 258)` dark), with
  the charts in its shades and `--field` as the fields' fill.
- The unknown-address page is `app/(app)/not-found.tsx`, reached through `app/(app)/[...missing]`.

## E36 Fixes from the code review

From the code review of 2026-12-31 (the earlier review's findings rechecked on `main`, plus a review
of `4a2ff66..HEAD`). Numbers in brackets are the review's: `#n` from the new-code review, `Hn`, `Mn`
and `Ln` from the earlier one. M2 ("Approve as is" drops edits) is in S-35.6. Every fix starts with a
test that reproduces the bug.

### S-36.1 Split parts keep their files

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §5, §7 ·
**Files:** `app.documents.fixes`, `app.documents.splitting`, `app.pipeline.preprocess`

**Story:** As a user, I want fixing one part of a split upload to change only that part, so the
original and its other parts are never lost.

**Tasks**
- [x] "Replace file" and "Replace page" on a split part delete only files that part owns, never a
  key the original or another part still points at [#1].
- [x] A split part that gets a file of its own is preprocessed from that file: it is no longer
  treated as pages copied from the original [#2].
- [x] "Try again" on a receipt cut from a photo keeps its crop and doesn't go back to the whole
  photo [#3].

**Acceptance criteria:** pytest: split a PDF into two parts, replace part 1's file with a PDF:
the original's file and part 2's pages still open, and part 1 gets pages from the new file. Same
with "Replace page". A cropped receipt that is tried again has the crop's size.

**Test it:** upload a PDF with two bills, split it, replace the file of the first part with another
PDF. Both parts show pages, and the original still opens.

### S-36.2 Safe sign-in redirect, and Gmail sync that can't get stuck

**Status:** Done · **Size:** S · **Depends on:** none · **Architecture:** §11, §13 ·
**Files:** `web/lib/redirect.ts`, `app.google.sync`, `app.google.gmail`, `app.google.review`

**Story:** As a user, I want signing in to keep me on this app, and one odd email never to stop my
Gmail sync.

**Tasks**
- [x] `safeNextPath` resolves `next` against the current origin and keeps it only when the origin
  is the same; tabs, newlines and other control characters are refused [M9].
- [x] NUL characters are stripped from all mail text before it is saved [H4].
- [x] `_save` runs inside the `try`, so a failed save sets the status to failed; a message that
  fails on its own is stored as a stub and the sync position moves past it [H4].

**Acceptance criteria:** Vitest: `/\t//evil.example/login`, `/\n/evil.example` and the
review's other inputs go to the home page; normal paths with a query are kept. pytest: an email
with a NUL in its body is saved without it; a message that fails to save doesn't stop the next
sync, and the account's status says what happened.

**Test it:** open `/sign-in?next=%2F%09%2Fevil.example%2Flogin` and sign in: you land on the
Overview. Run a Gmail sync: it finishes.

### S-36.3 Salary, loans and the right transaction types

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §9, §10 ·
**Files:** `schemas/txn_type/`, `app.statements.classify`, `app.loans.detect`,
`app.statements.special`

**Story:** As a user, I want my salary counted as income and each loan shown once, as long as its
statement is there.

**Tasks**
- [x] "SALARY DISBURSEMENT" and similar are typed as salary: the loan rule no longer matches a bare
  "disbursement" or "disbursal", or salary words are tried first. A new rules version, the old one
  kept [#4].
- [x] Two loans don't merge: the paying account's number is never read as the loan number, and the
  grouping key includes the lender [#7].
- [x] Deleting a statement works loans out again, so a loan seen only on it goes away [#9].

**Acceptance criteria:** pytest: "SALARY DISBURSEMENT" is salary and "LOAN DISBURSEMENT" a loan
disbursal; two lenders' loans with the same paying account stay two loans; a loan disappears when
its only statement is deleted.

**Test it:** check last month's salary on the Overview's income. Delete a statement that was the
only one for a loan: the loan is gone from Loans.

### S-36.4 Duplicates and repeats that don't remove real spending

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §9.3, §10.1 ·
**Files:** `app.documents.duplicates`, `app.statements.overlap`, `app.documents.service`

**Story:** As a user, I want two real purchases that look alike to both count.

**Tasks**
- [x] Invoices without invoice numbers are near-duplicates only when the amounts are equal and the
  printed time or line items agree; when unsure, suggest instead of excluding [M3].
- [x] Statement rows that both print a posting date must have the same posting date to be one
  transaction, and a different running balance rules a match out [M6].
- [x] "Not a repeat" on a row merged as an overlap counts it again and keeps it counted [M6].
- [x] Deleting a split upload refreshes every account its parts used, so rows on other statements
  aren't left marked as duplicates [#5].

**Acceptance criteria:** pytest: Careem rides of 20.00 and 20.10 on one day both count (40.10);
two AED 50 Salik rows with different posting dates on consecutive statements both count (100);
"Not a repeat" survives a re-run; after deleting a split upload, the other statement's matching rows
count again.

**Test it:** upload two consecutive card statements with a repeated top-up: the Overview counts
each top-up once per real charge.

### S-36.5 Transfers, instalments and refunds counted once

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §10 ·
**Files:** `app.statements.transfers`, `app.statements.reclassify`, `app.statements.classify`,
`app.matching.engine`

**Story:** As a user, I want a purchase never hidden as a card payment, and no amount added or taken
away twice.

**Tasks**
- [x] A debit already typed as a purchase pairs with a card's "payment received" only with a signal
  on the debit side too; otherwise it's asked about [M4].
- [x] Merchant type rules leave instalments linked to a purchase alone [M5].
- [x] Rows left untyped after a failed AI call are typed again by a beat job, and the Overview shows
  how many are waiting [M7].
- [x] A reversed charge linked to its invoice in the same run takes off the refund once [#8].

**Acceptance criteria:** pytest: AED 500 at Lulu plus a card's AED 500 payment received the next
day keeps 500 in spend; a 3,600 purchase with a 300 instalment stays 3,600 after a "purchase" rule;
an untyped row is typed by the job; the review's reversed-charge case subtracts once.

**Test it:** on the Overview, the untyped count is 0 after the job runs, and totals for a month with
a card payment don't change.

### S-36.6 Corrections that stay

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §7, §8 ·
**Files:** `app.pipeline.save`, `app.documents.merging`, `app.pipeline.triage`,
`app.flights.service`

**Story:** As a user, I want my corrections kept, or to be told before they're lost.

**Tasks**
- [x] Re-reading a document (merge, split, try again) sets it back to "needs review", and the app
  warns first when it has corrections [M1].
- [x] The "not what you said it was" choice is always kept, so a document in review has its
  buttons [#6].
- [x] Editing a journey changes its AED amount only when the price or currency changed, and keeps
  its invoice link [#10].

**Acceptance criteria:** pytest: a corrected total, then a merge, leaves the document "needs
review"; the triage choice survives the case the review names; a journey edit of the seat only
keeps the AED amount and the link. Playwright: the warning shows before a re-read of a corrected
document.

**Test it:** correct a total, accept a "Merge?" suggestion: the app warns, and the result is back in
Review.

### S-36.7 Trusted senders, private data and sign-in limits

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §11, §13 ·
**Files:** `app.google.sender_rules`, `app.registry.redact`, `app.registry.generator`,
`app.registry.proposals`, `app.statements.merchants`, `app.budget.service`, `app.auth`

**Story:** As a user, I want a faked email, another user's documents or a missing price never to
change my data or leak it.

**Tasks**
- [x] "Always process" applies only when Gmail's own `Authentication-Results` header shows DMARC
  pass; otherwise the email goes to review [M14].
- [x] Redaction catches spaced and dashed card numbers, Emirates IDs and PANs; `few_shots` is no
  longer stored and existing rows are cleared by a migration; payee names are cached per user [M13].
- [x] A generated type switches on only with samples from two different users or an admin's
  approval [M12].
- [x] A budget can't be set while a configured model has no price, and manual Gmail searches count
  against it [M15].
- [x] Sessions have an absolute limit as well as the idle one [L1].

**Acceptance criteria:** pytest: a spoofed always-process email without DMARC pass waits for
review; `redact()` masks `4111 1111 1111 1111`, `784-1990-1234567-1` and an Indian PAN; isolation
test for per-user payee names; one user's two samples don't switch a type on; a session past the
limit is refused.

**Test it:** send yourself a mail that fails DMARC from an always-process sender: it shows in "New
from Gmail" for review.

### S-36.8 Production containers without root or spare secrets

**Status:** Done · **Size:** L · **Depends on:** none · **Architecture:** §15 ·
**Files:** `api/Dockerfile`, `web/Dockerfile`, `docker-compose*.yml`, `app.google.render`,
`Makefile`

**Story:** As the owner, I want the public app to run built images as a normal user, each service
with only the secrets it needs.

**Tasks**
- [x] A production Compose file used by `make up-tunnel`: built images, `next build`, no source
  mounts, no reload, restart policies [M10].
- [x] API and worker run as a non-root user; each service gets only its own secrets instead of the
  whole `.env` [M11].
- [x] Email rendering runs with Playwright's Chromium sandbox on, with no secrets and no network
  [M11].
- [x] CSP without `unsafe-eval`; API docs and schema off outside development; `cloudflared`
  pinned [M10, L7].
- [ ] User task: change `POSTGRES_PASSWORD` from the placeholder and `chmod 600 .env` on the Windows
  machine (steps in `docs/setup/production.md`) [M11, L7].

**Acceptance criteria:** `docker compose ... exec api id -u` isn't 0; `next build` runs in CI;
the worker can't read the web's secrets; `/api/docs` gives 404 in production; e2e passes against
the production stack.

**Test it:** `make up-tunnel`, then upload a bill and sync Gmail on invoices.eveenara.com.

### S-36.9 Restore that can't lose the database

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §14 ·
**Files:** `app.backup`

**Story:** As the owner, I want a failed restore to leave the live data as it was, and more than
one backup to choose from.

**Tasks**
- [x] Restore loads into a new database, checks it (migration version, row counts), and only then
  swaps it with the live one; a failure leaves the live one untouched [M16].
- [x] Keep several backups (e.g. 7 daily and 4 weekly), with a setting for how many.

**Acceptance criteria:** pytest: a restore that fails halfway leaves the live database
unchanged; a good restore swaps; old backups are pruned to the setting.

**Test it:** run a backup, then a restore from it on the `check-migrations` stack; the data matches.

### S-36.10 A web app that recovers from interruptions

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §12 ·
**Files:** `web/lib/use-document-events.ts`, `web/lib/upload.ts`,
`web/components/scan/scan-screen.tsx`, `web/components/shell/`,
`web/components/viewer/pdf-page.tsx`, `app.overview.service`

**Story:** As a user, I want the app to keep working after a dropped connection, a big folder or a
slow scan, and dates to follow my time zone.

**Tasks**
- [x] Live status reopens with backoff after any error [M18].
- [x] Uploads retry on 429 after the time the server gives [M18].
- [x] Photos added while a scan is sending stay and are sent next [M18].
- [x] Starting or leaving "view as" reloads the other tabs [M18].
- [x] Sign-out shows an error when it fails instead of leaving the session open [L5].
- [x] pdf.js gets its `wasm`, `cmaps` and `standard_fonts` folders, and a failed decode falls back
  to the page image [M17].
- [x] "This month" and card due labels use the user's time zone, not UTC [L3].

**Acceptance criteria:** Vitest for each item in `web/lib`; component tests for the scan screen
and the user menu [L8]; Playwright: a folder of 80 small files all upload; a CCITT scan shows its
page. pytest: at 01:00 Dubai on the 1st, "This month" is the new month.

**Test it:** upload a folder of 80 photos on the phone: all arrive. Turn Wi-Fi off and on while a
document is processing: its status still updates.

### S-36.11 Checks before every merge

**Status:** Done · **Size:** M · **Depends on:** none · **Architecture:** §15 ·
**Files:** `.github/workflows/ci.yml`, `app.llm`, `web/e2e/`

**Story:** As the owner, I want lint, tests and e2e to run on every push and pull request, without
real AI calls.

**Tasks**
- [x] CI runs on push and pull request [M19].
- [x] A fake AI provider, chosen by setting, answers from recorded fixtures; the e2e upload tests
  use it [M19].
- [x] E2e runs in CI; the flaky tests listed in the backlog are fixed or listed as known [M19].

**Acceptance criteria:** a pull request shows lint, test and e2e checks; e2e runs with no Foundry
keys set.

**Test it:** push a branch and open a pull request: all checks run and pass.

### S-36.12 Text-first statements read every row

**Status:** Done · **Size:** S · **Depends on:** none · **Architecture:** §9 ·
**Files:** `app.statements.extract`, `app.llm.claude_foundry`

**Story:** As a user, I want text-first statement reading (`STATEMENT_TEXT_FIRST`) never to drop
rows, before it's turned on.

**Tasks**
- [x] A page whose text is over the limit is read from the image instead of being cut [#11].
- [x] Statement text is escaped so it can't close the data block and add instructions [#12].
- [x] Claude replies cut off at the token limit are detected and retried or failed, as the GPT
  provider does [L6].

**Acceptance criteria:** pytest: a page of 20,000 characters goes to the image path; text holding
the closing tag stays inside the data block; a `max_tokens` stop reason raises.

**Test it:** with `STATEMENT_TEXT_FIRST=true`, upload a dense statement: the row count matches the
statement.
