# M5 — Analysis: products, warranties, recurring spend, travel and insights

**Goal:** the dashboard separates one-time and recurring purchases, tracks warranties, groups trips
and shows tax paid.

**Demo at the end:**
- The Assets tab lists your TV and laptop with warranty expiry dates.
- Recurring spend shows how the price of milk has moved.
- A Mumbai trip groups its flight, hotel and taxis.

---

## E19 — Products and recurring purchases

### S-19.1 Product names
**Depends on:** S-13.2 · **Size:** M · **Refs:** §11

**Story:** As a user, I want the same product recognised under different names, so trends and
counts are right.

**Tasks**
- [x] Global `products` and `product_aliases` tables, and `line_items.product_id`.
- [x] Matching order: exact alias → rapidfuzz on the normalised name (strip sizes and pack words,
  keep brand + variant) → a batched AI call for unclear cases.
- [x] Store the unit (L, kg, pcs) and the pack size, so unit prices can be calculated.

**Acceptance criteria:** "Amul Taaza 1L", "AMUL TONED MILK 1 LTR" and "Amul Taaza Toned Milk 1 L"
map to one product with unit L and size 1.

**Automated tests:** normalisation cases; alias reuse.

### S-19.2 Recurring purchase detection
**Depends on:** S-19.1 · **Size:** M · **Refs:** §11

**Story:** As a user, I want the app to learn what I buy regularly.

**Tasks**
- [ ] A nightly job, per user and product: if bought ≥ 3 times with fairly regular gaps
  (coefficient of variation below a setting), mark it recurring and store the average gap in days.
- [ ] Update `purchase_nature = consumable` for those items.

**Acceptance criteria:** with demo data, milk is detected as recurring every ~3 days, and a laptop
isn't.

**Automated tests:** detection on crafted histories.

---

## E20 — Assets and warranties

### S-20.1 Warranty data
**Depends on:** S-13.3, S-10.2 · **Size:** M · **Refs:** §11

**Story:** As a user, I want warranties captured from my invoices, or filled in sensibly when they
aren't printed.

**Tasks**
- [ ] `warranties` table, with row-level security.
- [ ] Add warranty fields to the e-commerce/electronics category schema: period, provider, serial
  or IMEI, return window.
- [ ] Extended-warranty lines link to their parent item (`parent_line`).
- [ ] Category defaults in settings, e.g. electronics 12 months.
- [ ] Every warranty records its source: invoice / default / user.
- [ ] Start date = delivery date if printed, otherwise the invoice date.

**Acceptance criteria:** an invoice saying "1 Year Manufacturer Warranty" stores 12 months with
source *invoice*, and an unstated laptop warranty uses the default with source *default*.

**Automated tests:** extraction mapping; defaults; extended-warranty linking.

### S-20.2 Assets and warranties tab
**Depends on:** S-20.1 · **Size:** M · **Refs:** §12

**Story:** As a user, I want a list of everything durable I own, with warranty status and the
invoice one tap away.

**Tasks**
- [ ] List: item, brand/model, merchant, date, price in AED, warranty status chip (active /
  expiring within 60 days / expired), expiry date, warranty source.
- [ ] Detail page:
  - download the invoice
  - attach photos of warranty cards or serial labels
  - edit warranty fields (source becomes *user*)
  - mark as sold or disposed
- [ ] The "Paid with" field stays empty until M6 fills it.

**Acceptance criteria:** demo durables appear with correct status chips, and the invoice downloads.

### S-20.3 Warranty and return reminders
**Depends on:** S-20.2, S-2.4 · **Size:** S · **Refs:** §11

**Story:** As a user, I want to be reminded before a warranty ends or a return window closes.

**Tasks**
- [ ] A daily job sends a notification 30 days before warranty expiry and 2 days before a return
  window closes.
- [ ] Notification preferences in Settings.

**Acceptance criteria:** a warranty ending in 30 days triggers exactly one notification.

---

## E21 — Recurring spend and subscriptions

### S-21.1 Recurring spend tab
**Depends on:** S-19.2 · **Size:** M · **Refs:** §12

**Story:** As a user, I want to see what my everyday purchases cost me each month.

**Tasks**
- [ ] Monthly consumables spend (bar chart).
- [ ] Top recurring products, with how often each is bought and monthly cost.
- [ ] Next month's estimate (average of the last 3 months).

**Acceptance criteria:** demo data shows a stable monthly grocery figure and a sensible estimate.

### S-21.2 Price trends and store comparison
**Depends on:** S-21.1 · **Size:** M · **Refs:** §11

**Story:** As a user, I want to see how a product's price has changed and which store is cheaper.

**Tasks**
- [ ] Unit price over time per product (per L, kg or piece), in AED.
- [ ] Same product: average unit price per store over the last 90 days.

**Acceptance criteria:** milk shows a price line and a store ranking.

### S-21.3 Subscriptions
**Depends on:** S-21.1, S-13.1 · **Size:** M · **Refs:** §11

**Story:** As a user, I want all my subscriptions in one list with their renewal dates.

**Tasks**
- [ ] Add the `subscription` document kind and category schema (service, plan, period, renewal
  date).
- [ ] Detection: subscription category, or a merchant with a monthly or yearly pattern.
- [ ] List: service, amount in AED, period, next renewal, monthly-equivalent total.
- [ ] Statement-only subscriptions are added in M6.

**Acceptance criteria:** demo Netflix and iCloud invoices appear with their next renewal dates.

---

## E22 — Travel and trips

### S-22.1 Travel category schema
**Depends on:** S-10.2 · **Size:** M · **Refs:** §5.1, §11

**Story:** As a user, I want airline tickets and hotel bookings read with their travel details.

**Tasks**
- [ ] `schemas/categories/travel.v1.json`:
  - booking reference / PNR, ticket numbers, passengers
  - segments (from, to, date, flight number), base fare, taxes and fees, add-ons (bags, seats,
    meals)
  - hotel check-in, check-out and nights; booking channel
- [ ] Document kinds `flight_ticket` and `hotel_booking`; purchase type `travel`.
- [ ] Boarding passes and check-in reminders are classified `not_a_bill`.
- [ ] Airline and booking-site types are generated automatically (M2).

**Acceptance criteria:** an Emirates e-ticket receipt extracts its route, date, passengers and fare
breakdown.

### S-22.2 One booking, several documents, and refunds
**Depends on:** S-22.1 · **Size:** M · **Refs:** §11, §10.1

**Story:** As a user, I want one booking counted once, and refunds to reduce what I spent.

**Tasks**
- [ ] Documents sharing a PNR or booking reference are linked. The one with the fuller breakdown
  counts; the rest are excluded.
- [ ] `refund` document kind (travel and shopping credit notes): a negative amount linked to the
  original invoice when found.

**Acceptance criteria:** a MakeMyTrip invoice plus an IndiGo e-ticket with the same PNR count once,
and a cancellation refund reduces trip spend.

**Automated tests:** linking and refund scenarios.

### S-22.3 Trips
**Depends on:** S-22.2 · **Size:** L · **Refs:** §11

**Story:** As a user, I want each trip's total cost in one place.

**Tasks**
- [ ] `trips` and `trip_items` tables.
- [ ] Grouping job: flights and hotels define the dates and destination. Rides, dining and
  foreign-currency spend inside that window join the trip. Bank transactions join from M6.
- [ ] Trips view in Insights: name, dates, total in AED, split by flights / hotel / local.
- [ ] Rename, merge, split, and add or remove items.

**Acceptance criteria:** demo data gives "Mumbai, 14–17 Jan" with the flight, hotel and local
spend.

---

## E23 — Insights

### S-23.1 Dining and merchants
**Depends on:** S-14.2 · **Size:** M · **Refs:** §12

**Story:** As a user, I want to understand my eating-out and where I shop most.

**Tasks**
- [ ] Dining: monthly spend, number of visits, average bill, tips and service charges.
- [ ] Merchants and platforms: top merchants, and a platform comparison across countries (e.g.
  Amazon IN vs Amazon AE).

**Acceptance criteria:** the numbers match a SQL check on demo data.

### S-23.2 Tax paid
**Depends on:** S-14.2 · **Size:** S · **Refs:** §11

**Story:** As a user, I want to know how much GST and VAT I've paid.

**Tasks**
- [ ] Tax totals by month and country: CGST, SGST, IGST and VAT, in the original currency and in
  AED.
- [ ] CSV export of this view.

**Acceptance criteria:** totals equal the sum of the invoices' tax fields.
