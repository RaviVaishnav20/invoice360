"""Application settings, read from environment variables (see .env.example).

Secret values are `SecretStr`, so they show as `**********` in `repr`, `str` and logs. Read one
with `.get_secret_value()` only where it is used.

`get_settings()` raises `SettingsError` naming every missing or invalid variable. Run
`python -m app.config` to check the environment: it prints that message and exits 1.

Each service gets only the secrets it needs (S-36.8, `ROLE_SECRETS`): the secret fields are
optional here, `python -m app.config --role worker` checks that a service has all of its own, and
`Settings.secret()` names the secret a service was not given instead of failing on `None`.
"""

import argparse
import datetime as dt
import re
import sys
from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal, get_args

from cryptography.fernet import Fernet
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    Field,
    PositiveInt,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings import SettingsError as SourceError
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

# Postgres roles (S-2.4, architecture §13). Fixed names: migrations grant to them by name.
APP_OWNER_ROLE = "app_owner"  # owns the tables and runs migrations
APP_USER_ROLE = "app_user"  # serves requests; row-level security applies
APP_ADMIN_ROLE = "app_admin"  # reads only the admin_spending_* views (S-15.1)

# An age X25519 secret key, as `age-keygen` prints it (Bech32: upper-case letters and digits).
_AGE_SECRET_KEY = re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{58}")


SecretName = Literal[
    "database_url",
    "database_owner_url",
    "postgres_password",
    "redis_url",
    "app_encryption_key",
    "backup_key",
    "foundry_claude_api_key",
    "foundry_gpt_api_key",
    "google_client_secret",
]
SECRET_NAMES: tuple[SecretName, ...] = get_args(SecretName)

Role = Literal["all", "migrate", "api", "worker", "maintenance", "beat"]
_SERVING: frozenset[SecretName] = frozenset({"database_url", "redis_url", "app_encryption_key"})
# The secrets each kind of service must have to start (S-36.8). docker-compose.yml gives each
# service these and, where it uses them, the optional ones (AI keys, Google, the backup key).
# `all` is the whole .env: `make check-config` and the one-off `cli` container.
ROLE_SECRETS: dict[Role, frozenset[SecretName]] = {
    "all": frozenset(
        {
            "database_url",
            "database_owner_url",
            "postgres_password",
            "redis_url",
            "app_encryption_key",
        }
    ),
    # Sets up the database roles and applies migrations, then exits.
    "migrate": frozenset({"database_url", "database_owner_url", "postgres_password"}),
    "api": _SERVING,
    "worker": _SERVING,
    # Backups (pg_dump as the superuser) and the other scheduled jobs.
    "maintenance": _SERVING | {"database_owner_url", "postgres_password"},
    "beat": frozenset({"redis_url"}),
}


class SettingsError(RuntimeError):
    """The environment is missing or has invalid settings. The message never contains values."""


class Stage(StrEnum):
    """Pipeline stages that call an AI model (architecture §14)."""

    TRIAGE = "triage"
    EMAIL_LABEL = "email_label"
    ITEM_CATEGORY = "item_category"
    PRODUCT_MATCH = "product_match"
    MERCHANT = "merchant"
    TXN_TYPE = "txn_type"
    EXTRACT = "extract"
    STATEMENT_IDENTIFY = "statement_identify"
    STATEMENT_EXTRACT = "statement_extract"
    STATEMENT_COLUMNS = "statement_columns"
    GENERATE_TYPE = "generate_type"


Provider = Literal["claude", "gpt"]
# Who answered a call: a real provider, or the fake one of the e2e stack (LLM_FAKE, S-36.11). Never
# a setting a stage, a fallback or an admin's "reprocess with…" can choose.
CallProvider = Literal["claude", "gpt", "fake"]
ModelClass = Literal["small", "mid", "strong"]


class ModelPrice(BaseModel):
    """A deployment's price in USD per million tokens."""

    input: Decimal = Field(ge=0)
    output: Decimal = Field(ge=0)


class RateLimit(BaseModel):
    """A provider's quota per minute. 0 means no limit on that measure."""

    rpm: int = Field(default=0, ge=0)  # requests per minute
    tpm: int = Field(default=0, ge=0)  # tokens per minute, input and output together


class Settings(BaseSettings):
    # Empty values count as unset, so `DATABASE_URL=` is reported as missing.
    model_config = SettingsConfigDict(extra="ignore", env_ignore_empty=True)

    # --- Core. The secrets are required by the services that use them (ROLE_SECRETS) ---
    database_url: SecretStr | None = None  # connects as app_user
    database_owner_url: SecretStr | None = None  # connects as app_owner; migrations and backups
    redis_url: SecretStr | None = None
    app_encryption_key: SecretStr | None = None
    app_base_url: AnyHttpUrl
    # development: API docs at /api/docs (S-36.8). The production stack (`make up-tunnel`) and the
    # default leave them off.
    app_env: Literal["development", "production"] = "production"
    # True only in the containers `make e2e` starts in their own Compose project (REVIEW H1): the
    # end-to-end test accounts can be seeded and sign in there, nowhere else. Never set it in .env.
    e2e_stack: bool = False
    storage_path: Path
    # Folder holding the versioned prompts and schemas (the repo's schemas/, mounted read-only).
    schemas_path: Path = Path("/schemas")

    health_timeout_seconds: float = 2.0

    # --- Image preprocessing (S-5.2, architecture §4.1) ---
    image_max_long_edge: int = Field(default=2000, ge=500)  # page images are shrunk to this
    # Images with more pixels are refused before they're decoded (decompression bombs).
    image_max_pixels: int = Field(default=100_000_000, ge=1_000_000)
    image_jpeg_quality: int = Field(default=90, ge=50, le=95)
    # An image taller than this many times its width is cut into overlapping tiles (S-5.4).
    image_tile_ratio: float = Field(default=2.5, ge=1.5)

    # --- PDF preprocessing (S-5.3, architecture §4.1) ---
    pdf_render_dpi: int = Field(default=200, ge=72, le=400)  # page images are rendered at this
    # A PDF with more pages is refused, unless triage finds a bank or card statement (S-34.7).
    pdf_max_pages: int = Field(default=30, ge=1)
    # A statement may have up to this many pages; each is one AI call (S-34.7). A PDF with more is
    # refused at preprocessing, whatever it is.
    statement_max_pages: int = Field(default=200, ge=1)
    # A page with at least this many non-space characters of text is `digital`, else `scanned`.
    pdf_text_min_chars: int = Field(default=20, ge=1)

    # --- Quality checks (S-6.1, architecture §4.1 stage 3) ---
    # Each check fails below (or above) its `fail` value and is borderline up to the other one.
    # Blur is the Laplacian variance of the page scaled to a long edge of 1000px.
    quality_blur_fail: float = Field(default=40.0, ge=0)
    quality_blur_borderline: float = Field(default=100.0, ge=0)
    # Mean brightness, 0 (black) to 255 (white).
    quality_dark_fail: float = Field(default=40.0, ge=0, le=255)
    quality_dark_borderline: float = Field(default=70.0, ge=0, le=255)
    quality_bright_fail: float = Field(default=245.0, ge=0, le=255)
    quality_bright_borderline: float = Field(default=230.0, ge=0, le=255)
    # Standard deviation of the pixel values; low contrast counts as too dark or too bright.
    quality_contrast_fail: float = Field(default=10.0, ge=0)
    quality_contrast_borderline: float = Field(default=20.0, ge=0)
    # A light PDF page with contrast below this and blur below QUALITY_BLUR_FAIL has almost no ink:
    # a blank page, such as the footer page a browser adds when printing an email (S-34.14).
    quality_blank_contrast: float = Field(default=6.0, ge=0)
    # Shorter side of the page image, in pixels: fails below the first, borderline below the second.
    quality_min_short_edge_fail: int = Field(default=300, ge=1)
    quality_min_short_edge: int = Field(default=600, ge=1)

    # --- Database superuser: creates the roles above (app.db_roles) and the test database ---
    postgres_user: str = "invoice360"
    postgres_password: SecretStr | None = None

    # --- Sign-in (architecture §13) ---
    session_cookie_name: str = "i360_session"
    session_ttl_seconds: int = 60 * 60 * 24 * 7  # sliding: renewed on each request
    # S-36.7: a session ends this long after sign-in, however often it is used.
    session_max_age_seconds: int = Field(default=60 * 60 * 24 * 30, ge=60)
    login_max_failures: int = 5  # per email and client IP
    login_max_failures_all_ips: int = Field(default=50, ge=1)  # per email, from every address
    login_lockout_seconds: int = 15 * 60

    # --- Request rate limits, per minute (S-33.5, architecture §15; 429 when over) ---
    rate_limit_sign_in_failures_per_minute: int = Field(default=10, ge=1)  # per client IP
    rate_limit_upload_per_minute: int = Field(default=60, ge=1)  # per user: Upload tab, share
    # Per user: making Shortcut upload tokens and starting a Google connection.
    rate_limit_tokens_per_minute: int = Field(default=10, ge=1)
    rate_limit_token_upload_per_minute: int = Field(default=30, ge=1)  # Shortcut upload, per IP

    # --- Azure Foundry (required by the AI stories, optional until then) ---
    foundry_claude_endpoint: AnyHttpUrl | None = None
    foundry_claude_api_key: SecretStr | None = None
    foundry_gpt_endpoint: AnyHttpUrl | None = None
    foundry_gpt_api_key: SecretStr | None = None
    llm_timeout_seconds: float = 120.0  # per attempt
    llm_max_retries: int = 4  # retries after the first attempt, on 429, 5xx and dropped connections
    llm_retry_base_seconds: float = 1.0  # backoff: random wait up to base * 2^retry
    llm_retry_max_seconds: float = 30.0  # longest single wait, Retry-After included
    llm_max_output_tokens: int = 16000
    # Every AI call is answered by the fake provider from recorded answers (`app.llm.fake`), never
    # by a real model, with no Foundry keys needed (S-36.11). Only where E2E_STACK is true: the
    # containers `make e2e` starts, locally and in CI. Never set it in .env.
    llm_fake: bool = False

    # --- Throughput (S-17.2, architecture §7) ---
    # Per-provider quota, shared by every worker through Redis, as JSON:
    # {"claude": {"rpm": 50, "tpm": 200000}}. A provider left out is not limited.
    llm_rate_limits: dict[Provider, RateLimit] = {}
    # A call waits in place for its turn up to this long; a longer wait puts its job back on the
    # queue instead, so a worker isn't held.
    llm_rate_max_wait_seconds: float = Field(default=20.0, ge=0)
    # How often a document's AI stage is put back on the queue after a 429 (from the provider,
    # after its retries, or from the limiter) before the document is marked failed.
    llm_requeue_max: int = Field(default=10, ge=0)
    # A document in a pipeline status untouched this long lost its stage's message: it is queued
    # again (REVIEW H2, `app.pipeline.stuck`). Keep it above LLM_REQUEUE_MAX x 5 minutes and the
    # one hour Redis waits before delivering a dead worker's message again.
    pipeline_stuck_minutes: int = Field(default=120, ge=70)
    # A statement's pages are read in parallel, this many at a time (S-25.2). The rate limiter
    # still applies to each call.
    statement_page_concurrency: int = Field(default=4, ge=1, le=16)
    # How often a statement whose pages the AI model refused is put back on the queue before it
    # is saved without those pages, for the user to retry or leave out (S-34.31). A model's
    # guardrail refuses the same page every time, so keep it low.
    statement_refused_requeue_max: int = Field(default=2, ge=0)
    # A digital statement page is read from its text, as markdown with no image, and read again
    # from its image only when its balances don't add up (S-34.24). Off until `make
    # eval-statements` shows it is as accurate as reading the images.
    statement_text_first: bool = False

    # Deployment names per provider and model class.
    claude_deployment_small: str = "claude-haiku"
    claude_deployment_mid: str = "claude-sonnet"
    claude_deployment_strong: str = "claude-opus"
    gpt_deployment_small: str = "gpt-mini"
    gpt_deployment_mid: str = "gpt"
    gpt_deployment_strong: str = "gpt"

    # Provider and model class per stage (defaults follow architecture §14).
    llm_triage_provider: Provider = "claude"
    llm_triage_model_class: ModelClass = "small"
    llm_email_label_provider: Provider = "claude"
    llm_email_label_model_class: ModelClass = "small"
    llm_item_category_provider: Provider = "claude"
    llm_item_category_model_class: ModelClass = "small"
    llm_product_match_provider: Provider = "claude"
    llm_product_match_model_class: ModelClass = "small"
    llm_merchant_provider: Provider = "claude"
    llm_merchant_model_class: ModelClass = "small"
    llm_txn_type_provider: Provider = "claude"
    llm_txn_type_model_class: ModelClass = "small"
    llm_extract_provider: Provider = "claude"
    llm_extract_model_class: ModelClass = "mid"
    llm_statement_identify_provider: Provider = "claude"
    llm_statement_identify_model_class: ModelClass = "small"
    llm_statement_extract_provider: Provider = "claude"
    llm_statement_extract_model_class: ModelClass = "mid"
    llm_statement_columns_provider: Provider = "claude"
    llm_statement_columns_model_class: ModelClass = "mid"
    llm_generate_type_provider: Provider = "claude"
    llm_generate_type_model_class: ModelClass = "strong"

    # Optional fallback per stage, tried once when the primary fails (S-4.3). The model class
    # defaults to the stage's own class.
    llm_triage_fallback_provider: Provider | None = None
    llm_triage_fallback_model_class: ModelClass | None = None
    llm_email_label_fallback_provider: Provider | None = None
    llm_email_label_fallback_model_class: ModelClass | None = None
    llm_item_category_fallback_provider: Provider | None = None
    llm_item_category_fallback_model_class: ModelClass | None = None
    llm_product_match_fallback_provider: Provider | None = None
    llm_product_match_fallback_model_class: ModelClass | None = None
    llm_merchant_fallback_provider: Provider | None = None
    llm_merchant_fallback_model_class: ModelClass | None = None
    llm_txn_type_fallback_provider: Provider | None = None
    llm_txn_type_fallback_model_class: ModelClass | None = None
    llm_extract_fallback_provider: Provider | None = None
    llm_extract_fallback_model_class: ModelClass | None = None
    llm_statement_identify_fallback_provider: Provider | None = None
    llm_statement_identify_fallback_model_class: ModelClass | None = None
    llm_statement_extract_fallback_provider: Provider | None = None
    llm_statement_extract_fallback_model_class: ModelClass | None = None
    llm_statement_columns_fallback_provider: Provider | None = None
    llm_statement_columns_fallback_model_class: ModelClass | None = None
    llm_generate_type_fallback_provider: Provider | None = None
    llm_generate_type_fallback_model_class: ModelClass | None = None

    # --- Type registry (S-11.1, architecture §5.4) ---
    # Samples of an unknown type, counted across all users, before the generator drafts one.
    type_min_samples: int = Field(default=2, ge=1)
    # Failed generations or background tests before a proposal gives up (S-11.3).
    type_max_attempts: int = Field(default=3, ge=1)
    # Watchdog (S-11.4): hourly, an automatically switched-on version with at least MIN_DOCS
    # documents is rolled back when more than MAX_BAD_PCT % of its last WINDOW need review or fail
    # a validator.
    type_watchdog_min_docs: int = Field(default=10, ge=1)
    type_watchdog_window: int = Field(default=20, ge=1)
    type_watchdog_max_bad_pct: int = Field(default=20, ge=0, le=100)
    # Improvements (S-11.5): documents of a generated type that users corrected since the last
    # attempt before version n+1 is drafted and compared with the current version.
    type_improve_min_corrections: int = Field(default=5, ge=1)
    # Regression gate (S-33.1): switching a version on by hand first reads up to MAX_DOCS of the
    # type's reviewed or corrected invoices with it and with the active version. It is refused when
    # any key metric drops by more than TOLERANCE (0.02 = 2 points). With fewer than MIN_DOCS
    # documents it is switched on untested.
    type_gate_tolerance: float = Field(default=0.02, ge=0, le=1)
    type_gate_max_docs: int = Field(default=10, ge=1)
    type_gate_min_docs: int = Field(default=3, ge=1)

    # --- Exchange rates (S-12.1, architecture §6.2) ---
    # ECB reference rates: the latest day, and the full history (both zipped CSV files).
    fx_ecb_daily_url: AnyHttpUrl = AnyHttpUrl(
        "https://www.ecb.europa.eu/stats/eurofxref/eurofxref.zip"
    )
    fx_ecb_history_url: AnyHttpUrl = AnyHttpUrl(
        "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist.zip"
    )
    # A rate older than this many days before the date asked for is not used (no rate instead).
    fx_max_age_days: int = Field(default=31, ge=1)
    # The daily update keeps the ECB history from this date: on a fresh install, or when the stored
    # rates start later (an install that loaded only the last month), it loads the history file.
    fx_history_from: dt.date = dt.date(2015, 1, 1)

    # --- Cross-currency transfers (S-27.2, architecture §10.2) ---
    # The money received may differ from the money sent at the reference rate by this share (0.04:
    # 4%) either way, and arrive within this many working days (Monday to Friday).
    transfer_fx_tolerance: Decimal = Field(default=Decimal("0.04"), ge=0, lt=1)
    transfer_fx_max_working_days: int = Field(default=3, ge=0)

    # --- Matching invoices and transactions (S-28.1, architecture §10.4) ---
    # A transaction is dated 0 to this many days after its invoice. Across currencies the AED
    # amounts may differ by this share (0.04: 4%), for the card's FX markup. A pair scoring at
    # least the auto score, and the only such pair on both sides, is linked; from the suggest
    # score up it is suggested.
    match_max_days: int = Field(default=5, ge=0)
    # A charge of exactly the invoice's amount that names its merchant, paid later than
    # `match_max_days` but within this many days, is suggested, never linked (REVIEW.md H5).
    match_suggest_max_days: int = Field(default=45, ge=0)
    match_fx_tolerance: Decimal = Field(default=Decimal("0.04"), ge=0, lt=1)
    match_auto_score: Decimal = Field(default=Decimal("0.9"), gt=0, le=1)
    match_suggest_score: Decimal = Field(default=Decimal("0.6"), gt=0, le=1)
    # The missing-invoice nudge (S-28.3): an Electronics or Appliances charge of at least this
    # many AED with no invoice a week after it was made.
    nudge_min_aed: Decimal = Field(default=Decimal("500"), ge=0)

    # --- Purchase type (S-13.3, architecture §11) ---
    # An Electronics or Appliances item is durable from this value in AED up; cheaper is consumable.
    durable_min_aed: Decimal = Field(default=Decimal("500"), ge=0)

    # --- Recurring purchases (S-19.2, S-34.16, architecture §11) ---
    # A product bought on at least this many days in the last 6 months is bought often. When the
    # gaps' coefficient of variation (standard deviation / mean) is below the limit, it also has a
    # steady rhythm: "every N days" and "next due" are shown for it.
    recurring_min_purchases: int = Field(default=3, ge=3)
    recurring_max_cv: Decimal = Field(default=Decimal("0.5"), gt=0)

    # --- Warranties (S-20.1, architecture §11) ---
    # Months of warranty assumed for a durable item when the invoice prints none, by category name
    # (case ignored; the item's own category first, then each parent up to the top), as JSON.
    warranty_default_months: dict[str, PositiveInt] = {"Electronics": 12, "Appliances": 12}

    # Prices per deployment name, in USD per million tokens, as JSON:
    # {"claude-sonnet": {"input": 3, "output": 15}}. A deployment without a price is logged with
    # no cost.
    llm_prices: dict[str, ModelPrice] = {}
    # AED per USD for AI costs (the AED is pegged at 3.6725).
    usd_aed_rate: Decimal = Field(default=Decimal("3.6725"), gt=0)

    # --- Google OAuth (S-30.2; all three are needed to connect Gmail, docs/setup/google.md) ---
    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None
    google_redirect_uri: AnyHttpUrl | None = None

    # --- Backups (S-33.3, docs/setup/backup.md) ---
    # age secret key that encrypts the backup file (`make gen-backup-key`). Without it, no backup
    # is made.
    backup_key: SecretStr | None = None
    # Folder inside the containers where the backup is written; docker compose mounts BACKUP_DIR
    # (the folder on the laptop, default ./backups) here.
    backup_path: Path = Path("/backups")
    # The scheduled job makes a new backup when the last one is this many days old.
    backup_interval_days: int = Field(default=1, ge=1)
    # Backups kept after each new one (S-36.9): the newest of each of this many days, and the
    # newest of each of this many weeks. Older ones are deleted.
    backup_keep_daily: int = Field(default=7, ge=1)
    backup_keep_weekly: int = Field(default=4, ge=0)
    # Set by infra/settings-env.sh when .env has a BACKUP_KEY: the API shows whether backups are
    # set up without holding the key (S-36.8).
    backup_key_set: bool = False

    # --- Email rendering (S-36.8): the sandboxed renderer service, with no secrets or internet ---
    renderer_url: AnyHttpUrl = AnyHttpUrl("http://renderer:8080")

    @field_validator("backup_key")
    @classmethod
    def _valid_age_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not _AGE_SECRET_KEY.fullmatch(value.get_secret_value()):
            raise ValueError("must be an age secret key; generate one with `make gen-backup-key`")
        return value

    @field_validator("app_encryption_key")
    @classmethod
    def _valid_fernet_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return value
        try:
            Fernet(value.get_secret_value())
        except (ValueError, TypeError):
            # No `from exc`: the original error could carry the value.
            raise ValueError("must be a Fernet key; generate one with `make gen-key`") from None
        return value

    @field_validator("app_base_url")
    @classmethod
    def _base_url_is_an_origin(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        # Caddy serves this address and the web app reads its hostname (S-16.1), so it must be
        # scheme, host and optional port only.
        if value.path not in (None, "/") or value.query or value.fragment or value.username:
            raise ValueError("must be scheme, host and optional port only, e.g. https://host")
        return value

    @field_validator("database_url")
    @classmethod
    def _connects_as_app_user(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            _check_database_url(value, APP_USER_ROLE)
        return value

    @field_validator("database_owner_url")
    @classmethod
    def _connects_as_app_owner(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            _check_database_url(value, APP_OWNER_ROLE)
        return value

    @model_validator(mode="after")
    def _quality_thresholds_in_order(self) -> "Settings":
        pairs = (
            ("quality_blur_fail", "quality_blur_borderline"),
            ("quality_dark_fail", "quality_dark_borderline"),
            ("quality_bright_borderline", "quality_bright_fail"),
            ("quality_blank_contrast", "quality_contrast_fail"),
            ("quality_contrast_fail", "quality_contrast_borderline"),
            ("quality_min_short_edge_fail", "quality_min_short_edge"),
        )
        for low, high in pairs:
            if getattr(self, low) > getattr(self, high):
                raise ValueError(f"{low.upper()} must not be more than {high.upper()}")
        return self

    @model_validator(mode="after")
    def _fake_ai_only_in_e2e(self) -> "Settings":
        if self.llm_fake and not self.e2e_stack:
            raise ValueError(
                "LLM_FAKE answers every AI call with made-up data: it is allowed only in the "
                "make e2e stack (E2E_STACK=true)"
            )
        return self

    @model_validator(mode="after")
    def _same_database(self) -> "Settings":
        if self.database_url is None or self.database_owner_url is None:
            return self
        user = parse_database_url(self.database_url)
        owner = parse_database_url(self.database_owner_url)
        if (user.host, user.port, user.database) != (owner.host, owner.port, owner.database):
            raise ValueError(
                "DATABASE_URL and DATABASE_OWNER_URL must use the same host, port and database"
            )
        return self

    def secret(self, name: SecretName) -> SecretStr:
        """A secret this service needs. Raises `SettingsError` naming it when the service wasn't
        given it (docker-compose.yml, ROLE_SECRETS) or .env leaves it empty."""
        value: SecretStr | None = getattr(self, name)
        if value is None:
            raise SettingsError(
                f"{name.upper()} is not set for this service (see .env.example and the service's "
                "secrets in docker-compose.yml)."
            )
        return value

    def missing_secrets(self, role: Role) -> list[str]:
        """The secrets `role` needs that are not set, as environment variable names."""
        return sorted(name.upper() for name in ROLE_SECRETS[role] if getattr(self, name) is None)

    @property
    def backups_configured(self) -> bool:
        """A backup key is set, here or (for a service not given it) in .env."""
        return self.backup_key is not None or self.backup_key_set

    @property
    def docs_enabled(self) -> bool:
        """API docs and the OpenAPI schema are served only in development (L7)."""
        return self.app_env == "development"

    @property
    def cookie_secure(self) -> bool:
        """Mark cookies Secure when the app is served over HTTPS (the phone hostname, S-16.1)."""
        return self.app_base_url.scheme == "https"

    @property
    def app_hostname(self) -> str:
        """The hostname users open; Google's redirect address will use it too (M7)."""
        return self.app_base_url.host or ""

    def stage_model(self, stage: Stage) -> tuple[Provider, str]:
        """The provider and deployment name a stage uses."""
        provider: Provider = getattr(self, f"llm_{stage.value}_provider")
        return provider, self.deployment(provider, stage)

    def deployment(self, provider: Provider, stage: Stage) -> str:
        """The deployment name `provider` uses for a stage's model class."""
        model_class: ModelClass = getattr(self, f"llm_{stage.value}_model_class")
        return self.class_deployment(provider, model_class)

    def class_deployment(self, provider: Provider, model_class: ModelClass) -> str:
        """The deployment name of one provider's model class."""
        deployment: str = getattr(self, f"{provider}_deployment_{model_class}")
        return deployment

    def stage_fallback(self, stage: Stage) -> tuple[Provider, str] | None:
        """The fallback provider and deployment of a stage, if one is set."""
        provider: Provider | None = getattr(self, f"llm_{stage.value}_fallback_provider")
        if provider is None:
            return None
        model_class: ModelClass = getattr(
            self, f"llm_{stage.value}_fallback_model_class"
        ) or getattr(self, f"llm_{stage.value}_model_class")
        return provider, self.class_deployment(provider, model_class)

    def configured_deployments(self) -> set[str]:
        """Every deployment a stage may call: its model and its fallback's."""
        found: set[str] = set()
        for stage in Stage:
            found.add(self.stage_model(stage)[1])
            fallback = self.stage_fallback(stage)
            if fallback is not None:
                found.add(fallback[1])
        return found


def parse_database_url(value: SecretStr) -> URL:
    """The SQLAlchemy URL in a secret. The error never includes the value."""
    try:
        return make_url(value.get_secret_value())
    except ArgumentError:
        raise ValueError("must be a database URL like postgresql+psycopg://…") from None


def _check_database_url(value: SecretStr, role: str) -> None:
    url = parse_database_url(value)
    if url.username != role:
        raise ValueError(f"must connect as the {role} role (see .env.example)")
    if not url.password:
        raise ValueError(f"must include the {role} password")
    if not url.database:
        raise ValueError("must name the database")


def _describe(exc: ValidationError) -> str:
    """One line per problem, naming the variable. Built from `loc` and `msg` only: pydantic's own
    message includes the input value, which may be a secret."""
    missing: list[str] = []
    invalid: list[str] = []
    for error in exc.errors():
        if not error["loc"]:  # a check across variables names them in its message
            invalid.append(f"Invalid environment: {error['msg']}")
            continue
        name = str(error["loc"][0]).upper()
        if error["type"] == "missing":
            missing.append(name)
        else:
            invalid.append(f"Invalid environment variable {name}: {error['msg']}")
    lines = []
    if missing:
        lines.append("Missing required environment variable(s): " + ", ".join(missing))
    lines.extend(invalid)
    lines.append("See .env.example.")
    return "\n".join(lines)


_SOURCE_FIELD = re.compile(r'field "([a-z0-9_]+)"')


def _describe_source_error(exc: SourceError) -> str:
    match = _SOURCE_FIELD.search(str(exc))
    name = match.group(1).upper() if match else "a variable"
    return (
        f"Invalid environment variable {name}: not valid JSON (check its quotes, commas and "
        "closing brackets)\nSee .env.example."
    )


@lru_cache
def get_settings() -> Settings:
    try:
        return Settings()
    except ValidationError as exc:
        raise SettingsError(_describe(exc)) from None
    except SourceError as exc:
        # A JSON-valued variable (e.g. LLM_PRICES) that doesn't parse. pydantic-settings names the
        # field but not the value; chaining would show the JSON error, which can quote it.
        raise SettingsError(_describe_source_error(exc)) from None


def check(role: Role = "all") -> Settings:
    """Settings for a service of this kind; `SettingsError` names anything missing or invalid."""
    settings = get_settings()
    missing = settings.missing_secrets(role)
    if missing:
        raise SettingsError(
            "Missing required environment variable(s): "
            + ", ".join(missing)
            + "\nSee .env.example."
        )
    return settings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check the settings a service needs.")
    parser.add_argument("--role", choices=get_args(Role), default="all")
    role: Role = parser.parse_args(argv).role
    try:
        check(role)
    except SettingsError as exc:
        print(f"Configuration error.\n{exc}", file=sys.stderr)
        return 1
    print("Configuration OK.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
