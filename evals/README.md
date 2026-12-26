# evals

Real documents with hand-checked answers, used to measure triage and extraction from the start.
Collect and label samples with this guide, then measure them with `make eval` (see
[Running evaluations](#running-evaluations)).
See architecture §17 for the metrics.

## Privacy first

- Real samples live **only** in `evals/private/`. It is git-ignored and must never be committed,
  zipped into an issue, or pasted in full into a chat or prompt.
- Reports in `evals/reports/` hold **scores only**, never values from documents. Their `*.json`
  files are git-ignored too.
- In `expected.json`, write card and account numbers as the **last 4 digits only**. Never write
  passwords, OTPs or full account, card or IBAN numbers.
- Password-protected statements: store the file as received. Don't write the password anywhere
  in `evals/`.
- Check the folder is ignored before adding files:

  ```sh
  git check-ignore -v evals/private/x   # must print the .gitignore rule
  ```

## Folder layout

```
evals/
  README.md                 this guide (committed)
  templates/                blank expected.json files (committed, no personal data)
  private/                  real samples (git-ignored)
    <set>/
      <sample>/
        <original file>     exactly as received: PDF, JPG, HEIC, PNG, CSV, XLSX…
        expected.json       hand-checked answer
  reports/                  scores from make eval: <timestamp>.md (+ .json, git-ignored)
```

- **One document per sample folder.** A multi-page document (several photos of one receipt, or a
  PDF) is one sample. Name extra photos `page-1.jpg`, `page-2.jpg`… and set `sample.pages`.
- **Set names** (lower-case, underscores): `amazon_in`, `amazon_ae`, `flipkart`, `myntra`,
  `uae_supermarket`, `in_grocery`, `restaurants`, `non_bills`, later `statements_<bank>`.
- **`negatives`**: photos the quality checks should reject as unclear (blurry, dark, glare, tiny).
  No `expected.json` needed. `make tune-quality` grades these against the good samples (those with
  `expected_status` `processed` or `needs_review`) to help set the `QUALITY_*` thresholds.
- **Sample names:** `<yyyy-mm>-<nn>`, e.g. `2025-11-03`. Don't put merchants' order numbers or
  people's names in folder or file names.

## Templates

Copy the matching template into the sample folder as `expected.json`, then fill it in.

| Template | Use for |
|---|---|
| `templates/invoice.expected.json` | Tax invoices and order invoices (Amazon, Flipkart, Myntra…) |
| `templates/receipt.expected.json` | Till receipts: supermarkets, groceries, restaurants |
| `templates/not_a_bill.expected.json` | Selfies, menus, chat screenshots, unreadable photos |
| `templates/statement.expected.json` | Bank and card statements (for M6; collect later) |

```sh
mkdir -p evals/private/amazon_in/2025-11-01
cp evals/templates/invoice.expected.json evals/private/amazon_in/2025-11-01/expected.json
```

### Sections

- **`sample`**: housekeeping (set, file name, page count, who labelled it and when, notes). Not
  scored.
- **`expected_status`**: the document status the pipeline should end on: `processed`,
  `needs_review`, `not_a_bill` or `unclear_image` (§4.2).
- **`triage`**: what the triage step should say (§4.1 step 4).
  - `doc_kind`: one of `tax_invoice, receipt, order_confirmation, order_screenshot,
    payment_proof, flight_ticket, hotel_booking, refund, subscription, bank_statement,
    card_statement, not_a_bill`.
  - `country`: `AE` or `IN` (ISO 3166 alpha-2). `currency`: ISO 4217, e.g. `AED`, `INR`.
  - `category`: `ecommerce, grocery, restaurant, fuel, pharmacy, utility, travel, subscription`.
  - `source_kind`: `pdf`, `photo`, `screenshot`, `email`.
  - Non-bills only: `reason` is one of `selfie, menu, chat_screenshot, blurry, dark, cut_off,
    other`.
- **`extraction`**: the base fields (§5.1) as printed on the document.
  - `category_fields`: category-layer fields (restaurant `covers`, `service_charge`, `tip`;
    e-commerce `seller`, `warranty`, `serial_no`; grocery weights…). Leave out keys that don't
    apply.
  - `extras`: merchant- or region-specific fields, e.g. `gstin`, `cgst`, `sgst`, `igst`, `trn`.
    On a line item, `extras` holds e.g. `hsn_code`.
  - Statements: `account_fields` holds card fields (`due_date`, `minimum_due`, `total_due`,
    `credit_limit`…).

## Labelling rules

1. **Copy what is printed.** Label what the document shows, not what you know. If a value isn't
   visible, it's `null`; never guess or calculate it. (A missing subtotal stays `null` even if
   you could add it up.)
2. **Dates** as ISO `YYYY-MM-DD`. Read printed dates day first for AE and IN (`03/04/2025` is
   3 April). Use the invoice or receipt date, not the delivery or print date.
3. **Amounts** as strings with two decimals and no separators or symbols: `"1234.50"`, not
   `1234.5`, `"1,234.50"` or `"₹1,234.50"`. Indian lakh grouping `1,00,000.00` → `"100000.00"`.
   Strings keep amounts exact (they load into `Decimal`, never floats).
4. **Signs:** amounts are positive. `discount` is the positive amount taken off. Refunds are
   labelled with `doc_kind: refund` and positive amounts.
5. **Currency** is the one printed on the document. Never convert to AED.
6. **Quantities and rates** as strings too: `qty: "2"`, `qty: "0.535"` with `unit: "kg"`,
   `tax_rate: "5.00"` (a percent, not `0.05`).
7. **Line items** in the printed order, one per printed line. Keep the description as printed
   (trim spaces, keep spelling). A discount printed as its own line stays a line item with a
   negative `line_total`, and is also counted in `discount` only if the document shows a discount
   total.
8. **Tax:** `tax_total` is the total tax printed. For India, the split goes in `extras`
   (`cgst`, `sgst`, `igst`) and each line's rate in `tax_rate`.
9. **Payment:** `payment_method` is one of `card, cash, upi, cod, wallet, bank_transfer, other`,
   or `null` if not printed. `card_last4` only if printed.
10. **Merchant** is the trading name as the customer knows it (`Amazon.in`, `Carrefour`), not the
    legal entity, unless only the legal name is printed.
11. **Several receipts in one photo:** label `triage.receipt_count`, and label the extraction for
    the largest receipt. Note it in `sample.notes`.
    **Several invoices on separate pages** (a PDF or scan the app splits, S-34.11): also label
    `triage.bill_pages`, the parts it should be cut into as `[first, last]` page ranges, e.g.
    `[[1, 1], [2, 2], [3, 3], [4, 4]]` for four one-page invoices, and `expected_status: "split"`.
    Label the extraction for the first invoice. Leave `bill_pages` out for a single invoice.
12. **Unsure?** Write why in `sample.notes` and label your best reading. Fix it later rather than
    leave the sample out.

### How fields are scored (§17)

| Fields | Match |
|---|---|
| `invoice_no`, `order_no`, `card_last4`, tax IDs, dates, `currency`, `doc_kind` | exact |
| Amounts (`subtotal`, `tax_total`, `discount`, `shipping`, `grand_total`, line amounts) | within ±0.01 |
| `merchant`, line `description` | fuzzy |
| Line items as a set | F1 |
| Non-bills | `not_a_bill` precision and recall |

A field you set to `null` is scored too: the model must also return `null` there.

### Example (synthetic)

```json
{
  "sample": { "set": "uae_supermarket", "file": "receipt.jpg", "pages": 1,
              "labelled_by": "me", "labelled_on": "2026-12-17", "notes": null },
  "expected_status": "processed",
  "triage": { "is_bill": true, "doc_kind": "receipt", "merchant": "Example Mart",
              "platform": null, "country": "AE", "currency": "AED", "language": "en",
              "category": "grocery", "receipt_count": 1, "source_kind": "photo" },
  "extraction": {
    "merchant": "Example Mart", "invoice_no": "1042", "order_no": null,
    "date": "2025-04-03", "currency": "AED",
    "subtotal": "20.00", "tax_total": "1.00", "discount": null, "shipping": null,
    "grand_total": "21.00", "payment_method": "card", "card_last4": "4321",
    "line_items": [
      { "description": "BANANA", "qty": "1.250", "unit": "kg", "unit_price": "8.00",
        "line_total": "10.00", "tax_rate": "5.00", "tax_amount": "0.50", "extras": {} },
      { "description": "MILK 1L", "qty": "2", "unit": null, "unit_price": "5.00",
        "line_total": "10.00", "tax_rate": "5.00", "tax_amount": "0.50", "extras": {} }
    ],
    "category_fields": {},
    "extras": { "trn": "100000000000003" }
  }
}
```

## Running evaluations

Both commands make **real AI calls** (they cost money) and run in a temporary database
(`invoice360_eval_<timestamp>`) that is dropped afterwards; the dev database is never touched.

```sh
make eval-draft-labels SET=amazon_in
```

Runs the full pipeline on the set's samples that have **no** `expected.json` and writes
`expected.draft.json` next to each. Open each draft beside its document, correct every value
using the labelling rules above, pick `triage.reason` for non-bills, and rename it to
`expected.json`. A draft never overwrites an `expected.json`; running it again overwrites drafts.

```sh
make eval                                # every set, full pipeline
make eval SET=amazon_in                  # one set
make eval SET=non_bills STAGE=triage     # triage only (cheaper)
make eval SET=amazon_in PROVIDER=gpt     # pin triage and extraction to one provider
```

- `STAGE`: `triage` (stops after triage), `extract` (adds extraction, no validation) or `all`
  (default; adds validation and scores the final status).
- `PROVIDER`: `claude` or `gpt` (`openai` also works). Turns the fallback off so the scores
  belong to that provider. Without it, the configured routing in `.env` is used.
- Only samples with an `expected.json` are scored; the others are counted as skipped.

It prints a table per set and writes `evals/reports/<timestamp>.md` (and `.json` with the same
numbers):

| Column | Meaning |
|---|---|
| Status | final status equals `expected_status` (`STAGE=all` only) |
| Triage | `doc_kind` right |
| NAB P / NAB R | not-a-bill precision and recall |
| Fields | labelled extraction fields right (see "How fields are scored") |
| Lines F1 | line items matched one to one: description fuzzy, line total within ±0.01 |
| Cost/doc, Cost | from the `llm_calls` rows; `unpriced` counts calls whose deployment has no `LLM_PRICES` entry |
| Latency p50 / p90 | seconds spent in AI calls per document |

The report also lists accuracy per field and per triage field, and one row per sample with the
**names** of the fields it got wrong. Reports never contain values from documents, so the `.md`
can be kept in git to compare runs. A sample whose run broke (AI error, refused at upload, same
bytes as another sample) is shown with the error's class name and counts as wrong everywhere.

Statement metrics (transaction recall/precision, balance check) aren't scored yet.

The temporary database is seeded with the invoice types under `schemas/types/` (as
`make seed-types` does), so samples are read with the same type versions as the app.

### One summary of everything

```sh
make eval-all                  # every set, every stage
make eval-all PROVIDER=claude
```

Runs every labelled sample of every set through the full pipeline and writes one report,
`evals/reports/all-<timestamp>.md` (and `.json`):

- **Overall**: fields, line-item F1, doc kind, final status and total cost.
- **By stage**: triage (doc kind, not-a-bill P/R), extract (fields, line-item F1) and validate
  (final status), each with its AI calls, cost per document and latency.
- **By type**: the type version each sample was extracted with (e.g. `amazon.in.tax_invoice v2`),
  with accuracy per field; samples with no invoice are under "(no type)".
- **By set** and **Samples**, as in a `make eval` report, with each sample's type.

The app's own regression gate (Activate on a type's page) doesn't use these samples: it compares
versions on the invoices users reviewed or corrected. See the README.

### Comparing providers

```sh
make eval-compare                        # every set, full pipeline, Claude then GPT
make eval-compare SET=non_bills STAGE=triage
```

Runs the labelled samples twice, once with every AI stage pinned to Claude and once pinned to GPT
(no fallback), so it costs about two `make eval` runs. Each provider runs end to end: its
extraction follows its own triage, as it would if `.env` named it for both stages. It writes
`evals/reports/compare-<timestamp>.md` (and `.json`):

- **Suggested setting**: per stage, a provider, a fallback and why, plus the `.env` lines
  (`LLM_TRIAGE_PROVIDER`, `LLM_TRIAGE_FALLBACK_PROVIDER`, `LLM_EXTRACT_…`).
- **Triage** and **Extract**: one row per provider with the models used, documents that reached
  the stage, the headline accuracy (`doc_kind` for triage, labelled fields for extraction), the
  other scores (triage fields, not-a-bill P/R; line-item F1), and that stage's calls, cost per
  document and latency (p50, p90).
- **Per set**: each provider's headline accuracy per set.

The rule: the provider more accurate by more than 2 points wins. Within 2 points the cheaper one
per document wins, or the faster one if any call is unpriced (add the deployment to
`LLM_PRICES`). With few samples a 2-point gap is one document, so label more before switching.
The suggestion is advice only: nothing changes until you edit `.env` and restart.

### Statements: images against text first

```sh
make eval-statements            # every bank under evals/private/statements/
make eval-statements SET=enbd   # one bank
```

Reads each statement sample twice through the extract stage (S-34.24): once from its page images
(`STATEMENT_TEXT_FIRST=false`), then text first (`true`). Each sample is uploaded as "Bank or card
statement", so triage makes no call. It costs about two readings of every page.

- **Layout:** one PDF per sample folder, `evals/private/statements/<bank>/<yyyy-mm>-<nn>/`, with
  `expected.json` from `templates/statement.expected.json` when labelled. A PDF loose in the bank
  folder isn't a sample.
- **Unlocked copies only:** the eval user has no saved passwords, so a protected PDF stops at
  "Password protected" and is listed under **Locked**. Save an unlocked copy (print to PDF) in
  its place.
- **Digital PDFs:** text first only changes bank-made PDFs, which have a text layer. A scanned
  statement reads the same both ways.

`evals/reports/statements-<timestamp>.md` has a conclusion (is text first at least as accurate on
every sample: as many rows right, no more extra rows, balance checks not worse, same status), a
table per way (pages, rows right, statements passing checks, tokens and USD per page, time), and
one row per sample and way. Rows right needs a label; the other columns don't. Set
`STATEMENT_TEXT_FIRST=true` in `.env` only when the conclusion says so.

## What to collect (user task)

- [ ] 10–20 each: `amazon_in`, `amazon_ae`, `flipkart`, `myntra`
- [ ] 10–20 from one UAE supermarket (`uae_supermarket`)
- [ ] 10–20 Indian grocery bills (`in_grocery`)
- [ ] 2–3 restaurants, 10–20 bills in all (`restaurants`)
- [ ] About 30 non-bills (`non_bills`): selfies, menus, blurry, dark or cut-off photos, chat
      screenshots
- [ ] Later (M6): a few statements per bank and card

Mix the sources: PDFs, phone photos (straight and at an angle), and screenshots. Include a few
hard ones (creased, long, faded thermal paper). Some of each set should be multi-page.
