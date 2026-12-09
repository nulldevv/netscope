import asyncio

import pytest

from gateway.miwifi import MiWiFiVpn
from gateway.openwrt import export_setup


HOST = "192.168.31.56"
GATEWAY = "12:34:56:78:9A:BC"
PHONE = "12:34:56:78:9A:BD"
PASSWORD = "0123456789abcdef01234567"


class FakeMiWiFi(MiWiFiVpn):
    def __init__(self, profile=None, switch=0, mode=1, devices=None, status=3):
        self.profiles = [profile] if profile else []
        self.current = profile["id"] if profile else None
        self.status = status
        self.connected = True
        self.smart = {"switch": switch, "mode": mode, "mlist": devices or []}
        self.changes = []

    async def call(self, endpoint, method="GET", **kwargs):
        if endpoint == "xqsystem/vpn":
            return {"list": self.profiles, "current": {"id": self.current}}
        if endpoint == "xqsystem/vpn_status":
            return {"status": self.status}
        if endpoint == "misystem/smartvpn_info":
            return {"info": self.smart}
        self.changes.append(endpoint)
        if endpoint == "xqsystem/set_vpn":
            self.profiles = [{"id": "profile-1", **kwargs["data"]}]
        elif endpoint == "xqsystem/vpn_switch":
            self.current = kwargs["params"]["id"]
            self.status = 0 if kwargs["params"]["conn"] else 3
        elif endpoint == "misystem/smartvpn_switch":
            self.smart.update(switch=kwargs["params"]["enable"], mode=kwargs["params"]["mode"])
        elif endpoint == "misystem/smartvpn_mac":
            self.smart["mlist"].extend(kwargs["data"]["macs"].split(","))
        return {"code": 0}


def test_miwifi_creates_profile_then_connects_and_reuses_it():
    router = FakeMiWiFi()
    assert asyncio.run(router.configure(HOST, PASSWORD, GATEWAY, {PHONE})) == "profile-1"
    assert router.changes == ["xqsystem/set_vpn", "misystem/smartvpn_switch", "misystem/smartvpn_mac", "xqsystem/vpn_switch"]
    assert router.smart["mlist"] == [PHONE]
    router.changes.clear()
    assert asyncio.run(router.configure(HOST, PASSWORD, GATEWAY, set())) == "profile-1"
    assert asyncio.run(router.vpn_connected("profile-1"))
    assert not router.changes


def test_miwifi_does_not_switch_another_active_profile():
    router = FakeMiWiFi(profile={"id": "another", "oname": "Another VPN"}, status=0)
    with pytest.raises(ValueError, match="другой VPN"):
        asyncio.run(router.configure(HOST, PASSWORD, GATEWAY, {PHONE}))
    assert not router.changes


def test_miwifi_rejects_the_gateways_mac():
    router = FakeMiWiFi(switch=1, mode=2, devices=[GATEWAY])
    with pytest.raises(ValueError, match="ПК|компьютера"):
        asyncio.run(router.configure(HOST, PASSWORD, GATEWAY, {PHONE}))
    assert not router.changes


def test_openwrt_export_uses_a_separate_route_table_and_scopes_clients(tmp_path):
    path = tmp_path / "netscope-openwrt.sh"
    export_setup(path, HOST, PASSWORD, ["192.168.31.42"])
    config = path.read_text(encoding="utf-8")
    assert "network.netscope_l2tp.defaultroute='0'" in config
    assert "network.netscope_via_192_168_31_42.src='192.168.31.42/32'" in config
    assert "network.netscope_via_192_168_31_42.lookup='64201'" in config
    assert "network.netscope_stop_192_168_31_42.action='prohibit'" in config
    assert "firewall.netscope_l2tp.masq='1'" in config
