"""Invoice 360 API entry point."""

from fastapi import FastAPI

from app.health import router as health_router


def create_app() -> FastAPI:
    app = FastAPI(title="Invoice 360 API", version="0.1.0")
    app.include_router(health_router)
    return app


app = create_app()
