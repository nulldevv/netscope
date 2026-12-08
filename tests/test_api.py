import os

os.environ["DATABASE_URL"] = "sqlite:///./data/test.db"

from fastapi.testclient import TestClient

from backend.main import app


def test_system_endpoint():
    with TestClient(app) as client:
        response = client.get("/api/system")
        assert response.status_code == 200
        assert response.json()["name"] == "NetScope"


def test_router_requires_auth():
    with TestClient(app) as client:
        assert client.get("/api/routers").status_code == 401


def test_create_router_rejects_public_ip():
    with TestClient(app) as client:
        response = client.post("/api/routers", headers={"Authorization": "Bearer netscope-local-token"}, json={"name": "public", "host": "8.8.8.8"})
        assert response.status_code == 422
