from .asus import AsusAdapter
from .base import RouterAdapter
from .http import HttpApiAdapter
from .keenetic import KeeneticAdapter
from .local import ArpAdapter, DhcpAdapter, UpnpAdapter
from .openwrt import OpenWrtAdapter
from .ping import IcmpAdapter
from .snmp import SnmpAdapter
from .ssh import SshAdapter
from .xiaomi import XiaomiMiWiFiAdapter


WEB_PROBES = {"asus", "keenetic"}


class AdapterManager:
    registry = {
        "snmp": SnmpAdapter, "ssh": SshAdapter, "http": HttpApiAdapter, "icmp": IcmpAdapter,
        "arp": ArpAdapter, "dhcp": DhcpAdapter, "upnp": UpnpAdapter, "xiaomi": XiaomiMiWiFiAdapter,
        "openwrt": OpenWrtAdapter,
        "asus": AsusAdapter, "keenetic": KeeneticAdapter,
    }

    def create(self, protocol: str, host: str, credentials: dict | None = None) -> RouterAdapter:
        adapter_cls = self.registry.get(protocol)
        if not adapter_cls:
            raise ValueError(f"Unsupported protocol: {protocol}")
        return adapter_cls(host, credentials)

    def available(self) -> list[str]:
        return sorted(self.registry)

    async def probe(self, host: str, credentials: dict | None = None, selected: str = "auto") -> dict[str, dict]:
        results = {}
        protocols = [name for name in self.available() if name not in WEB_PROBES | {"openwrt"}] if selected == "auto" else [selected]
        for protocol in protocols:
            adapter = self.create(protocol, host, credentials)
            try:
                result = await adapter.connect()
                results[protocol] = {"supported": result.supported, "reason": result.reason}
                if protocol == "xiaomi":
                    results[protocol]["device"] = result.data
                    if result.supported:
                        results[protocol]["capabilities"] = (await adapter.get_capabilities()).data
                if protocol in WEB_PROBES and result.supported:
                    results[protocol]["device"] = result.data
                    results[protocol]["capabilities"] = (await adapter.get_capabilities()).data
                if protocol in ("snmp", "openwrt") and result.supported:
                    results[protocol]["device"] = result.data
                    results[protocol]["capabilities"] = (await adapter.get_capabilities()).data
                    interfaces = await adapter.get_interfaces()
                    results[protocol]["interfaces"] = [
                        {key: row[key] for key in ("index", "name", "description", "status", "speed_bps")}
                        for row in interfaces.data or []
                    ]
                    results[protocol]["reason"] = interfaces.reason
            except Exception as exc:
                results[protocol] = {"supported": False, "reason": f"Probe failed: {exc.__class__.__name__}"}
            finally:
                await adapter.disconnect()
        return results
