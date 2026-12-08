from .base import AdapterResult, RouterAdapter


class SshAdapter(RouterAdapter):
    protocol = "ssh"

    async def connect(self) -> AdapterResult:
        try:
            import asyncssh  # noqa: F401
        except ImportError:
            return AdapterResult(False, reason="asyncssh is not installed")
        return AdapterResult(False, reason="SSH adapter requires an explicitly configured vendor command profile")

    async def get_device_info(self) -> AdapterResult: return await self._unsupported("get_device_info")
    async def get_interfaces(self) -> AdapterResult: return await self._unsupported("get_interfaces")
    async def get_traffic(self) -> AdapterResult: return await self._unsupported("get_traffic")
    async def get_connected_devices(self) -> AdapterResult: return await self._unsupported("get_connected_devices")
    async def get_system_info(self) -> AdapterResult: return await self._unsupported("get_system_info")
    async def get_capabilities(self) -> AdapterResult: return AdapterResult(True, {"system_info": True}, "Vendor command profile not configured")
