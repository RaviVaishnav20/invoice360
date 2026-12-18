# M2 — Invoice types: separate prompts and schemas that switch on automatically

**Goal:** known merchants use their own prompt and schema, and new merchants get their own
extractor automatically once it passes background tests.

**Demo at the end:**
- Amazon IN and Amazon AE invoices are routed to their own types.
- Upload two invoices from a new store: the second triggers a generated type that switches on by
  itself.
- The admin gets a notification with Rollback.

---

## E10 — Type registry

### S-10.1 Registry tables and seeding from files
**Depends on:** S-7.4 · **Size:** M · **Refs:** §5.2, §16

**Story:** As the developer, I want types and versions stored in the database and seeded from
versioned files, so prompts are tracked like code.

**Tasks**
- [x] Global tables (only admin and system can write):
  - `invoice_types`, with `family` = invoice | statement
  - `invoice_type_aliases`
  - `invoice_type_versions`
  - `type_proposals`
- [x] `make seed-types` loads `schemas/types/<key>/v<n>/{prompt.md, schema.ext.json,
  hints.json}`. It's idempotent and never changes an existing version.
- [x] Seed files for:
  - `amazon.in.tax_invoice`, `amazon.ae.tax_invoice`, `flipkart.in.tax_invoice`,
    `myntra.in.tax_invoice`, as first drafts written from the samples
  - the generic fallbacks
- [x] `invoices.type_version_id` records which version extracted each invoice.

**Acceptance criteria:** running `make seed-types` twice creates no duplicates, and each seeded type
has an active v1.

**Automated tests:** seeding idempotency; the one-active-version constraint.

### S-10.2 Type resolution
**Depends on:** S-10.1 · **Size:** M · **Refs:** §5.3

**Story:** As a user, I want each invoice read by the extractor made for it.

**Tasks**
- [x] Resolver order: exact key → alias → fuzzy merchant (rapidfuzz ≥ 90, same country and kind) →
  `generic.{country}.{category}`.
- [x] The extract stage uses the resolved active version (prompt + composed schema).
- [x] Fallback documents are marked `provisional = true`.

**Acceptance criteria:** "Amazon.ae" and "AMAZON UAE" both resolve to `amazon.ae.tax_invoice`, and
an unknown store resolves to generic and is marked provisional.

**Automated tests:** a table of resolution cases.

### S-10.3 Invoice types tab (admin)
**Depends on:** S-10.2 · **Size:** L · **Refs:** §12

**Story:** As the admin, I want to see every type, its versions and how well each is doing.

**Tasks**
- [x] List: key, display name, family, origin, status, active version, documents processed,
  needs-review % (last 30 days), last used.
- [x] Detail page:
  - versions with their prompt and schema, and a diff between versions
  - eval scores and background-test results
  - aliases (editable)
- [x] "Test on sample": pick one of your documents, run any version, and see its output next to
  the current output.
- [x] Manual edit saves as a new version, then Activate / Roll back. Every change goes to the
  audit log.

**Acceptance criteria:** the admin can create v2 of a type, test it on a sample, activate it, and
roll back to v1.

**Automated tests:** permissions; activate and rollback keep exactly one active version.

### S-10.4 Tune the seeded types with evaluation
**Depends on:** S-10.2, S-9.1 · **Size:** M · **Refs:** §17

**Story:** As a user, I want the four seeded extractors to be accurate on my real invoices.

**Tasks**
- [ ] Run `make eval` per seeded type, improve the prompts and extension fields, and save each
  improvement as a new version file.
- [ ] Targets: ≥ 95% header-field accuracy, ≥ 90% line-item F1. If a target isn't reachable,
  report why.
- [ ] The extension fields include GSTIN, HSN and CGST/SGST/IGST for India, TRN/VAT for the UAE,
  brand and size for Myntra, and seller details.

**Acceptance criteria:** the eval report shows each seeded type at its target, or a clear reason
why not.

---

## E11 — Types that switch on automatically

### S-11.1 Proposals for unknown types
**Depends on:** S-10.2 · **Size:** S · **Refs:** §5.4

**Story:** As the system, I want to collect samples of unknown merchants, so a dedicated extractor
can be built once there's enough to learn from.

**Tasks**
- [x] When a document resolves to generic: create or update a `type_proposal` for its intended
  key, and add the document to it. Samples are counted across all users.
- [x] Setting: `TYPE_MIN_SAMPLES` (default 2).
- [x] Proposal statuses: collecting → generating → testing → active | failed.

**Acceptance criteria:** two invoices from "Spinneys AE" by two different users make one proposal
with 2 samples.

**Automated tests:** proposal creation and sample counting.

### S-11.2 Type generator
**Depends on:** S-11.1 · **Size:** L · **Refs:** §5.4, §15

**Story:** As the system, I want to draft a prompt and schema for a new merchant from its samples.

**Tasks**
- [x] `schemas/generator/v1/prompt.md`. Inputs: the base + category schemas, region rules, a
  style guide, the sample images, and their generic extractions.
- [x] Output: prompt text, extension schema, detection hints, field mapping notes.
- [x] Structural checks:
  - the JSON Schema is valid
  - no field names collide with the base
  - the base fields aren't changed
- [x] Few-shot examples are stored as **redacted** extracted JSON (customer name, address, phone
  and email removed), never as images.
- [x] Runs when a proposal reaches the threshold, on the `generate_type` stage.

**Acceptance criteria:** a draft version is created with a valid schema and stored examples that
contain no customer personal details.

**Automated tests:** schema checks; the redaction function; generation with a recorded fixture.

### S-11.3 Background test and automatic switch-on
**Depends on:** S-11.2 · **Size:** M · **Refs:** §5.4

**Story:** As a user, I want new merchant extractors to switch on by themselves only when they're
proven on real samples.

**Tasks**
- [x] Run the draft on every proposal sample and store `shadow_results`.
- [x] Gates:
  - all validators pass on every sample
  - base-field agreement with the generic extraction is ≥ generic, or the differences fix
    validator failures
- [x] Pass:
  - activate as v1 (`activation = auto`)
  - re-extract the provisional documents
  - proposal → active
- [x] Fail:
  - increment `attempts`
  - retry when a new sample arrives
  - after 3 failures → proposal failed, notify the admin

**Acceptance criteria:** a good draft switches on and the provisional invoices are re-extracted
with it; a broken draft stays off.

**Automated tests:** gate logic with crafted results.

### S-11.4 Notifications and automatic rollback
**Depends on:** S-11.3, S-2.4 · **Size:** M · **Refs:** §5.4

**Story:** As the admin, I want to hear about every automatic change and have bad versions rolled
back without me.

**Tasks**
- [x] On automatic switch-on, notify the admin: "New invoice type active: Spinneys · UAE (v1)",
  with a Rollback button.
- [x] Hourly watchdog: for each active version with ≥ 10 documents, if more than 20% of the last 20
  are `needs_review` or failed validation, roll back to the previous version (or generic) and
  notify. Thresholds are settings.
- [x] Rollbacks are recorded in the version history and the audit log.

**Decisions (agreed when planning):** the Rollback "button" is the notification's link to the
type page, which has Roll back. The watchdog watches versions switched on automatically
(`activation = auto`) and leaves seeded, admin-activated and rollback versions alone. A version
with nothing earlier rolls back to the generic extractor (also from the admin's Roll back; a
generic type always keeps a version). System audit entries have no actor. Documents already read
with a rolled-back version are not re-read (backlog).

**Acceptance criteria:** simulated failures trigger an automatic rollback and a notification.

**Automated tests:** watchdog with seeded results.

### S-11.5 Improvements from corrections
**Depends on:** S-11.4, S-8.2 · **Size:** M · **Refs:** §5.4

**Story:** As a user, I want my corrections to make the extractor better over time.

**Tasks**
- [x] When a type has ≥ K new corrections (setting, default 5), generate version n+1 with the
  corrected, redacted documents as examples.
- [x] Evaluate it against the current version on that type's corrected documents. Switch it on
  only if it scores better; otherwise keep it as a draft.
- [x] Notify the admin either way.

**Decisions (agreed when planning):** only generated types are improved (seeded types are kept by
hand, generic fallbacks never). K counts corrected *documents*, not correction rows, and is
checked after each invoice edit that writes corrections. Both versions read the corrected
documents; the score is base fields plus line count and total right against the corrected
invoice, and the draft switches on (as `auto`) only with more fields right and no fewer documents
passing the validators. Showing the scores in the UI is in the backlog.

**Acceptance criteria:** after 5 corrections a new version is generated and switches on only when
it scores better.

**Automated tests:** the trigger threshold; the activate-only-if-better rule.
