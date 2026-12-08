from .base import AdapterResult, RouterAdapter


class LocalNetworkAdapter(RouterAdapter):
    protocol = "local"

    async def connect(self) -> AdapterResult:
        return AdapterResult(False, reason=f"{self.protocol.upper()} collection requires an explicit local-network permission and collector profile")

    async def get_device_info(self) -> AdapterResult: return await self._unsupported("get_device_info")
    async def get_interfaces(self) -> AdapterResult: return await self._unsupported("get_interfaces")
    async def get_traffic(self) -> AdapterResult: return await self._unsupported("get_traffic")
    async def get_connected_devices(self) -> AdapterResult: return await self._unsupported("get_connected_devices")
    async def get_system_info(self) -> AdapterResult: return await self._unsupported("get_system_info")
    async def get_capabilities(self) -> AdapterResult: return AdapterResult(True, {"connected_devices": False}, "Collector profile not configured")


class ArpAdapter(LocalNetworkAdapter): protocol = "arp"
class DhcpAdapter(LocalNetworkAdapter): protocol = "dhcp"
class UpnpAdapter(LocalNetworkAdapter): protocol = "upnp"
