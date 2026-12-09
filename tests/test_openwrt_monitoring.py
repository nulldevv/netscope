import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.adapters import openwrt
from backend.adapters.manager import AdapterManager
from backend.collectors import openwrt as collector
from backend.database import Base
from backend.models.entities import NetworkInterface, Router, RouterCredentials, TrafficMetric
from backend.security.crypto import encrypt_secret
from backend.services.telemetry import traffic_summaries


@pytest.fixture
def rpc(monkeypatch):
    state = {"requests": [], "rx": 1000, "uptime": 300, "device": "pppoe-wan", "allow_stats": True}
    real_client = httpx.AsyncClient

    def respond(request):
        assert str(request.url) == "https://192.168.1.1/ubus"
        body = json.loads(request.content)
        token, service, method, args = body["params"]
        operation = service, method
        state["requests"].append(operation)
        if operation == ("session", "login"):
            assert token == "0" * 32 and args["username"] == "netscope"
            assert args["password"] == "temporary-test-pass"
        else:
            assert token == "f" * 32
        responses = {
            ("session", "login"): {"ubus_rpc_session": "f" * 32},
            ("system", "board"): {"model": "Virtual test board", "release": {"distribution": "OpenWrt", "version": "24.10"}},
            ("system", "info"): {"uptime": 3600},
            ("network.interface", "dump"): {"interface": [
                {"interface": "uplink", "up": True, "device": "eth0.2", "l3_device": state["device"], "uptime": state["uptime"]},
                {"interface": "lan", "up": True, "l3_device": "br-lan", "uptime": 3600},
            ]},
            ("network.device", "status"): {state["device"]: {"statistics": {"rx_bytes": state["rx"], "tx_bytes": 15}}},
        }
        result = [6] if operation == ("network.device", "status") and not state["allow_stats"] else [0, responses[operation]]
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": result})

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False and kwargs["verify"] is not False
        return real_client(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return state


def test_openwrt_probe_reports_separate_link_and_counter_permissions(rpc):
    rpc["allow_stats"] = False
    result = asyncio.run(AdapterManager().probe("192.168.1.1", {
        "username": "netscope", "secret": "temporary-test-pass",
    }, "openwrt"))["openwrt"]
    assert result["supported"] and result["device"]["firmware"] == "24.10"
    assert result["capabilities"] == {"system_info": True, "interfaces": True, "traffic": False}
    assert result["interfaces"][0]["name"] == "uplink"
    assert "network.device.status" in result["reason"]
    assert "temporary-test-pass" not in json.dumps(result)


def test_openwrt_storage_uses_l3_counters_and_skips_device_switch(rpc, monkeypatch):
    db_engine = create_engine("sqlite://")
    Base.metadata.create_all(db_engine)
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    times = iter(start + timedelta(seconds=10 * i) for i in range(3))

    class Clock:
        @staticmethod
        def now(zone):
            return next(times)

    monkeypatch.setattr(collector, "datetime", Clock)
    with Session(db_engine) as db:
        router = Router(name="Router", host="192.168.1.1", protocol="openwrt", openwrt_options={"openwrt_wan": "uplink"},
                        credentials=RouterCredentials(username="netscope", secret_encrypted=encrypt_secret("temporary-test-pass")))
        db.add(router)
        db.commit()
        for device, count in (("pppoe-wan", 1000), ("pppoe-wan", 1200), ("wwan0", 3500)):
            rpc.update(device=device, rx=count)
            assert asyncio.run(collector.collect_openwrt(db, router))
            db.commit()
        assert router.capabilities["openwrt_uptime_seconds"] == 3600
        assert router.capabilities["openwrt_wan_status"] == "Connected"
        assert router.capabilities["openwrt_lan_status"] == "Connected"
        row = db.scalar(select(NetworkInterface).where(NetworkInterface.name == "uplink"))
        assert row.description == "wwan0"
        samples = db.scalars(select(TrafficMetric).order_by(TrafficMetric.id)).all()
        assert [point.download_bps for point in samples] == [None, 160, None]
        assert traffic_summaries(db, router.id, None)[0]["download_bytes"] == 200
    db_engine.dispose()


def test_openwrt_rejects_public_addresses_before_request(rpc):
    result = asyncio.run(openwrt.OpenWrtAdapter("8.8.8.8", {"username": "netscope", "secret": "placeholder"}).connect())
    assert not result.supported
    assert not rpc["requests"]
