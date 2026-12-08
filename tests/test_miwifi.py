import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.adapters import xiaomi
from backend.collectors.miwifi import MiWiFiCollector, store_wan
from backend.database import Base, get_db
from backend.main import app
from backend.models.entities import DeviceTrafficMetric, LatencyMetric, NetworkDevice, Router, TrafficMetric


@pytest.fixture
def database():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        yield db
    engine.dispose()


@pytest.mark.parametrize("mode", [0, 1])
def test_password_only_login_and_monitoring(monkeypatch, database, mode):
    requests = []
    counter = 9000

    def router_response(request):
        requests.append(request)
        route = request.url.path.removeprefix("/cgi-bin/luci/")
        if route == "api/xqsystem/init_info":
            return httpx.Response(200, json={"code": 0, "model": "xiaomi.router.r4acv2",
                                             "hardware": "R4ACv2", "newEncryptMode": mode})
        if route == "web":
            return httpx.Response(200, text="var deviceId = 'device'; var keys = {key: 'challenge'};")
        if route == "api/xqsystem/login":
            form = parse_qs(request.content.decode())
            assert form["username"] == ["admin"]
            nonce = form["nonce"][0]
            digest = hashlib.sha1 if mode == 0 else hashlib.sha256
            secret_digest = digest(b"sample-passwordchallenge").hexdigest()
            assert form["password"] == [digest((nonce + secret_digest).encode()).hexdigest()]
            return httpx.Response(200, json={"code": 0, "token": "a" * 32})
        if route.endswith("/api/misystem/status"):
            return httpx.Response(200, json={
                "code": 0, "wan": {"download": str(counter)}, "upTime": "100.8",
                "dev": [{"mac": "00:12:34:56:78:AB", "download": str(counter // 2), "downspeed": "125"}],
            })
        if route.endswith("/api/misystem/devicelist"):
            return httpx.Response(200, json={"code": 0, "list": [
                {"mac": "00:12:34:56:78:ab", "name": "Laptop", "online": 1, "ip": [{"ip": "192.168.31.12"}]},
                {"mac": "00:12:34:56:78:cd", "name": "Phone", "online": 1, "statistics": {"downspeed": "50", "upspeed": "0"}},
            ]})
        if route.endswith("/api/xqnetwork/pppoe_status"):
            return httpx.Response(200, json={"code": 0, "status": 2})
        if route.endswith("/api/xqsystem/information"):
            return httpx.Response(200, json={"code": 0, "wan": {"status": 0}, "lan": {"status": 1}})
        raise AssertionError(f"Unexpected request path: {route}")

    def mock_client(**kwargs):
        assert kwargs["follow_redirects"] is False
        assert kwargs["trust_env"] is False
        return httpx.AsyncClient(**kwargs, transport=httpx.MockTransport(router_response))

    monkeypatch.setattr(xiaomi, "httpx", SimpleNamespace(AsyncClient=mock_client, HTTPError=httpx.HTTPError))
    headers = {"Authorization": "Bearer netscope-local-token"}
    app.dependency_overrides[get_db] = lambda: database
    try:
        client = TestClient(app)
        added = client.post("/api/routers", headers=headers, json={"name": "Mi", "host": "192.168.31.1"})
        assert added.status_code == 201
        router_id = added.json()["id"]
        updated = client.patch(f"/api/routers/{router_id}/connection", headers=headers,
                               json={"protocol": "xiaomi", "secret": "sample-password"})
        assert updated.status_code == 200
        assert "sample-password" not in updated.text
        tested = client.post(f"/api/routers/{router_id}/test", headers=headers)
        assert tested.status_code == 200
        assert tested.json()["protocols"]["xiaomi"]["capabilities"]["traffic"]
        router = database.get(Router, router_id)
        assert router.credentials.secret_encrypted != "sample-password"

        async def collect_twice():
            nonlocal counter
            collector = MiWiFiCollector()
            try:
                assert await collector.collect(database, router)
                database.commit()
                counter += 1000
                assert await collector.collect(database, router)
                database.commit()
            finally:
                await collector.discard(router_id)

        asyncio.run(collect_twice())
        snapshot = client.get("/api/dashboard", headers=headers).json()["metrics"]
        assert snapshot["total_download_bytes"] == 10000
        assert snapshot["download_bps"] > 0
        assert snapshot["upload_bps"] is None
        assert snapshot["connected_devices"] == 2
        assert snapshot["uptime_seconds"] == 100
        assert snapshot["wan_status"] == "Connected"
        assert snapshot["lan_status"] == "Enabled"
        device = database.scalar(select(NetworkDevice).where(NetworkDevice.name == "Laptop"))
        assert device.ip_address == "192.168.31.12"
        response = client.get("/api/telemetry", headers=headers, params={
            "router_id": router_id, "device_id": device.id, "window": "1",
        })
        assert response.status_code == 200
        telemetry = response.json()
        assert telemetry["wan"]["download_bytes"] == 1000
        summaries = {row["device_id"]: row for row in telemetry["devices"]}
        assert summaries[device.id]["download_bytes"] == 500
        assert summaries[device.id]["download_bps"] == 1000
        assert summaries[device.id]["upload_bytes"] is None
        phone = database.scalar(select(NetworkDevice).where(NetworkDevice.name == "Phone"))
        assert summaries[phone.id]["download_bytes"] is None
        assert summaries[phone.id]["download_bps"] == 400
        assert summaries[phone.id]["upload_bps"] == 0
        assert len(telemetry["device_points"]) == 2
        assert sum(request.method == "POST" for request in requests) == 2
    finally:
        app.dependency_overrides.pop(get_db)


def test_wan_counter_reset_keeps_rate_unavailable(database):
    now = datetime.now(timezone.utc)
    assert store_wan(database, 1, {"download": "9000"}, now)
    database.commit()
    assert store_wan(database, 1, {"download": "200", "upload": "4"}, now + timedelta(seconds=30))
    database.commit()
    first, second = database.scalars(select(TrafficMetric).order_by(TrafficMetric.id)).all()
    assert first.download_bps is None
    assert second.download_bps is None
    assert second.upload_bps is None
    assert second.total_download_bytes == 200


def test_telemetry_windows_and_device_isolation(database):
    now = datetime.now(timezone.utc)
    router = Router(name="Mi", host="192.168.31.1")
    other = Router(name="Other", host="192.168.31.2")
    database.add_all([router, other])
    database.flush()
    device = NetworkDevice(router_id=router.id)
    other_device = NetworkDevice(router_id=other.id)
    database.add_all([device, other_device])
    database.flush()
    for index, offset in enumerate([45, 20, 10, 4, 0.5, 0.1]):
        stamp = now - timedelta(minutes=offset)
        database.add_all([
            TrafficMetric(router_id=router.id, interface_name="WAN", recorded_at=stamp,
                          total_download_bytes=index * 1000),
            DeviceTrafficMetric(device_id=device.id, recorded_at=stamp,
                                total_download_bytes=index * 100, download_bps=12),
            DeviceTrafficMetric(device_id=other_device.id, recorded_at=stamp, total_download_bytes=100),
            LatencyMetric(router_id=router.id, recorded_at=stamp, latency_ms=4),
        ])
    database.commit()
    app.dependency_overrides[get_db] = lambda: database
    try:
        client = TestClient(app)
        headers = {"Authorization": "Bearer netscope-local-token"}
        params = {"router_id": router.id, "device_id": device.id, "include_latency": True}
        for window, samples in [("all", 6), ("30", 5), ("15", 4), ("5", 3), ("1", 2)]:
            response = client.get("/api/telemetry", headers=headers, params={**params, "window": window})
            assert response.status_code == 200
            data = response.json()
            assert len(data["wan_points"]) == len(data["latency"]) == len(data["device_points"]) == samples
            assert data["wan"]["download_bytes"] == (samples - 1) * 1000
            assert len(data["devices"]) == 1
            assert data["devices"][0]["download_bytes"] == (samples - 1) * 100
        assert client.get("/api/telemetry", headers=headers,
                          params={**params, "device_id": other_device.id}).status_code == 404
    finally:
        app.dependency_overrides.pop(get_db)
