# Security controls

Each control protecting personal and bank data, where it is enforced, and the automated check that
proves it. Design: [architecture §13 and §15](architecture.md#15-security-and-privacy). Updated in
S-33.5.

Run every check with `make lint`, `make test` and `make audit`. CI (`.github/workflows/ci.yml`) runs
all three.

## Data isolation and the admin

| Control | Where | Tested by |
|---|---|---|
| Every table with a `user_id` column has row-level security and all four policies | migrations, `api/app/rls.py` | `tests/test_isolation.py::test_every_user_table_has_row_level_security` |
| Every such table has an isolation test: user B can't read, change, delete or create user A's rows | `tests/isolation.py::assert_isolated`, one call per table | `tests/test_security.py::test_every_user_table_has_an_isolation_test` (reads the tests; fails naming any table without one) |
| The API connects as `app_user`, which can't bypass row-level security; each request is scoped to its user (`SET LOCAL app.user_id`) | `api/app/db.py`, `api/app/auth/deps.py` | `tests/test_isolation.py` (roles, scope, switching users) |
| The admin sees spending only: `app_admin` reads only the `admin_spending_*` views | `api/app/admin/`, migrations | `tests/test_admin_spending.py::test_views_show_spend_only`, `tests/test_admin_statement_spend.py::test_app_admin_cant_read_the_users_money`, `::test_app_admin_reads_only_the_admin_spending_views` |
| "View as" refuses balances, accounts, statements and transactions | `api/app/admin/view_as.py` | `tests/test_admin_statement_spend.py::test_view_as_refuses_balances_accounts_and_statements`, `::test_view_as_refuses_a_transaction` |

## Secrets at rest

| Control | Where | Tested by |
|---|---|---|
| Google refresh tokens and saved statement passwords are encrypted with Fernet (`APP_ENCRYPTION_KEY`) | `api/app/crypto.py` | `tests/test_crypto.py`, `tests/test_connected_accounts.py::test_the_refresh_token_is_encrypted_at_rest`, `tests/test_passwords.py::test_a_saved_password_is_encrypted_and_round_trips` |
| A password typed once is kept only encrypted, and only until it is used | `api/app/passwords/one_time.py` | `tests/test_password_prompt.py::test_a_one_time_password_is_kept_only_encrypted` |
| Sign-in passwords are hashed with Argon2id | `api/app/auth/passwords.py` | `tests/test_auth.py` |
| Session and upload tokens are stored only as hashes | `api/app/auth/sessions.py`, `api/app/upload_tokens/service.py` | `tests/test_auth.py::test_redis_stores_only_a_hash_of_the_token`, `tests/test_upload_tokens.py::test_a_token_is_shown_once_and_only_its_hash_is_stored` |
| Backups are encrypted with `BACKUP_KEY` (age) | `api/app/backup/` | `tests/test_backup.py` |
| Secrets live only in `.env` (git-ignored); settings never print their values | `api/app/config.py` | `tests/test_config.py::test_repr_and_str_mask_secrets`, `make audit-secrets` (gitleaks on every commit) |

## Personal data

| Control | Where | Tested by |
|---|---|---|
| Accounts take only the last 4 digits; a full number is refused and never repeated or logged | `api/app/accounts/` | `tests/test_accounts.py::test_a_full_number_is_refused_and_never_repeated_or_logged`, `::test_the_database_refuses_anything_but_four_digits` |
| A 422 never repeats the values it rejected | `api/app/main.py::validation_error` | `tests/test_accounts.py`, `tests/test_passwords.py::test_refusals_never_repeat_the_password` |
| Exports cut long numbers to their last 4 digits | `api/app/export/` | `tests/test_export.py::test_long_numbers_are_cut_to_their_last_4_digits` |
| Nothing logged carries a card number, email address, password or token, across sign-in, the pipeline, statement passwords, upload tokens, Gmail import and connecting Google | every logger | `tests/test_log_safety.py::test_no_secret_or_personal_detail_is_logged` |
| No password or token is sent to the AI | `api/app/llm/` callers | `tests/test_log_safety.py` (scans every AI request of the same flows) |
| Few-shot examples for the type generator have personal details removed | `api/app/registry/` | `tests/test_type_generator.py::test_the_request_holds_redacted_answers_and_labelled_images` |
| Statement amounts, references and UPI IDs are never sent to the transaction typer | `api/app/statements/` | `tests/test_classify.py::test_amounts_references_and_vpas_are_never_sent` |
| Email bodies are dropped once an email is decided; skipped emails keep only their ID and the decision | `api/app/google/` | `tests/test_mail_decisions.py::test_processing_and_skipping_decide_the_emails_and_drop_their_text`, `tests/test_mail_import.py::test_logs_carry_no_email_content` |

## Uploads

| Control | Where | Tested by |
|---|---|---|
| Type and size limits | `api/app/documents/service.py`, `api/app/storage.py` | `tests/test_documents.py::test_a_file_over_the_size_limit_is_rejected`, `tests/test_storage.py::test_too_large_leaves_nothing` |
| ZIP slip, ZIP bombs and oversized archives are refused | `api/app/documents/` | `tests/test_zip_upload.py::test_a_zip_with_an_unsafe_path_is_refused_whole`, `::test_zip_slip_names_are_seen_as_unsafe`, `::test_a_zip_bomb_is_refused`, `::test_a_zip_over_the_archive_size_limit` |
| Images over `IMAGE_MAX_PIXELS` are refused before decoding (decompression bombs) | `api/app/pipeline/preprocess.py` | `tests/test_preprocess.py::test_the_pixel_limit_is_a_setting`, `tests/test_preprocess_pdf.py::test_a_huge_page_is_rendered_within_the_pixel_limit` |

## Sessions, rate limits and headers

| Control | Where | Tested by |
|---|---|---|
| Session cookie: `HttpOnly`, `SameSite=Lax`, `Secure` over HTTPS | `api/app/auth/router.py` | `tests/test_auth.py::test_cookie_is_secure_over_https` |
| Sign-in locks an email at one client IP after `LOGIN_MAX_FAILURES` (5) failures there, and at every address after `LOGIN_MAX_FAILURES_ALL_IPS` (50) in all, for `LOGIN_LOCKOUT_SECONDS` (15 min). Wrong current passwords lock a password change the same way, whatever the address | `api/app/auth/lockout.py` | `tests/test_auth.py::test_sixth_attempt_is_locked_even_with_right_password`, `::test_failures_at_one_address_dont_lock_another`, `::test_guessing_from_many_addresses_locks_the_email`, `tests/test_account.py::test_guessing_the_current_password_locks_whatever_the_address` |
| A temporary password only lets its user see who they are, choose a new one and sign out | `api/app/auth/temporary.py`, `api/app/auth/deps.py` | `tests/test_temporary_password.py` |
| An admin's password reset ends the user's sessions and deletes their upload tokens | `api/app/admin/router.py` | `tests/test_upload_tokens.py::test_a_password_reset_revokes_the_users_tokens_only` |
| A failed database query's message leaves out its parameters (PostgreSQL's detail line may still name a duplicate key's value) | `api/app/db.py` | `tests/test_security.py::test_a_failed_query_never_repeats_its_values` |
| Rate limits, per minute, 429 with `Retry-After` when over: failed sign-ins 10 per client IP (successful ones never count: a household shares one address); uploads (Upload tab and Android share) 60 per user; making upload tokens and starting a Google connection 10 per user; Shortcut uploads 30 per client IP (also slows token guessing). Set with `RATE_LIMIT_*` in `.env` | `api/app/ratelimit.py` | `tests/test_request_limits.py` |
| The client IP is the last `X-Forwarded-For` entry (set by Caddy, Cloudflare or Next.js), so earlier forged entries don't reset a limit. The API port is bound to 127.0.0.1 | `api/app/ratelimit.py::client_ip`, `docker-compose.yml` | `tests/test_request_limits.py::test_forged_forwarded_addresses_dont_reset_the_limit` |
| Pages: CSP (this origin only, no plugins or framing, `unsafe-eval` in development only), `X-Content-Type-Options`, `X-Frame-Options`, `Referrer-Policy`, `Permissions-Policy` (camera for this site only) | `web/lib/security-headers.ts`, `web/next.config.ts` | `web/lib/security-headers.test.ts` |
| HSTS when `APP_BASE_URL` is `https://`, from the web app and from Caddy | `web/lib/security-headers.ts`, `infra/caddy/Caddyfile` | `web/lib/security-headers.test.ts` |
| API answers: `nosniff`, no framing, `Referrer-Policy` (Next.js passes `/api/*` through without the page headers) | `api/app/security_headers.py` | `tests/test_security.py::test_api_answers_carry_security_headers` |

The CSP allows inline scripts, because Next.js starts every page with one. A nonce per request
would remove that need, but it makes every page render dynamically and turns off the static shells
from `cacheComponents` and `partialPrefetching`.

## Dependencies and secrets in git

| Check | Command | Fails on |
|---|---|---|
| Python dependencies (`uv.lock`) | `make audit-python` (pip-audit) | any known vulnerability not listed as ignored |
| Web dependencies (`pnpm-lock.yaml`) | `make audit-web` (`pnpm audit`) | high or critical |
| Secrets in any commit | `make audit-secrets` (gitleaks) | any finding not in `.gitleaksignore` |

Accepted for now:

- **CVE-2026-137940** (GHSA-rr9w-vmjp-9cg9), Pillow 13.0.0, moderate: `ImageMath` divide or modulo
  by -1 crashes on a crafted TIFF. No fixed release yet, and the app never calls `ImageMath`.
  Ignored in the `Makefile` (`PIP_AUDIT_IGNORE`); drop the ignore and upgrade once Pillow ships a
  fix.
- `.gitleaksignore`: a placeholder token in `docs/setup/ios-shortcut.md`, and fixed passwords of
  the end-to-end tests' throwaway users in `web/e2e/admin.spec.ts`.
