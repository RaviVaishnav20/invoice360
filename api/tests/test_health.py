"""/health against the real database and Redis (run inside the compose stack)."""

from fastapi.testclient import TestClient

from app import health
from app.main import app

client = TestClient(app)


def test_health_all_ok_with_services_up() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"api": "ok", "db": "ok", "redis": "ok"}


def test_health_reports_db_error(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    monkeypatch.setattr(health, "check_db", lambda: "error")
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["db"] == "error"
    assert response.json()["api"] == "ok"
