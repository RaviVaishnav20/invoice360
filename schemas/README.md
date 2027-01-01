# schemas

Versioned prompts and JSON schemas (`base/`, `categories/`, `regions/`, `types/`, `triage/`,
`generator/`, `statements/`, `email/`, `smoke/`). Later stories add them; see
`docs/architecture.md`.

docker compose mounts this folder read-only in the api container at `SCHEMAS_PATH` (`/schemas`).
Never change a version that has been used. Add a new version instead. There are two layouts:

- **Prompt sets** sit in a version folder (`<name>/v<n>/`). The prompt version is `<name>/v<n>`,
  and it is logged with every AI call.
- **Schema layers** are single files with the version in the name (`base/invoice.v<n>.json`,
  `categories/<category>.v<n>.json`). Type extensions from M2 use folders
  (`types/<key>/v<n>/`), because a type also has a prompt and hints.

## Contents

- `triage/v1/`: the triage stage (S-6.2): `prompt.md` (system), `user.md` and `document_text.md`
  (the user message; code fills in `{page_count}` and `{pages}`) and `schema.json`.
- `triage/v2/`: S-21.4. Same files as v1; adds the `contract` kind (a signed application form,
  service agreement or plan contract with a minimum term). A terms leaflet on its own stays
  `not_a_bill`.
- `triage/v3/`: S-22.1. Same as v2, and says what a
  `flight_ticket` and a `hotel_booking` are (the fare or price paid); a boarding pass, check-in
  reminder, flight status notice or an itinerary with no price is `not_a_bill`. v1 and v2 stay for
  the evaluation comparison.
- `triage/v6/`: the triage prompt from S-34.20. Same as v5, and adds the
  `travel_record` kind: a boarding pass, flight itinerary, booking confirmation without the fare,
  check-in reminder or flight notice that names a flight. It is not a bill; its flights are read
  for the Travel page. v1 to v5 stay for the evaluation comparison.
- `triage/v7/`: the triage prompt now in use (S-34.21). Same as v6, and the user message may say
  what the person who uploaded the file says it is (`user_kind.md`, filled from
  `user_kinds.json`: invoice, travel or other; a statement or contract skips triage). The model
  follows it unless the pages clearly aren't that. The schema is unchanged. v1 to v6 stay for the
  evaluation comparison.
- `triage/v9/`: the triage prompt now in use (S-34.35). Same schema as v8; the prompt reads a
  train or bus ticket, itinerary or reminder with no fare as a `travel_record`, and says a train or
  bus ticket with its fare and a taxi or ride app receipt are bills whose category is travel (a
  ride app's food order is not). v1 to v8 stay for the evaluation comparison.
- `travel_record/v2/`: the travel record prompt now in use (S-34.35). Same as v1, and it reads
  train and bus legs too: each segment has a `mode` (flight, train, bus), and a train's number goes
  in `flight_number`. v1 stays for the evaluation comparison.
- `travel_record/v1/`: reading the flights of a travel record (S-34.20), instead of an invoice:
  `prompt.md` (system; `{region_rules}` for its dates), `schema.json` (booking reference, other
  references, passengers, and per flight the route, dates, time, airline, flight number, cabin and
  PNR; no amounts), and `user.md`, `document_text.md`, `repair.md`, `no_region.md`,
  `part_label.md` and `page_label.md`, as for contracts.
- `contracts/v1/`: reading a contract's terms (S-21.4), instead of an invoice: `prompt.md` (system;
  `{region_rules}` as for invoices), `schema.json` (provider, service, plan, fee and period, start,
  minimum term, printed end, notice, renewal, early-termination fee, last 4 of the account),
  and `user.md`, `document_text.md`, `repair.md`, `no_region.md`, `part_label.md` and
  `page_label.md` (copies of the generic v4 files).
- `types/generic/v1/`: the first generic extraction prompt (S-7.2), used for every invoice until its
  type has its own: `prompt.md` (system; code fills in `{category}` with the category layer's
  description and `{region_rules}` with `regions/<cc>.md`, or `no_region.md` when no rules apply),
  `user.md` and `document_text.md` (the user message; `{page_count}`, `{pages}`) and `repair.md`
  (the one repair retry; `{errors}` lists failing paths and rule names, never values).
- `types/generic/v2/`: the generic extraction prompt of S-7.5. Same files as v1, plus
  `part_label.md` and `page_label.md` (`{number}`, `{count}`): each image is sent after its label,
  "Part i of n; parts may overlap" for photos combined into one document or tiles of a tall image,
  "Page i of n" otherwise. The system prompt adds the rule to copy overlapping lines once.
- `types/generic/v3/`: the generic extraction prompt of S-18.1. Same files as v2; the system
  prompt adds the rule to ignore a screenshot's status bar, app chrome and adverts.
- `types/generic/v4/`: the generic extraction prompt now in use (S-18.2). Same files as v3; the
  system prompt adds how to read a payment confirmation (the payee is the merchant; amount, date
  and method; a transaction reference is never an invoice number).
- `types/<key>/v<n>/`: invoice types with their own extractor (S-10.1), loaded into the registry by
  `make seed-types`. The folder name is the type key, `{merchant}.{country}.{doc_kind}`. Each
  version folder has:
  - `prompt.md`: the whole system prompt, with `{category}` and `{region_rules}` filled in as for
    the generic prompt. The user message, repair and label files are the generic ones.
  - `hints.json`: `display_name`, `category` (a category layer or `general`), `aliases` (other
    names of the merchant, used by resolution in S-10.2), and detection `keywords` and `tax_ids`.
    `family` is `invoice` unless it says `statement`.
  - `schema.ext.json` (optional): the type extension layer, with fields under `extras` and line
    `extras`.
  Seeded: `amazon.in.tax_invoice`, `amazon.ae.tax_invoice`, `flipkart.in.tax_invoice`,
  `myntra.in.tax_invoice` (first drafts; S-10.4 tunes them with `make eval`).
- **Which type reads an invoice** (S-10.2, `app.registry.resolve`): from triage's merchant,
  platform, country and doc kind, in order: the exact key (`amazon.ae.tax_invoice` from platform
  "Amazon"), an alias, a fuzzy merchant match (rapidfuzz `token_sort_ratio` ≥ 90), then
  `generic.{country}.{category}`. The first three need the same country and doc kind. The active
  version's `prompt.md` and `schema.ext.json` are used; the logged prompt version is the version
  folder (`types/<key>/v<n>`). Invoices read with a fallback are `provisional`. With no fallback
  (another country, or `make seed-types` not run), the generic prompt file is used and no version
  is recorded.
- **Generic fallbacks:** `make seed-types` also creates `generic.{ae,in}.{category}` for each
  category layer plus `general` (22 types). They share `types/generic/v<n>/`: version n of each is
  that folder, and the newest is active.
- **Changing a seeded type:** copy the newest version folder to `v<n+1>` and edit the copy. A
  change to a folder that was already seeded is ignored with a warning.
- **Versions made by the admin** (Invoice types tab, S-10.3) live only in the database and take
  the type's next number. A version folder added later must use a number above every saved
  version, or `make seed-types` skips it with a warning. Seeding never switches on a file version
  over one the admin activated, nor a version that was rolled back.
- `item_category/v1/`: line-item categorisation (S-13.2, `app.categorise`): `prompt.md` (system;
  code fills in `{categories}`, the tree as numbered "Parent > Child" paths), `user.md` (`{count}`)
  and `items.md` (`{items}`, numbered descriptions wrapped as data), `schema.json` (code fills the
  `category` enum with the category numbers) and `rules.json`, the keyword rules tried before the
  cache and the AI call. A rule names its category by path; one whose category is gone is skipped.
- `product_match/v1/`: product names (S-19.1, `app.products`), asked only for names that look like
  a known product without being near-identical: `prompt.md` (system), `user.md` (`{count}`),
  `items.md` (`{items}`: each numbered name with its pack size and its numbered known products,
  wrapped as data) and `schema.json` (per name, a known product's number or 0 for a new product).
- `email/search/v1/presets.json`: the Gmail search presets of the review screen (S-31.1,
  `app.google.search`): per preset its label, Gmail search terms, known sender domains (their
  promotions left out), the presets it includes and, optionally, a fixed start date (`after`,
  S-34.20: "Airline emails since 2017"); and the date ranges (12 months, 3 years, all). Data, not
  a prompt: no AI call uses it.
- `email/label/v1/`: the Gmail quick read (S-31.2, `app.google.label`), one `email_label` call per
  review page: `prompt.md` (system), `user.md` (code fills in `{count}` and `{emails}`),
  `email.md` (one email's record: sender, subject, date, attachments, preview, the first 1,000
  characters of the body) and `schema.json` (per email: kind, merchant, amount and currency, one
  key detail, bank and last 4 for a statement, a reason and a confidence).
- `email/label/v2/`: the same quick read plus `reference` per email, the order number, booking
  reference or PNR it is about, which groups a page's emails into one row (S-31.3,
  `app.google.grouping`). The live version; v1 is kept unchanged.
- `merchants/v1/`: merchant names from bank descriptions (S-26.1, `app.statements.merchants`):
  `prompt.md` (system), `user.md` (`{count}`), `items.md` (`{items}`: each numbered merchant text,
  with the city, country and channel when known, wrapped as data), `schema.json` (per item a name
  and a location, null when the text names no merchant) and `rules.json`: the brand list, mall and
  area abbreviations, cities and the country codes card networks print, tried before the cache and
  the AI call. A brand's first keyword found as whole words wins, so longer keywords go first.
- `txn_type/v1/`: transaction types and categories (S-26.2, `app.statements.classify`): `prompt.md`
  (system; code fills in `{categories}`, the numbered category tree), `user.md` (`{count}`),
  `items.md` (`{items}`: per numbered transaction its direction, account type, channel, merchant
  and the description's words without numbers, wrapped as data), `schema.json` (per item a type and
  a category number, null for anything but a purchase, refund or wallet top-up; code fills in the
  allowed numbers) and `rules.json`: type rules (direction, account type, channel, a known or
  brand-list merchant and keywords; the first match wins) and merchant category rules (merchant
  names, then keywords in the name), tried before the cache and the AI call.
- `txn_type/v2/` (live, S-34.19): v1 plus the `loan_disbursal` and `loan_payment` types, in the
  prompt, the schema and two bank-account rules placed after the fee rules (so a loan processing
  fee stays a fee) and before interest.
- `transfers/v1/remittance.json`: signals for transfers across currencies (S-27.2,
  `app.statements.transfers`): inward-remittance wording, exchange houses and remittance apps,
  matched as whole words of the description like the txn_type keywords. No AI call reads it.
- `generator/v1/`: the type generator (S-11.2, `app.registry.generator`), run when a type proposal
  reaches `TYPE_MIN_SAMPLES` samples:
  - `prompt.md` (system): code fills in `{merchant}`, `{country}`, `{doc_kind}`, `{category}`,
    `{shared_schema}` (the base + category layers), `{region_rules}` and `{style_guide}`
    (`style.md`).
  - `user.md`, `sample.md` and `image_label.md`: the user message, with each sample's redacted
    generic extraction and the labels of its first 2 page images (up to 5 samples).
  - `schema.json`: the draft the model returns: merchant rules, extra fields as specs (name,
    level, kind, pattern, enum values), detection hints and field-mapping notes. Code builds the
    extension schema from the field specs, only under `extras` and `line_items[].extras`.
  - `type_prompt.md`: the generated version's system prompt: the generic rules with
    `{display_name}` and `{merchant_rules}` filled in, keeping `{category}` and `{region_rules}`
    for the extract stage.
  Drafts are saved as an `origin = generated` type's next version, switched off. The generator
  sees the samples as redacted extracted JSON (customer names, addresses, phones, emails, Emirates
  IDs, PANs and card or account numbers removed), never images; no example is stored (S-36.7).
- `generator/improve/v1/improve.md`: added to the generator's user message when a generated type
  is improved from user corrections (S-11.5, `app.registry.improve`). Code fills in `{version}`,
  `{current_rules}` (the current version's merchant rules) and `{corrected_fields}` (field names
  with how many documents each was corrected on; no values). The samples are then the corrected
  documents, with their corrected values. Logged as prompt version `generator/improve/v1`.
- `base/invoice.v1.json`: the invoice base layer (S-7.1).
- `categories/*.v<n>.json`: category layers (S-7.1): `ecommerce`, `grocery`, `restaurant`,
  `retail`, `fuel`, `pharmacy`, `utility`, `services`, `subscription` (S-21.3: service, plan,
  period, period dates and the printed renewal date), `travel` (S-22.1: booking type, booking
  reference or PNR, booking channel, passengers with ticket numbers, segments with route, dates
  and flight number, base fare, taxes and fees with their breakdown, add-ons, and the hotel,
  check-in, check-out, nights and rooms). The
  version in use of each is `CATEGORY_VERSIONS` in `api/app/extraction/schema.py`, recorded in
  each extraction as `schema.category_version`. `ecommerce.v2` and `retail.v2` (S-20.1) read
  warranties, serial numbers and IMEIs per line, and which item an extended warranty line covers;
  `app.warranties` turns them into `warranties` rows. `travel.v2` (S-22.2) adds
  `supplier_references` (the airline PNR or hotel confirmation number a booking site prints next
  to its own booking ID, or the original booking's reference on a refund) and a `pnr` per segment,
  so documents of one booking can be matched (`app.documents.bookings`). `travel.v3` (S-34.20)
  adds each segment's `airline`, for the Travel page. `travel.v4` (S-34.35) adds cab rides
  (`booking_type` `cab`, each ride as a segment from pickup to drop-off, and `city`), and reads a
  train's number and a train's or bus's operator on its segment.
- `regions/ae.md`, `regions/in.md`: region rules (S-7.1), added as text to every extraction
  prompt for a document from that country.
- **Statements** (S-25.1, `app.extraction.statement_schema`):
  - `base/statement.v1.json`: the statement base layer: bank, account last 4, account type,
    period, currency, opening and closing balance, and `transactions[]` (date, posting date,
    description, debit, credit, running balance, reference).
  - `statements/bank_account.v1.json`, `statements/credit_card.v1.json`: account-type layers,
    fields under `account_fields` (a card's due date, minimum and total due, limit, card member,
    instalment plans; an account's holder and IBAN last 4). Every kind of account is read as one
    of the two: a credit card with its own layer, any other with `bank_account`.
  - `regions/statements/ae.md`, `regions/statements/in.md`: statement rules (Dr/Cr markers,
    UPI/NEFT/IMPS references, lakh grouping, FX columns, Arabic descriptions).
  - `statements/identify/v1/`: the small call that says which account a statement is for (bank,
    kind of account, last 4 digits, currency, card member) from its first 2 pages: `prompt.md`,
    `user.md` (`{page_count}`), `document_text.md` (`{pages}`) and `schema.json`.
  - `types/generic_statement/v1/prompt.md`: one prompt shared by the generic statement types
    `generic.{ae,in}.{bank_account,credit_card}` (`family = statement`; code fills in
    `{account_type}` and `{region_rules}`). A bank's own statement type is a
    `types/<bank>.<cc>.<bank_account|credit_card>/v<n>/` folder whose `hints.json` says
    `"family": "statement"` and its `account_type`.
  - `statements/page.v1.json` (S-25.2): the page layer, added when a statement is read one page at
    a time: `page_totals` (brought and carried forward, the page's debit and credit totals, as
    printed on that page).
  - `statements/extract/v1/` (S-25.2, `app.statements.extract`): the per-page call's `user.md`
    (`{number}`, `{count}`), `page_label.md`, `document_text.md` (`{pages}`), `repair.md`
    (`{errors}`) and `no_region.md`. The system prompt is the statement type's own.
  - `statements/columns/v1/` (S-25.4, `app.statements.columns`): the one call that maps a new CSV
    or Excel layout: `prompt.md`, `user.md` (`{row_count}`, `{total_rows}`), `document_table.md`
    (`{rows}`: the first rows, each cell numbered), `repair.md` (`{problem}`: a row and a field,
    never a value) and `schema.json`.
- `smoke/v1/`: the `make smoke-llm` check.

## Extraction schema layers (architecture §5.1)

`app.extraction.schema.compose_schema(base, category, type_ext)` joins the layers it is given
with `allOf`, base first:

| Layer | Adds | File |
|---|---|---|
| Base | the core fields below | `base/invoice.v1.json` |
| Category | fields under `category_fields`, and sometimes extra line-item fields | `categories/<category>.v1.json` |
| Type extension (M2) | merchant- or region-specific fields under `extras` (e.g. `gstin`, `cgst`) and line `extras` (e.g. `hsn_code`) | `types/<key>/v<n>/` |

Rules for every layer:

- **Leave objects open.** Don't set `additionalProperties: false` in a layer: under `allOf`, a
  closed base would reject the fields a category adds. The strict adapter
  (`app.llm.schema_adapter.to_strict`) merges the layers, closes every object and makes optional
  fields nullable for GPT. Claude gets the `allOf` form.
- **Only local `$ref`s** (`#/...`), and no open objects. Strict mode needs every field named, so
  `extras` only appears when a type layer names its fields.
- **Amounts are strings** with two decimals and no separators or symbols (`"1234.50"`). They load
  into `Decimal`, never a float. Refunds and discounts are positive, except a discount printed as
  its own line, which has a negative `line_total`.
- **Dates** are `YYYY-MM-DD`. **Currency** is ISO 4217, as printed; it is never converted.
- Layers sharing a field must agree on its rules; the adapter rejects layers that disagree.

The Pydantic model `app.extraction.models.InvoiceExtraction` reads the base part: amounts
become `Decimal` and dates become `date`. `category_fields` and `extras` stay as dicts.

### Base: `base/invoice.v1.json`

Every field is required. A value that isn't printed is `null`.

| Field | Type | Meaning |
|---|---|---|
| `merchant` | string | The trading name the customer knows (e.g. Carrefour, Amazon.in), not the legal entity unless only that is printed. Null if not shown. |
| `invoice_no` | string | Invoice, bill or receipt number exactly as printed. Null if not shown. |
| `order_no` | string | Order number exactly as printed, when it differs from the invoice number. Null if not shown. |
| `date` | date | The invoice or receipt date (not the delivery or print date) as YYYY-MM-DD. Read printed dates with the region rules. Null if not shown. |
| `currency` | string | ISO 4217 code of the currency printed, e.g. AED, INR. Never converted. Null if it cannot be told. |
| `subtotal` | amount | Total before tax, as printed. Null if not printed; never calculated. |
| `tax_total` | amount | Total tax printed (VAT, or all GST parts added). Null if not printed. |
| `discount` | amount | Total discount printed, as a positive amount. Null if not printed. |
| `shipping` | amount | Delivery or shipping charge printed. Null if not printed. |
| `grand_total` | amount | The amount paid or payable, as printed. Null only if it cannot be read. |
| `payment_method` | one of `card`, `cash`, `upi`, `cod`, `wallet`, `bank_transfer`, `other` | How it was paid, if printed. cod is cash on delivery. Null if not printed. |
| `card_last4` | string | Last 4 digits of the card used, only if printed. Never more than 4 digits. |
| `line_items` | array | One entry per printed line, in printed order. Empty if no lines are shown. |

Line items (`description` is required, and so are the other fields, which can be null):

| Field | Type | Meaning |
|---|---|---|
| `description` | string | The line text as printed, spaces trimmed, spelling kept. |
| `qty` | string | Quantity or weight as printed, e.g. "2" or "0.535". Null if not printed. |
| `unit` | string | Unit of qty when printed, e.g. kg, g, l, pcs. Null for plain counts. |
| `unit_price` | amount | Price of one unit as printed. Null if not printed. |
| `line_total` | amount | Amount for the line as printed. A discount printed as its own line is negative. Null if not printed. |
| `tax_rate` | string | Tax rate in percent, e.g. "5.00" (not 0.05). Null if not printed. |
| `tax_amount` | amount | Tax on the line as printed. Null if not printed. |

### Categories: `categories/<name>.v<n>.json` (the version in use)

Every field is optional and nullable. Fields sit under `category_fields`; line-item fields sit directly on each line.

#### ecommerce (v2)

Category layer: Online shop orders and their tax invoices. Warranties, serial numbers and IMEIs are read per line. (v1 had `warranty`, `serial_no` and `imei` once for the whole invoice.)

| Field | Type | Meaning |
|---|---|---|
| `seller` | string | The seller named on the invoice, when the platform sells for others (e.g. 'Sold by'). Null if not shown. |
| `delivery_date` | date | Delivery or dispatch date as YYYY-MM-DD, if printed. |
| `return_by` | date | Last day to return or exchange as YYYY-MM-DD, if printed. |
| `return_days` | integer | Return or exchange window in days, if printed (e.g. '14 days'). |

Line-item fields:

| Field | Type | Meaning |
|---|---|---|
| `warranty` | string | Warranty for this item as printed, e.g. '1 Year Manufacturer Warranty'. Null if not shown. |
| `warranty_months` | integer | The printed warranty period in months (1 year is 12). Null if no period is printed; never guessed. |
| `warranty_provider` | string | Who gives the warranty, as printed: the brand, the seller or an insurer. Null if not shown. |
| `serial_no` | string | Serial number printed for this item. Null if not shown. |
| `imei` | string | IMEI of a phone on this line, 15 digits, if printed. |
| `extended_warranty_for` | integer | Only when this line is an extended warranty, protection or care plan bought for another item: that item's line number, counting the printed lines from 1. Null otherwise. |

#### fuel

Category layer: Fuel stations.

| Field | Type | Meaning |
|---|---|---|
| `fuel_type` | string | Fuel grade as printed, e.g. Super 98, Special 95, Diesel, Petrol. |
| `volume_litres` | string | Litres of fuel bought, if printed. |
| `price_per_litre` | string | Price per litre as printed. |
| `pump_no` | string | Pump number, if printed. |

#### grocery

Category layer: Supermarket and grocery receipts. Weighed items use the base qty and unit (e.g. qty "0.535", unit kg).

| Field | Type | Meaning |
|---|---|---|
| `items_count` | integer | Number of items printed on the receipt (e.g. 'Items: 12'). Null if not printed. |
| `savings` | amount | Total savings printed (offers, loyalty discounts). Null if not printed. |
| `loyalty_points` | string | Loyalty points earned on this receipt, if printed. |

Line-item fields:

| Field | Type | Meaning |
|---|---|---|
| `weighed` | boolean | True if the line was sold by weight (a kg/g price is printed). Null if it cannot be told. |

#### pharmacy

Category layer: Pharmacies and chemists.

| Field | Type | Meaning |
|---|---|---|
| `prescription` | boolean | True if the receipt says the items were dispensed on a prescription. |
| `insurance_covered` | amount | Amount paid by insurance, if printed. |
| `patient_share` | amount | Amount the patient paid (co-pay), if printed separately from the total. |

Line-item fields:

| Field | Type | Meaning |
|---|---|---|
| `batch_no` | string | Batch or lot number printed on the line. |
| `expiry_date` | date | Expiry date printed on the line as YYYY-MM-DD; use the first of the month when only month and year are printed. |

#### restaurant

Category layer: Restaurants, cafes and food delivery.

| Field | Type | Meaning |
|---|---|---|
| `covers` | integer | Number of guests (covers, pax) if printed. |
| `order_type` | one of `dine_in`, `takeaway`, `delivery` | dine_in, takeaway or delivery, if it can be told. |
| `service_charge` | amount | Service charge printed. Null if none is printed. |
| `municipality_fee` | amount | Municipality or tourism fee printed (common in Dubai). Null if none. |
| `tip` | amount | Tip or gratuity printed. Null if none is printed. |

#### retail (v2)

Category layer: Shops selling goods in person: clothing, electronics, home, books. Warranties, serial numbers and IMEIs are read per line.

| Field | Type | Meaning |
|---|---|---|
| `delivery_date` | date | Delivery or dispatch date as YYYY-MM-DD, if printed. |
| `return_by` | date | Last day to return or exchange as YYYY-MM-DD, if printed. |
| `return_days` | integer | Return or exchange window in days, if printed (e.g. '14 days'). |
| `loyalty_points` | string | Loyalty points earned on this receipt, if printed. |

Line-item fields:

| Field | Type | Meaning |
|---|---|---|
| `sku` | string | Item code, SKU or barcode printed on the line. Null if not shown. |
| `warranty` | string | Warranty for this item as printed, e.g. '1 Year Manufacturer Warranty'. Null if not shown. |
| `warranty_months` | integer | The printed warranty period in months (1 year is 12). Null if no period is printed; never guessed. |
| `warranty_provider` | string | Who gives the warranty, as printed: the brand, the seller or an insurer. Null if not shown. |
| `serial_no` | string | Serial number printed for this item. Null if not shown. |
| `imei` | string | IMEI of a phone on this line, 15 digits, if printed. |
| `extended_warranty_for` | integer | Only when this line is an extended warranty, protection or care plan bought for another item: that item's line number, counting the printed lines from 1. Null otherwise. |

#### services

Category layer: Personal and home services: salons, laundry, repairs, cleaning, clinics without medicine sales.

| Field | Type | Meaning |
|---|---|---|
| `service_type` | string | What the service was, in a few words, e.g. haircut, laundry, AC repair. |
| `service_date` | date | Date the service was done as YYYY-MM-DD, if different from the invoice date. |
| `labour_charge` | amount | Labour or service charge, if printed separately. |
| `parts_charge` | amount | Parts or materials charge, if printed separately. |

#### utility

Category layer: Electricity, water, gas, district cooling, internet and phone bills.

| Field | Type | Meaning |
|---|---|---|
| `service` | one of `electricity`, `water`, `gas`, `district_cooling`, `internet`, `mobile`, `landline`, `tv`, `other` | The main service billed. |
| `account_last4` | string | Last 4 characters of the customer or account number. Never more than 4. |
| `period_start` | date | First day of the billing period as YYYY-MM-DD. |
| `period_end` | date | Last day of the billing period as YYYY-MM-DD. |
| `due_date` | date | Payment due date as YYYY-MM-DD. |
| `consumption` | string | Amount used in the period, e.g. kWh or cubic metres, if printed. |
| `consumption_unit` | string | Unit of consumption as printed, e.g. kWh, m3, IG, GB. |
