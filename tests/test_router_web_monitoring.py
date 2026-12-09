import asyncio
import base64
import hashlib
import json
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from backend.adapters.manager import AdapterManager
from backend.api.routes import dashboard
from backend.collectors.router_web import RouterWebCollector
from backend.database import Base
from backend.models.entities import NetworkDevice, NetworkInterface, Router, RouterCredentials, TrafficMetric
from backend.security.crypto import encrypt_secret


HOST = "192.168.50.1"
MAC = "02:00:00:00:00:01"
PASSWORD = "local-test-password"


@pytest.fixture(params=("asus", "keenetic"))
def web_router(request, monkeypatch):
    protocol = request.param
    state = {"logins": 0, "clients": True, "rx": 10000, "requests": []}
    real_client = httpx.AsyncClient

    def respond(request):
        state["requests"].append((request.method, request.url.path))
        assert request.url.port == 8443
        assert request.url.scheme == "https"
        if protocol == "asus":
            if request.url.path == "/login.cgi":
                state["logins"] += 1
                authorization = parse_qs(request.content.decode())["login_authorization"][0]
                assert base64.b64decode(authorization).decode() == f"admin:{PASSWORD}"
                return httpx.Response(200, json={"asus_token": "local-asus-token"})
            assert request.url.path == "/appGet.cgi" and request.method == "POST"
            assert request.headers["cookie"] == "asus_token=local-asus-token"
            hook = parse_qs(request.content.decode())["hook"][0]
            if hook == "wanlink()":
                return httpx.Response(200, text="function wanlink_status() { return 1; }")
            hooks = {
                "nvram_get(productid)": {"productid": "RT-AX58U"},
                "nvram_get(firmver);nvram_get(buildno)": {"firmver": "3.0.0.4", "buildno": "388"},
                "uptime()": {"uptime": "Thu Dec 10 10:00:00 2026 (3600 secs since boot)"},
                "netdev(appobj)": {"netdev": {"INTERNET_rx": hex(state["rx"]), "INTERNET_tx": "0x64", "BRIDGE_rx": "0x20"}},
                "get_clientlist()": {"get_clientlist": {MAC: {
                    "isOnline": "1", "nickName": "Phone", "ip": "192.168.50.25",
                }} if state["clients"] else {}},
            }
            return httpx.Response(200, json=hooks[hook])

        if request.url.path == "/auth":
            if request.method == "GET":
                return httpx.Response(401, headers={"X-NDM-Realm": "Keenetic", "X-NDM-Challenge": "test-nonce",
                                                    "Set-Cookie": "ndm-session=local-rci-token; Path=/"})
            state["logins"] += 1
            digest = hashlib.md5(f"admin:Keenetic:{PASSWORD}".encode(), usedforsecurity=False).hexdigest()
            assert json.loads(request.content) == {"login": "admin", "password": hashlib.sha256(("test-nonce" + digest).encode()).hexdigest()}
            assert request.headers["cookie"] == "ndm-session=local-rci-token"
            return httpx.Response(200, json={})

        assert request.headers["cookie"] == "ndm-session=local-rci-token"
        if request.url.path == "/rci/":
            assert request.method == "POST"
            names = [cmd["show"]["interface"]["stat"]["name"] for cmd in json.loads(request.content)]
            assert names == ["PPPoE0", "Bridge0"]
            return httpx.Response(200, json=[
                {"show": {"interface": {"stat": {"rxbytes": state["rx"], "txbytes": 100}}}},
                {"show": {"interface": {"stat": {"rxbytes": 20, "txbytes": 100}}}},
            ])
        assert request.method == "GET"
        paths = {
            "/rci/show/version": {"model": "Ultra (KN-1811)", "title": "5.1.3"},
            "/rci/show/system": {"uptime": 3600},
            "/rci/show/internet/status": {"gateway": {"interface": "PPPoE0"}},
            "/rci/show/interface": {"PPPoE0": {"id": "PPPoE0", "name": "ISP", "connected": "yes"},
                                    "Bridge0": {"id": "Bridge0", "name": "Home", "link": "up"}},
            "/rci/show/ip/hotspot": {"host": [{"mac": MAC, "link": "up", "name": "Phone", "ip": "192.168.50.25"}]
                                     if state["clients"] else []},
        }
        return httpx.Response(200, json=paths[request.url.path])

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False and kwargs["verify"] is not False
        return real_client(**kwargs, transport=httpx.MockTransport(respond))

    monkeypatch.setattr(httpx, "AsyncClient", client)
    return protocol, state


def test_router_web_probe_and_monitoring(web_router):
    protocol, state = web_router
    manager = AdapterManager()
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    options = {"web_scheme": "https", "web_port": 8443}

    async def collect(db, router):
        probe = (await manager.probe(HOST, {"secret": PASSWORD, **options}, protocol))[protocol]
        assert probe["supported"] and probe["capabilities"]["traffic"]
        assert PASSWORD not in json.dumps(probe)
        collector = RouterWebCollector(manager)
        try:
            assert await collector.collect(db, router)
            db.commit()
            assert router.capabilities["web_clients"] == 1
            state["clients"] = False
            state["rx"] += 200
            assert await collector.collect(db, router)
            db.commit()
        finally:
            await collector.discard(router.id)

    with Session(engine) as db:
        router = Router(name="Normal entry point", host=HOST, protocol=protocol, web_options=options,
                        credentials=RouterCredentials(secret_encrypted=encrypt_secret(PASSWORD)))
        db.add(router)
        db.commit()
        asyncio.run(collect(db, router))
        assert router.model and router.capabilities["web_firmware"]
        assert router.capabilities["web_wan_status"] == "Connected"
        assert router.capabilities["web_uptime_seconds"] == 3600 and router.capabilities["web_clients"] == 0
        device = db.scalar(select(NetworkDevice))
        assert device.mac_address == MAC and device.source == protocol and not device.online
        rows = db.scalars(select(NetworkInterface)).all()
        assert {row.interface_sample["series"] for row in rows} == {"WAN", "LAN"}
        samples = db.scalars(select(TrafficMetric).where(TrafficMetric.interface_name == "WAN").order_by(TrafficMetric.id)).all()
        assert [sample.total_download_bytes for sample in samples] == [0, 200]
        metrics = dashboard(router_id=router.id, db=db)["metrics"]
        assert metrics["connected_devices"] == 0 and metrics["total_download_bytes"] == 200
        assert metrics["wan_status"] == "Connected" and metrics["uptime_seconds"] == 3600
    assert state["logins"] == 2
    engine.dispose()
