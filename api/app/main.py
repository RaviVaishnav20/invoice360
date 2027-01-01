"""Invoice 360 API entry point."""

from fastapi import FastAPI, Request
from fastapi import status as http
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.accounts.router import router as accounts_router
from app.admin.router import router as admin_router
from app.assets.router import router as assets_router
from app.auth.router import router as auth_router
from app.categories.router import router as categories_router
from app.config import check
from app.contracts.router import router as contracts_router
from app.documents.batch_router import router as batches_router
from app.documents.router import router as documents_router
from app.documents.share_router import router as share_router
from app.events.router import router as events_router
from app.export.router import router as export_router
from app.flights.router import router as flights_router
from app.fx.router import router as fx_router
from app.google.mail_router import router as mail_router
from app.google.router import hide_callback_query_in_access_log
from app.google.router import router as google_router
from app.health import router as health_router
from app.insights.router import router as insights_router
from app.invoices.router import router as invoices_router
from app.loans.router import router as loans_router
from app.matching.router import router as payments_router
from app.notifications.router import router as notifications_router
from app.overview.router import router as overview_router
from app.passwords.router import router as passwords_router
from app.recurring.router import router as recurring_router
from app.registry.router import router as registry_router
from app.security_headers import SecurityHeaders
from app.statements.payees_router import router as payees_router
from app.statements.router import router as statements_router
from app.statements.txn_router import router as transactions_router
from app.trips.router import router as trips_router
from app.upload_tokens.router import router as upload_tokens_router


async def validation_error(_: Request, exc: Exception) -> JSONResponse:
    """FastAPI's 422, without the values that failed: a request can carry a card number pasted
    where only the last 4 digits belong, or a password, and an error must never repeat it."""
    if not isinstance(exc, RequestValidationError):  # registered for this type only
        raise exc
    errors = [{k: e[k] for k in ("type", "loc", "msg") if k in e} for e in exc.errors()]
    return JSONResponse({"detail": errors}, status_code=http.HTTP_422_UNPROCESSABLE_CONTENT)


def create_app() -> FastAPI:
    settings = check("api")  # Fail fast, naming any missing or invalid variable.
    # Docs and the schema only in development (L7): the web app passes /api/* through without a
    # session, so in production they would list every route to anyone.
    docs = settings.docs_enabled
    app = FastAPI(
        title="Invoice 360 API",
        version="0.1.0",
        docs_url="/docs" if docs else None,
        redoc_url="/redoc" if docs else None,
        openapi_url="/openapi.json" if docs else None,
    )
    app.add_exception_handler(RequestValidationError, validation_error)
    app.add_middleware(SecurityHeaders)
    hide_callback_query_in_access_log()
    app.include_router(health_router)
    app.include_router(auth_router)
    app.include_router(admin_router)
    app.include_router(registry_router)
    app.include_router(fx_router)
    app.include_router(categories_router)
    app.include_router(notifications_router)
    app.include_router(documents_router)
    app.include_router(batches_router)
    app.include_router(share_router)
    app.include_router(upload_tokens_router)
    app.include_router(invoices_router)
    app.include_router(payments_router)
    app.include_router(overview_router)
    app.include_router(recurring_router)
    app.include_router(contracts_router)
    app.include_router(trips_router)
    app.include_router(insights_router)
    app.include_router(export_router)
    app.include_router(assets_router)
    app.include_router(events_router)
    app.include_router(accounts_router)
    app.include_router(passwords_router)
    app.include_router(google_router)
    app.include_router(mail_router)
    app.include_router(statements_router)
    app.include_router(payees_router)
    app.include_router(transactions_router)
    app.include_router(loans_router)
    app.include_router(flights_router)
    return app


app = create_app()
