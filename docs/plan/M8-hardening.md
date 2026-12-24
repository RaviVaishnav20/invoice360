# M8 — Hardening

**Goal:** accuracy is protected against regressions, costs are visible, data is backed up and can
be exported, and security is checked.

**Demo at the end:**
- A deliberately worse prompt version is refused.
- The admin sees AI cost per user.
- `make backup` / `make restore` round-trips.
- An Excel export opens with all your data.

---

## E33 — Quality and operations

### S-33.1 Evaluation regression gate
**Depends on:** S-9.2, S-10.3 · **Size:** M · **Refs:** §17

**Story:** As the admin, I want any prompt or model change that lowers accuracy caught before it
goes live.

**Tasks**
- [x] Store baseline scores per type version.
- [x] Manually activating a version runs its eval set first and is refused if any key metric drops
  by more than the tolerance (setting). The admin can override with a reason, which is
  audit-logged.
- [x] `make eval-all` writes a single summary report across all types and stages.

**Acceptance criteria:** activating a deliberately broken prompt is refused with the failing
metrics shown.

### S-33.2 AI cost view and per-user budget
**Depends on:** S-4.3, S-15.1 · **Size:** M · **Refs:** §14

**Story:** As the admin, I want to see what AI costs per user and stage, and cap it.

**Tasks**
- [x] Admin page: cost by user, stage, provider and month; average cost per invoice.
- [x] A monthly AI budget per user (optional). When it's reached:
  - bulk and Gmail imports pause
  - single uploads continue
  - the user and admin are notified

**Acceptance criteria:** costs match the sum of `llm_calls`, and a budget pause stops a Gmail
import mid-way.

### S-33.3 Backups and restore
**Depends on:** S-1.3 · **Size:** M · **Refs:** §15

**Story:** As a user, I want my data safe if the laptop fails.

**Tasks**
- [x] `make backup`: `pg_dump` + a tar of the storage volume, encrypted with a backup key and
  written to a folder you choose.
- [x] `make restore FILE=…` onto a fresh stack.
- [x] `docs/setup/backup.md`, including where to keep backups and the key.
- [x] Weekly automatic backup (asked for when the story started): the `maintenance` worker checks
  hourly and replaces one file, `invoice360-latest.backup`, when it is 7 days old.

**Acceptance criteria:** backup → `make reset` → restore brings back all users, documents and
files.

### S-33.4 Export
**Depends on:** S-29.1 · **Size:** S

**Story:** As a user, I want my data in Excel or CSV for my own use.

**Tasks**
- [ ] Export of the user's own data: invoices, line items, transactions, spend ledger, warranties
  and trips, as XLSX (one sheet each) or CSV.
- [ ] The admin can export spending only (from the admin views).

**Acceptance criteria:** the XLSX opens in Excel, and the totals match the dashboard.

### S-33.5 Security pass
**Depends on:** S-29.4, S-32.3 · **Size:** M · **Refs:** §13, §15

**Story:** As the admin, I want confidence that personal and bank data is protected.

**Tasks**
- [ ] An automated test lists every table with a `user_id` column and fails if any lacks
  row-level security or an isolation test.
- [ ] Secret scan of the repo; `pip-audit` and `pnpm audit`; fix anything high or critical.
- [ ] HTTP security headers (CSP, HSTS behind Caddy). Rate limits on sign-in, upload and the
  token endpoints.
- [ ] Log review: a test runs the full pipeline on fixtures and scans the logs for card numbers,
  passwords, tokens and email addresses.
- [ ] `docs/security.md` summarising the controls.

**Acceptance criteria:** every check passes, and `docs/security.md` lists each control and where
it's tested.
