import asyncio
import platform
import re
import subprocess

from .base import AdapterResult, RouterAdapter


class IcmpAdapter(RouterAdapter):
    protocol = "icmp"

    async def connect(self) -> AdapterResult:
        result = await self.health_check()
        self.connected = result.supported
        return result

    async def health_check(self) -> AdapterResult:
        windows = platform.system() == "Windows"
        command = ["ping", "-n" if windows else "-c", "1", "-w" if windows else "-W", "1000" if windows else "1", self.host]
        creationflags = subprocess.CREATE_NO_WINDOW if windows else 0
        try:
            proc = await asyncio.to_thread(
                subprocess.run, command, capture_output=True, timeout=3, check=False, creationflags=creationflags,
            )
        except (OSError, subprocess.TimeoutExpired):
            return AdapterResult(False, reason="Could not run the local ping command")
        if proc.returncode not in (0, 1):
            return AdapterResult(False, reason="The local ping command failed")
        output = proc.stdout.decode("cp866" if windows else "utf-8", errors="replace")
        timing = re.search(r"(?:time|время)\s*[=<]\s*(\d+(?:[.,]\d+)?)", output, re.I)
        if proc.returncode == 1 or (windows and not timing and not re.search(r"\bTTL=\d+", output, re.I)):
            return AdapterResult(False, {"latency_ms": None, "packet_loss": 100}, "Host did not respond to ICMP")
        latency = float(timing[1].replace(",", ".")) if timing else None
        return AdapterResult(True, {"latency_ms": latency, "packet_loss": 0})

    async def get_device_info(self) -> AdapterResult: return await self._unsupported("get_device_info")
    async def get_interfaces(self) -> AdapterResult: return await self._unsupported("get_interfaces")
    async def get_traffic(self) -> AdapterResult: return await self._unsupported("get_traffic")
    async def get_connected_devices(self) -> AdapterResult: return await self._unsupported("get_connected_devices")
    async def get_system_info(self) -> AdapterResult: return await self._unsupported("get_system_info")
    async def get_capabilities(self) -> AdapterResult: return AdapterResult(True, {"health_check": True})
