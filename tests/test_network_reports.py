import asyncio
import csv
import io
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.adapters import ping
from backend.collectors.miwifi import store_devices
from backend.database import Base, get_db
from backend.main import app
from backend.models.entities import ConnectivityIncident, DeviceTrafficMetric, NetworkDevice, NetworkEvent, Router, TrafficMetric
from backend.services.incidents import IncidentTracker


AUTH = {"Authorization": "Bearer netscope-local-token"}


@pytest.fixture
def reporting_db():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        app.dependency_overrides[get_db] = lambda: db
        try:
            yield db
        finally:
            app.dependency_overrides.pop(get_db)
    engine.dispose()


def test_outage_confirmation_restoration_and_read_status(reporting_db):
    db = reporting_db
    now = datetime.now(timezone.utc)
    router = Router(name="Example", host="192.0.2.1")
    db.add(router)
    db.commit()
    tracker = IncidentTracker()
    tracker.observe(db, "wan", False, now, router)
    tracker.observe(db, "wan", None, now + timedelta(seconds=10), router)
    started = now + timedelta(seconds=20)
    tracker.observe(db, "wan", False, started, router)
    assert db.scalar(select(ConnectivityIncident)) is None
    tracker.observe(db, "wan", False, started + timedelta(seconds=30), router)
    db.commit()
    tracker = IncidentTracker()
    tracker.observe(db, "wan", False, started + timedelta(seconds=60), router)
    tracker.observe(db, "wan", True, started + timedelta(seconds=90), router)
    db.commit()
    client = TestClient(app)
    assert client.get("/api/notifications").status_code == 401
    journal = client.get("/api/incidents?status=closed", headers=AUTH).json()
    assert len(journal["items"]) == 1
    assert datetime.fromisoformat(journal["items"][0]["started_at"]) == started
    assert journal["items"][0]["duration_seconds"] == 90
    assert journal["items"][0]["ended_reason"] == "recovered"
    alerts = client.get("/api/notifications?unread_only=true", headers=AUTH).json()
    assert alerts["unread"] == 2
    assert [item["event_type"] for item in alerts["items"]] == ["outage_recovered", "outage_started"]
    event_id = alerts["items"][0]["id"]
    assert client.patch(f"/api/notifications/{event_id}/read", headers=AUTH).json()["acknowledged"]
    assert client.get("/api/notifications?limit=1", headers=AUTH).json()["unread"] == 1
    assert len(db.scalars(select(NetworkEvent)).all()) == 2


def test_traffic_usage_periods_csv_reset_and_missing_counters(reporting_db):
    db = reporting_db
    router = Router(name="Example", host="192.0.2.1")
    db.add(router)
    db.flush()
    device = NetworkDevice(router_id=router.id, name="=unsafe", ip_address="192.0.2.2")
    db.add(device)
    db.flush()
    now = datetime.now(timezone.utc)
    points = [(27, 20), (8, 100), (5, 140), (0.4, 160), (0.2, 10), (0.1, 40)]
    for offset, counter in points:
        stamp = now - timedelta(days=offset)
        db.add(TrafficMetric(router_id=router.id, interface_name="WAN", recorded_at=stamp, total_download_bytes=counter))
        db.add(DeviceTrafficMetric(device_id=device.id, recorded_at=stamp, total_upload_bytes=counter * 2))
    db.commit()
    client = TestClient(app)
    for period, expected in (("day", 30), ("week", 50), ("month", 170)):
        result = client.get("/api/usage", headers=AUTH, params={"router_id": router.id, "period": period}).json()
        assert result["wan"] == {"download_bytes": expected, "upload_bytes": None}
        assert result["devices"][0]["upload_bytes"] == expected * 2
    response = client.get("/api/usage.csv", headers=AUTH, params={"router_id": router.id})
    assert response.status_code == 200
    rows = list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")), delimiter=";"))
    assert rows[1][4:6] == ["30", ""]
    assert rows[2][1] == "'=unsafe"
    assert rows[2][4:6] == ["", "60"]


def test_windows_ping_unreachable_is_not_a_success(monkeypatch):
    def unreachable(*args, **kwargs):
        return subprocess.CompletedProcess("ping", 0, stdout=b"Reply from 192.0.2.1: Destination host unreachable.")

    monkeypatch.setattr(ping.platform, "system", lambda: "Windows")
    monkeypatch.setattr(ping.subprocess, "run", unreachable)
    result = asyncio.run(ping.IcmpAdapter("192.0.2.2").health_check())
    assert not result.supported
    assert result.data["packet_loss"] == 100


def test_new_devices_notify_after_baseline(reporting_db):
    db = reporting_db
    router = Router(name="Example", host="192.0.2.1")
    db.add(router)
    db.commit()
    now = datetime.now(timezone.utc)
    known = {"mac": "02:00:00:00:00:01", "online": 1}
    newcomer = {"mac": "02:00:00:00:00:02", "online": 1, "name": "Laptop"}
    store_devices(db, router, [known], now)
    db.commit()
    assert db.scalar(select(NetworkEvent)) is None
    for index in (1, 2):
        store_devices(db, router, [known, newcomer], now + timedelta(seconds=index))
        db.commit()
    alerts = db.scalars(select(NetworkEvent)).all()
    assert [event.event_type for event in alerts] == ["device_joined"]
    assert alerts[0].message.endswith("Laptop")
