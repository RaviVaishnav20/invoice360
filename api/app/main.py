"""Invoice 360 API entry point."""

from fastapi import FastAPI

from app.admin.router import router as admin_router
from app.assets.router import router as assets_router
from app.auth.router import router as auth_router
from app.categories.router import router as categories_router
from app.config import get_settings
from app.contracts.router import router as contracts_router
from app.documents.batch_router import router as batches_router
from app.documents.router import router as documents_router
from app.documents.share_router import router as share_router
from app.events.router import router as events_router
from app.fx.router import router as fx_router
from app.health import router as health_router
from app.insights.router import router as insights_router
from app.invoices.router import router as invoices_router
from app.notifications.router import router as notifications_router
from app.overview.router import router as overview_router
from app.recurring.router import router as recurring_router
from app.registry.router import router as registry_router
from app.trips.router import router as trips_router
from app.upload_tokens.router import router as upload_tokens_router


def create_app() -> FastAPI:
    get_settings()  # Fail fast, naming any missing or invalid variable.
    app = FastAPI(title="Invoice 360 API", version="0.1.0")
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
    app.include_router(overview_router)
    app.include_router(recurring_router)
    app.include_router(contracts_router)
    app.include_router(trips_router)
    app.include_router(insights_router)
    app.include_router(assets_router)
    app.include_router(events_router)
    return app


app = create_app()
