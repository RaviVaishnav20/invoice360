"""ORM models. Import every model here so Alembic sees it in Base.metadata."""

from app.models.account import CARD_TYPES, Account, AccountStatus, AccountType
from app.models.asset import Asset, AssetPhoto, AssetStatus
from app.models.audit import AuditAction, AuditLog
from app.models.category import (
    Category,
    CategorySource,
    ItemCategoryCache,
    PurchaseNature,
    UserCategoryOverride,
)
from app.models.connected_account import ConnectedAccount, ConnectedProvider, ConnectionStatus
from app.models.contract import Contract, ContractCorrection
from app.models.document import (
    Batch,
    Document,
    DocumentEvent,
    DocumentPage,
    DocumentStatus,
    MergeSignal,
    MergeState,
    MergeSuggestion,
    SourceChannel,
)
from app.models.document_password import DocumentPassword
from app.models.fx_rate import FxRate, FxSource
from app.models.invoice import Correction, Invoice, LineItem, Merchant
from app.models.llm_call import LLMCall, LLMCallStatus
from app.models.mail import LabelStatus, MailMessage, MailReviewSession, ReviewStatus
from app.models.notification import Notification
from app.models.payee import Payee, PayeeKind
from app.models.payment_link import LinkStatus, PaymentLink
from app.models.product import (
    MatchMethod,
    Product,
    ProductAlias,
    ProductUnit,
    RecurringProduct,
)
from app.models.reminder import ReminderSent
from app.models.statement import (
    Channel,
    Direction,
    ExcludedReason,
    MerchantAlias,
    MerchantCategory,
    MerchantRule,
    MerchantSource,
    PromptStatus,
    SpendStatus,
    Statement,
    StatementCorrection,
    Transaction,
    TransferKind,
    TransferPair,
    TransferPrompt,
    TxnType,
    TxnTypeSource,
)
from app.models.trip import Trip, TripItem, TripItemSource, TripRole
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
from app.models.upload_token import UploadToken
from app.models.user import User, UserRole, UserStatus
from app.models.warranty import Warranty, WarrantyKind, WarrantySource

__all__ = [
    "CARD_TYPES",
    "Account",
    "AccountStatus",
    "AccountType",
    "Activation",
    "Asset",
    "AssetPhoto",
    "AssetStatus",
    "AuditAction",
    "AuditLog",
    "Batch",
    "Category",
    "CategorySource",
    "Channel",
    "ConnectedAccount",
    "ConnectedProvider",
    "ConnectionStatus",
    "Contract",
    "ContractCorrection",
    "Correction",
    "Direction",
    "Document",
    "DocumentEvent",
    "DocumentPage",
    "DocumentPassword",
    "DocumentStatus",
    "ExcludedReason",
    "FxRate",
    "FxSource",
    "Invoice",
    "InvoiceType",
    "InvoiceTypeAlias",
    "InvoiceTypeVersion",
    "ItemCategoryCache",
    "LLMCall",
    "LLMCallStatus",
    "LabelStatus",
    "LineItem",
    "LinkStatus",
    "MailMessage",
    "MailReviewSession",
    "MatchMethod",
    "Merchant",
    "MerchantAlias",
    "MerchantCategory",
    "MerchantRule",
    "MerchantSource",
    "MergeSignal",
    "MergeState",
    "MergeSuggestion",
    "Notification",
    "Payee",
    "PayeeKind",
    "PaymentLink",
    "Product",
    "ProductAlias",
    "ProductUnit",
    "PromptStatus",
    "ProposalStatus",
    "PurchaseNature",
    "RecurringProduct",
    "ReminderSent",
    "ReviewStatus",
    "SourceChannel",
    "SpendStatus",
    "Statement",
    "StatementCorrection",
    "Transaction",
    "TransferKind",
    "TransferPair",
    "TransferPrompt",
    "Trip",
    "TripItem",
    "TripItemSource",
    "TripRole",
    "TxnType",
    "TxnTypeSource",
    "TypeFamily",
    "TypeOrigin",
    "TypeProposal",
    "TypeStatus",
    "UploadToken",
    "User",
    "UserCategoryOverride",
    "UserRole",
    "UserStatus",
    "Warranty",
    "WarrantyKind",
    "WarrantySource",
]
