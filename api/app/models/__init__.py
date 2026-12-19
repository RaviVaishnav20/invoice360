"""ORM models. Import every model here so Alembic sees it in Base.metadata."""

from app.models.audit import AuditAction, AuditLog
from app.models.category import Category, PurchaseNature
from app.models.document import (
    Batch,
    Document,
    DocumentEvent,
    DocumentPage,
    DocumentStatus,
    SourceChannel,
)
from app.models.fx_rate import FxRate, FxSource
from app.models.invoice import Correction, Invoice, LineItem, Merchant
from app.models.llm_call import LLMCall, LLMCallStatus
from app.models.notification import Notification
from app.models.type_registry import (
    Activation,
    InvoiceType,
    InvoiceTypeAlias,
    InvoiceTypeVersion,
    ProposalStatus,
    TypeFamily,
    TypeOrigin,
    TypeProposal,
    TypeStatus,
)
from app.models.user import User, UserRole, UserStatus

__all__ = [
    "Activation",
    "AuditAction",
    "AuditLog",
    "Batch",
    "Category",
    "Correction",
    "Document",
    "DocumentEvent",
    "DocumentPage",
    "DocumentStatus",
    "FxRate",
    "FxSource",
    "Invoice",
    "InvoiceType",
    "InvoiceTypeAlias",
    "InvoiceTypeVersion",
    "LLMCall",
    "LLMCallStatus",
    "LineItem",
    "Merchant",
    "Notification",
    "ProposalStatus",
    "PurchaseNature",
    "SourceChannel",
    "TypeFamily",
    "TypeOrigin",
    "TypeProposal",
    "TypeStatus",
    "User",
    "UserRole",
    "UserStatus",
]
