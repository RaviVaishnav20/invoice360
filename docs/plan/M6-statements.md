# M6 — Bank and card statements

**Goal:** debit and credit card statements from UAE and Indian banks are read accurately and give
the full spending picture:
- which card or account paid for each product
- statement-only spend
- cash
- own transfers excluded
- every dirham counted once

**Demo at the end:** one month of statements from a UAE credit card and an Indian savings account:
- every running balance passes its check
- transactions link to that month's invoices
- rent and fuel show as statement-only spend
- the card bill payment and the AED→INR transfer are excluded, and the transfer's cost is counted
  as a fee
- the admin's view shows spending but no balances

---

## E24 — Accounts and statement passwords

### S-24.1 Accounts and cards
**Depends on:** S-2.4 · **Size:** M · **Refs:** §9.1

**Story:** As a user, I want to register my bank accounts and cards, so statements and transfers are
understood.

**Tasks**
- [x] `accounts` table, with row-level security:
  - bank, country, type (savings, current, credit card, debit card, wallet)
  - last4, currency, nickname, card_member, type_key, status
- [x] Settings → Accounts and cards: add, edit, archive.
- [x] Only the last 4 digits are ever accepted or stored; full numbers are rejected.
- [x] Add the "Accounts and statements" tab to the shell, hidden from admin view-as.

**Acceptance criteria:** a user adds "ENBD Visa ••4821 (AED)" and "HDFC Savings ••7788 (INR)", and
another user and the admin's view-as can't see them.

**Automated tests:** isolation; `app_admin` has no access; last-4 validation.

### S-24.2 Password store
**Depends on:** S-24.1, S-1.3 · **Size:** M · **Refs:** §9.2, §15

**Story:** As a user, I want to save each bank's statement password once, safely.

**Tasks**
- [x] `document_passwords` table, with row-level security: account or bank, encrypted password,
  hint, `ask_every_time`, `last_used_at`.
- [x] API is write-only:
  - after saving, it returns only "saved" and the hint
  - there's an endpoint to replace or delete a password
- [x] `unlock(document)`:
  1. Work out the bank (from upload choice, file name, or later the email sender).
  2. Try the user's passwords for that bank.
  3. Decrypt in memory only.
- [x] Settings → Statement passwords: add for an account or a bank, replace, delete, "ask every
  time" (agreed when the story started; nothing else lets a user save one).
- [x] Log-safety test: capture all logs during an unlock and check the password never appears.

**Acceptance criteria:** a saved password unlocks that bank's encrypted PDF, and the API never
returns it.

**Automated tests:** encryption round trip; write-only API; the log-capture test; isolation.

### S-24.3 "Password needed" flow
**Depends on:** S-24.2, S-5.3 · **Size:** S · **Refs:** §9.2

**Story:** As a user, I want to be asked for a password only when the saved ones don't work.

**Tasks**
- [x] `password_needed` documents show a prompt: password field, "Save for this account/bank", and
  an optional hint.
- [x] On success, the pipeline continues. The original file stays encrypted on disk.
- [x] A wrong password says "That password didn't work. Try again." Five attempts per document.
- [x] Password-protected *invoices* (e.g. Indian telecom bills) use the same flow.

**Acceptance criteria:** entering and saving a password once means next month's statement from that
bank unlocks by itself.

**Test it:** upload a protected statement, enter its password with "save", then upload another
statement from the same bank: no prompt appears.

---

## E25 — Reading statements

### S-25.1 Statement schemas and routing
**Depends on:** S-24.1, S-10.2, S-6.2 · **Size:** L · **Refs:** §5.1, §5.2, §9

**Story:** As a user, I want bank and card statements recognised and read with a prompt made for
that bank.

**Tasks**
- [x] Schema files:
  - `schemas/base/statement.v1.json`
  - `schemas/statements/{bank_account,credit_card}.v1.json`
  - region rules for statements (UPI/NEFT/IMPS, Dr/Cr markers, lakh grouping, FX columns, Arabic
    descriptions)
- [x] Seed `generic.{ae,in}.{bank_account,credit_card}` types with `family = statement`.
- [x] Triage routes `bank_statement` and `card_statement` to the statement pipeline. This replaces
  the "parked" state from S-6.2.
- [x] Account matching by bank + last 4. An unknown account is added automatically, with a
  notification.
- [x] Bank-specific statement types switch on automatically through E11, using the statement
  checks as validators. (Agreed when the story started: statements read with a generic type
  collect samples in their proposal; generation waits for the statement checks of S-25.3, see the
  backlog.)

**Acceptance criteria:** a statement from a registered card is routed, matched to its account, and
uses a statement type.

**Automated tests:** routing; account matching; auto-adding an account.

### S-25.2 Page-by-page extraction
**Depends on:** S-25.1 · **Size:** L · **Refs:** §9.3

**Story:** As a user, I want long statements read completely, with no missing or duplicated rows.

**Tasks**
- [x] `statements` and `transactions` tables, with row-level security.
- [x] Extract each page in parallel, giving rows plus page totals where printed.
- [x] Join the pages and repair rows split across a page break.
- [x] Save the statement header (period, balances, card fields) and its transactions.

**Acceptance criteria:** a 12-page statement imports with exactly as many rows as the bank shows.

**Automated tests:** merge and page-break repair on fixtures.

### S-25.3 Balance checks and statement review
**Depends on:** S-25.2 · **Size:** M · **Refs:** §9.3

**Story:** As a user, I want any misread row caught and shown, not quietly saved.

**Tasks**
- [x] Row check: balance = previous balance ± amount.
- [x] Statement checks:
  - bank account: opening + credits − debits = closing
  - card: previous balance + purchases − payments/refunds + fees/interest = total due
- [x] Any failure → `needs_review`.
- [x] Statement review screen: the rows table next to the page image, failing rows highlighted, and
  edits re-run the checks.

**Acceptance criteria:** changing one amount in a fixture makes exactly that row and the statement
total fail; fixing it clears both.

**Automated tests:** check functions; partial-failure fixture.

### S-25.4 CSV and Excel statements
**Depends on:** S-25.2 · **Size:** M · **Refs:** §9.3

**Story:** As a user, I want CSV or Excel downloads from online banking read exactly, without AI per
row.

**Tasks**
- [x] Detect CSV/XLSX statements.
- [x] The first file of a bank type → one AI call maps the columns and formats (dates, Dr/Cr,
  amount signs). Save the mapping in `column_mapping` on the type version.
- [x] Later files are parsed by plain code (pandas/openpyxl). Same checks as PDFs.

**Acceptance criteria:** the second CSV from the same bank makes no AI calls and passes every
balance check.

**Automated tests:** parsing with a saved mapping; Dr/Cr and negative-in-brackets formats.

### S-25.5 Overlaps and coverage
**Depends on:** S-25.2 · **Size:** M · **Refs:** §9.1, §9.3

**Story:** As a user, I want overlapping or repeated statements imported without duplicates, and to
see which months are missing.

**Tasks**
- [x] Remove duplicate transactions within an account by date, amount, and reference or description
  similarity.
- [x] Coverage per account per month (covered / partial / missing). Gaps are listed in the Accounts
  tab.

**Acceptance criteria:** uploading January twice and a Jan–Feb statement adds no duplicates, and
March shows as missing.

### S-25.6 Instalments, reversals and foreign currency
**Depends on:** S-25.2 · **Size:** M · **Refs:** §9.3

**Story:** As a user, I want card quirks handled so spend isn't inflated.

**Tasks**
- [x] Instalment plans (EMI / Easy Payment Plan): the original purchase stays as spend, and the
  monthly instalment rows become `instalment` (excluded) and are linked to it.
- [x] Charge + reversal of the same amount pair up and cancel out.
- [x] Foreign-currency rows store the original amount, currency, the bank's rate and the FX fee.

**Acceptance criteria:** a AED 3,600 purchase turned into 12 instalments counts as AED 3,600 once.

**Automated tests:** instalment, reversal and FX fixtures.

---

## E26 — Transaction enrichment

### S-26.1 Merchant names from bank descriptions
**Depends on:** S-25.2 · **Size:** M · **Refs:** §9.4

**Story:** As a user, I want cryptic bank descriptions turned into real merchant names.

**Tasks**
- [x] Parsing rules for:
  - POS: merchant, city, country code
  - UPI: `UPI/<ref>/<payee>/…`, the VPA
  - NEFT, IMPS and RTGS references
  - ATM
- [x] Global `merchant_aliases`. Unknown descriptions go to a batched AI call (descriptions only)
  and are cached.

**Acceptance criteria:** "POS 4821 CARREFOUR MOE DUBAI AE" → Carrefour, Mall of the Emirates,
Dubai; "UPI/5123…/SWIGGY/…" → Swiggy.

**Automated tests:** a table of description examples from both countries.

### S-26.2 Transaction types, categories and spend status
**Depends on:** S-26.1, S-13.1 · **Size:** M · **Refs:** §9.4, §10.1

**Story:** As a user, I want each transaction understood: purchase, refund, salary, transfer, fee
or cash.

**Tasks**
- [x] Set `txn_type` (list in §9.4) from rules first, then a batched AI call for the rest.
- [x] Set the category from the merchant.
- [x] Set the first `spend_status` using §10.1; transfers and payments are finalised in E27.
- [x] Bank fees, interest and FX fees go under "Bank and transfer fees".

**Acceptance criteria:** salary becomes income, an ATM withdrawal becomes cash, and an annual card
fee becomes a fee.

---

## E27 — Own transfers and cash

### S-27.1 Own transfers and card bill payments (same currency)
**Depends on:** S-26.2 · **Size:** M · **Refs:** §10.2

**Story:** As a user, I want money moving between my own accounts left out of my spending.

**Tasks**
- [x] Pairing job: a debit in account A and a credit in account B (both the user's), same amount,
  within 0–1 day, plus description signals (own name, "own account", the other account's last
  digits).
- [x] Card bill payment: a bank debit is matched to "payment received" on the card statement.
- [x] Store each pair in `transfer_pairs`; both sides become `own_transfer` or `card_payment` and
  are excluded.

**Acceptance criteria:** ENBD current → ENBD card payment AED 2,000 is excluded on both sides.

**Automated tests:** pairing scenarios, including two candidate counterparts.

### S-27.2 Cross-currency transfers and exchange houses
**Depends on:** S-27.1, S-12.1 · **Size:** L · **Refs:** §10.2

**Story:** As a user, I want money I send from the UAE to my Indian account recognised as my own,
and to see what it cost.

**Tasks**
- [x] Pairing for cross-currency transfers:
  - INR credit ≈ AED debit × reference rate, within a tolerance (setting, default 4%)
  - within 3 working days
  - description signals ("inward remittance", remittance app or exchange house names, own name)
- [x] Exchange houses: a card payment or cash withdrawal to an exchange house pairs with the inward
  remittance. A cash withdrawal used this way is removed from the cash pool.
- [x] Transfer cost = AED sent − (INR received ÷ reference rate) + any fees. Store it in
  `cost_aed` and show it as spend under "Bank and transfer fees".

**Acceptance criteria:** in a fixture where AED 5,000 is sent and the INR received is 2% below the
reference conversion, the pair is matched and excluded, and about AED 100 is counted as a fee.

**Automated tests:** tolerance edges; exchange-house scenario; cost calculation.

### S-27.3 Probable own transfers, the add-account prompt and payees
**Depends on:** S-27.1 · **Size:** M · **Refs:** §10.2

**Story:** As a user, I want transfers to my accounts that aren't in the app yet handled properly
from the start.

**Tasks**
- [x] A debit with own-transfer signals but no counterpart → `probable_own_transfer` (excluded,
  flagged).
- [x] Prompt: "Looks like a transfer to your own account (HDFC ••7788). Add it?"
  - Yes → add the account
  - Not mine → `sent_to_others`
- [x] When the other account's statement arrives later, pair automatically and reclassify.
- [x] `payees` table, with row-level security. Each payee has a kind (own / family / friend /
  merchant) and `counts_as_spend` (default yes for others).
- [x] Settings → Payees.

**Acceptance criteria:** a probable own transfer is excluded until confirmed. "Not mine" makes it
spend under Transfers to others, which can be switched off per payee.

### S-27.4 Cash pool and wallet top-ups
**Depends on:** S-26.2, S-7.3 · **Size:** M · **Refs:** §10.3

**Story:** As a user, I want cash withdrawals counted as spending, without my cash receipts adding
to it a second time.

**Tasks**
- [x] Cash withdrawals → spend under "Cash", in their currency.
- [x] Each month and currency, invoices with `payment_method = cash` draw down the pool. The pool
  never goes below zero; any extra counts as normal invoice spend.
- [x] The Overview shows "Cash (unaccounted)" = withdrawals − cash receipts.
- [x] Wallet top-ups count as spend, unless the wallet is added as an account (then they're own
  transfers).

**Acceptance criteria:** AED 500 withdrawn + a AED 120 cash restaurant receipt → Restaurants 120,
Cash (unaccounted) 380, total 500.

**Automated tests:** pool maths, including going over the pool and two currencies.

---

## E28 — Matching invoices and transactions

### S-28.1 Matching engine
**Depends on:** S-26.2, S-12.2 · **Size:** L · **Refs:** §10.4

**Story:** As a user, I want each invoice linked to the card or account transaction that paid for
it.

**Tasks**
- [x] Find candidates for each invoice:
  - transactions dated 0–5 days after it
  - amount within the tolerance (exact for the same currency, FX tolerance otherwise)
- [x] Score: amount closeness, date gap, merchant similarity (aliases), card last 4 printed on the
  invoice.
- [x] ≥ 0.9 and unique → auto-link. 0.6–0.9 → suggestion. Below → nothing.
- [x] `payment_links` table, with row-level security.
- [x] Payment proofs (S-18.2) also link to their transactions.
- [x] Runs when either side arrives.

**Acceptance criteria:** on the demo month, ≥ 90% of card-paid invoices link automatically with no
wrong links. The report lists any misses.

**Automated tests:** scoring cases; uniqueness rule; runs whichever side arrives first.

### S-28.2 Split payments and manual linking
**Depends on:** S-28.1 · **Size:** M · **Refs:** §10.4

**Story:** As a user, I want odd cases handled: one charge for several invoices, or one invoice paid
several ways.

**Tasks**
- [x] Links carry `allocated_amount`, so many-to-many links work. Allocations must add up to the
  transaction and to the invoice totals.
- [x] On the invoice detail and on the transaction detail:
  - suggestions with Accept / Reject
  - "Link manually" search
  - Unlink

**Acceptance criteria:** one AED 450 charge covering two Amazon invoices (300 + 150) links to
both, with the right allocations.

### S-28.3 "Paid with" and the missing-invoice nudge
**Depends on:** S-28.2, S-20.2 · **Size:** S · **Refs:** §10.4

**Story:** As a user, I want to see what paid for each product, and be told when a big purchase has
no invoice.

**Tasks**
- [x] Invoice, line items and Assets show "Paid with <nickname> ••last4 on <date>". The admin view
  shows only the payment type.
- [x] Nudge: an electronics or appliance transaction ≥ AED 500 (setting) with no invoice after 7
  days sends a notification: "AED 3,499 at Sharaf DG has no invoice. Upload it so the warranty is
  tracked?"

**Acceptance criteria:** a linked laptop shows its card in Assets, and an unlinked large
electronics charge produces one nudge.

---

## E29 — Spend ledger and statement dashboards

### S-29.1 Spend ledger
**Depends on:** S-27.4, S-28.1, S-25.6 · **Size:** L · **Refs:** §10.1

**Story:** As a user, I want every total in the app to count each dirham exactly once.

**Tasks**
- [x] `spend_ledger` view that puts every rule in §10.1 into effect:
  - linked invoice + transaction → one line at the AED actually charged, with items from the
    invoice, plus an "FX and bank fees" line for the difference
  - invoice-only lines
  - statement-only spend lines
  - cash and cash receipts
  - refunds as negatives
  - exclusions as in §10.1
  - the cost of each cross-currency transfer (`transfer_pairs.cost_aed`, S-27.2) as spend under
    "Bank and transfer fees", dated on the debit
- [x] Every dashboard aggregation (Overview, Recurring, Insights, Trips, admin views) switches to
  reading the ledger. (An admin's "view as" reads invoice lines only, from
  `admin_spending_invoices`, until S-29.4.)
- [x] Recurring and subscription detection (S-19.2, S-21.3) also runs on statement-only spend, e.g.
  rent, school fees, gym, a Netflix charge with no invoice. (Subscriptions, S-21.3; recurring
  products, S-19.2, need product lines, which a statement row doesn't have.)
- [x] Trip grouping (S-22.3) also picks up statement-only spend inside a trip's date window.
- [x] A scenario test suite covers every row of the §10.1 table.

**Acceptance criteria:** the scenario tests pass, and the demo month's total equals a hand-worked
figure (included in the report).

**Automated tests:** the scenario suite.

### S-29.2 Accounts and statements tab
**Depends on:** S-29.1, S-25.5 · **Size:** L · **Refs:** §12

**Story:** As a user, I want a page for my accounts and cards: spend, balances, income, due dates
and fees.

**Tasks**
- [x] For each account or card:
  - spend
  - balance trend (bank accounts)
  - income vs spend
  - card due date and minimum payment, with a reminder 3 days before
  - fees, interest and FX fees paid
  - statement coverage and gaps
  - money moved between own accounts
- [x] Overview gets "Paid from": a breakdown by account or card (user only).

**Acceptance criteria:** demo statements give correct per-account figures, and a due-date reminder
fires.

### S-29.3 Transactions list
**Depends on:** S-29.1 · **Size:** M · **Refs:** §12

**Story:** As a user, I want to browse and fix how transactions were understood.

**Tasks**
- [x] List filters: account, date, category, spend status, match status (linked / suggested /
  statement-only / excluded). Search.
- [x] Detail page: raw and cleaned description, links, pair (if a transfer), and a reclassify
  action (spend status, category).
- [x] "Always treat this payee/merchant as…" creates or updates a payee or alias rule.

**Acceptance criteria:** reclassifying a transfer as "sent to others" updates the ledger and
dashboards straight away.

### S-29.4 Admin spending view: statement spend included, everything else blocked
**Depends on:** S-29.1, S-15.2 · **Size:** M · **Refs:** §13

**Story:** As a user, I want the admin to see my spending only, including statement spend, and
never my balances, income or accounts.

**Tasks**
- [x] Extend the `admin_spending_*` views with ledger spend lines (including statement-only spend
  and cash), showing the payment *type* only (card / bank / cash).
- [x] Hidden from them: balances, income, transfers, savings, sent-to-others, account or card
  details, statements.
- [x] Tests:
  - `app_admin` can't read `accounts`, `statements`, `transactions`, `transfer_pairs`,
    `document_passwords` or `payees`
  - view-as hides the Accounts tab and income widgets

**Acceptance criteria:** in view-as, the admin sees the user's statement-only spend, but any
request for balances or statements returns 403. The database tests prove it.
