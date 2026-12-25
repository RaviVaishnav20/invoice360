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
- [ ] Back on every detail page (statement, invoice, trip, recurring payment, invoice type)
  returns to the page it was opened from, labelled by it ("Back to upload"); opened from outside
  the app (a notification, an email, a new tab), it goes to the page's home tab as today.
- [ ] Coming back restores the list's filters, page, scroll position and open document panel.
- [ ] "Open statement" from a check that doesn't add up opens the statement at that check and
  its page.
- [ ] After fixing an item opened from a list, **Next to fix** opens the next one in that list.
- [ ] Similar issues found while building it (a fixed back link, a list that forgets its place)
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
- [ ] Triage v4 (`schemas/triage/v4/`; v3 stays for the evaluation comparison): for each separate
  bill, its page range, and for each page how many receipts are on it.
- [ ] Bills on separate pages split the document: each becomes a new document in the same batch
  with only its pages, and goes on through extraction, validation and enrichment on its own.
- [ ] New status `split` for the original: it points at its parts (`split_from` on each part), is
  never counted, and shows in the batch list and document panel as "Split into 4 invoices" with a
  link to each part. Each part's panel links back to the original.
- [ ] Running triage or the split again never makes more parts; an exact re-upload of the same PDF
  is still caught as a re-upload.
- [ ] Parts of one split are never auto-merged or suggested as a merge with each other (S-17.3),
  and are not near-duplicates of each other when their invoice numbers differ.
- [ ] The "several receipts" message no longer says "photo" for a PDF.
- [ ] New columns and statuses get RLS where they hold user data, and an isolation test.
- [ ] Add the noon-style case to the triage evaluation (`make eval`).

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
- [ ] Find each receipt's box with OpenCV (paper outlines against the background) and check the
  count against triage's; when they disagree, use the boxes from the model (a v4 triage field).
- [ ] Crop and deskew each box; each becomes a part (`split_from` plus its box) that goes through
  the quality gate and the normal pipeline. Works on a page handed over by S-34.11 too.
- [ ] When boxes overlap, the counts still disagree, or a crop fails the quality gate, the document
  is `needs_review` with "Mark the receipts": draw or adjust a box on the image; saving the boxes
  makes the split.
- [ ] The same boxes never make new parts; changed boxes replace the parts.
- [ ] The "photograph separately" message is gone.

**Acceptance criteria:** pytest: fixture photos of 2 and 3 receipts give 2 and 3 crops; disagreeing
counts give `needs_review`; saved boxes replace earlier parts without duplicates; isolation of the
parts. Playwright: drawing 2 boxes on a seeded photo makes 2 parts.

**Test it:** photograph three receipts on a table and upload it: Upload shows "Split into 3
invoices" and each opens its own crop. For a photo where one receipt isn't found, "Mark the
receipts" lets you draw it.
