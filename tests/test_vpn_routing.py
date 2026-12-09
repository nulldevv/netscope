import asyncio
import json
import subprocess
from types import SimpleNamespace

import pytest

from backend.adapters import ping
from gateway import regions
from gateway.routing import routing_domains
from gateway.run import write_configs


VLESS = {"type": "vless", "tag": "vless"}


def test_split_routing_defaults_to_vpn_for_unmatched_domains(tmp_path):
    domains = routing_domains({"mode": "split", "direct_domains": [".RU", "пример.com", "Example.NET."]})
    assert domains.count("ru") == 1
    assert {"ru", "xn--p1ai", "xn--p1acf", "xn--e1afmkfd.com", "example.net"}.issubset(domains)
    assert not {"com", "fun", "io", "xn--fiqs8s"}.intersection(domains)

    _, _, path = write_configs(tmp_path, "192.168.31.56", "0123456789abcdef01234567", VLESS, domains, "eth1")
    config = json.loads(path.read_text())
    assert config["route"]["rules"][0]["action"] == "sniff"
    assert config["route"]["rules"][1] == {"protocol": "dns", "action": "hijack-dns"}
    assert config["route"]["rules"][2]["domain_suffix"] == list(domains)
    assert config["route"]["rules"][2]["outbound"] == "direct"
    assert config["route"]["final"] == "vless"
    assert config["outbounds"][-1] == {"type": "direct", "tag": "direct", "bind_interface": "eth1"}
    assert config["dns"]["rules"][0]["server"] == "system-dns"
    assert config["dns"]["final"] == "vpn-dns" and config["dns"]["servers"][-1]["detour"] == "vless"


@pytest.mark.parametrize("suffix", ["https://example.ru/", "*.example.ru", "host:80", "8.8.8.8", "bad name"])
def test_split_routing_rejects_non_domain_exceptions(suffix):
    with pytest.raises(ValueError):
        routing_domains({"mode": "split", "direct_domains": [suffix]})


def test_legacy_and_full_profiles_have_no_direct_suffixes(tmp_path):
    assert routing_domains(None) == routing_domains({"mode": "full"}) == ()
    _, _, path = write_configs(tmp_path, "192.168.31.56", "0123456789abcdef01234567", VLESS)
    config = json.loads(path.read_text())
    assert config["outbounds"] == [VLESS]
    assert "rules" not in config["route"] and config["route"]["final"] == "vless"


def test_windows_icmp_runs_without_a_console_window(monkeypatch):
    monkeypatch.setattr(ping.platform, "system", lambda: "Windows")
    monkeypatch.setattr(subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)

    def run(command, **options):
        assert command[:3] == ["ping", "-n", "1"]
        assert options["creationflags"] == subprocess.CREATE_NO_WINDOW
        return subprocess.CompletedProcess(command, 0, stdout=b"Reply from 127.0.0.1: time=1ms TTL=128")

    monkeypatch.setattr(subprocess, "run", run)
    result = asyncio.run(ping.IcmpAdapter("127.0.0.1").health_check())
    assert result.supported and result.data["latency_ms"] == 1


def test_region_switch_restores_original_profile_on_reconnect_failure(monkeypatch, tmp_path):
    outbound = {**VLESS, "server": "old.example", "server_port": 443,
                "uuid": "5783a3e7-e373-51cd-8642-c83782b807c5", "tls": {"enabled": True}}
    next_outbound = {**outbound, "server": "next.example"}
    profile = tmp_path / "netscope-vpn.json"
    saved = {"version": 1, "listen_ip": "192.168.31.56", "router_ip": "192.168.31.1",
             "password": "0123456789abcdef01234567", "vless": outbound, "routing": {"mode": "split"}}
    profile.write_text(json.dumps(saved))
    monkeypatch.setattr(regions, "ROOT", tmp_path)
    monkeypatch.setattr(regions, "os", SimpleNamespace(name="nt"))
    monkeypatch.setattr(regions, "load_regions",
                        lambda: (profile, "miwifi", "Ubuntu", {"fi": {"label": "Finland", "vless": next_outbound}}))
    monkeypatch.setattr(regions, "status", lambda *_: {"connected": True})
    monkeypatch.setattr(regions, "wsl_output", lambda *_: "")
    attempts = []

    def reconnect(*_):
        active = json.loads(profile.read_text())
        attempts.append(active)
        if active["vless"] == next_outbound:
            raise ValueError("Fixture router did not reconnect")

    monkeypatch.setattr(regions, "reconnect", reconnect)
    with pytest.raises(ValueError, match="Прежний регион восстановлен"):
        regions.switch_region("fi")
    assert attempts == [{**saved, "vless": next_outbound}, saved]
    assert json.loads(profile.read_text()) == saved


def test_region_catalog_recovers_labels_from_the_old_windows_import(monkeypatch, tmp_path):
    monkeypatch.setattr(regions, "CATALOG", tmp_path / "vpn-regions.json")
    profile = tmp_path / "netscope-vpn.json"
    monkeypatch.setattr(regions, "select_profile", lambda _: profile)
    monkeypatch.setattr(regions, "read_profile", lambda _: (None, None, None, VLESS))
    label = "Германия"
    catalog = {"profile": profile.name, "regions": {
        "de": {"label": label.encode("utf-8").decode("cp1251"), "vless": VLESS},
        "custom": {"label": "Praha · Чехия", "vless": {}},
        "uk": {"label": "United Kingdom", "vless": {}},
    }}
    regions.CATALOG.write_text(json.dumps(catalog, ensure_ascii=False), encoding="utf-8")

    assert regions.list_regions() == [
        ("de", label, True), ("custom", "Praha · Чехия", False), ("uk", "United Kingdom", False),
    ]
