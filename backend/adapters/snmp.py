from .base import AdapterResult, RouterAdapter


class SnmpAdapter(RouterAdapter):
    protocol = "snmp"

    async def connect(self) -> AdapterResult:
        return AdapterResult(False, reason="SNMP polling is not implemented in this build")

    async def get_device_info(self) -> AdapterResult:
        return await self._unsupported("get_device_info")

    async def get_interfaces(self) -> AdapterResult:
        return await self._unsupported("get_interfaces")

    async def get_traffic(self) -> AdapterResult:
        return await self._unsupported("get_traffic")

    async def get_connected_devices(self) -> AdapterResult:
        return await self._unsupported("get_connected_devices")

    async def get_system_info(self) -> AdapterResult:
        return await self._unsupported("get_system_info")

    async def get_capabilities(self) -> AdapterResult:
        return await self._unsupported("get_capabilities")
