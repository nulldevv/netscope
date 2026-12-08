import asyncio
import platform
import re
import subprocess
import time

from .base import AdapterResult, RouterAdapter


class IcmpAdapter(RouterAdapter):
    protocol = "icmp"

    async def connect(self) -> AdapterResult:
        result = await self.health_check()
        self.connected = result.supported
        return result

    async def health_check(self) -> AdapterResult:
        command = ["ping", "-n" if platform.system() == "Windows" else "-c", "1", "-w" if platform.system() == "Windows" else "-W", "1000" if platform.system() == "Windows" else "1", self.host]
        started = time.perf_counter()
        try:
            proc = await asyncio.to_thread(subprocess.run, command, capture_output=True, timeout=3, check=False)
            if proc.returncode != 0:
                return AdapterResult(False, {"latency_ms": None, "packet_loss": 100}, "Host did not respond to ICMP")
            text = proc.stdout.decode(errors="ignore")
            match = re.search(r"(?:time[=<]|Average = )\s*([0-9.]+)", text, re.I)
            latency = float(match.group(1)) if match else (time.perf_counter() - started) * 1000
            return AdapterResult(True, {"latency_ms": round(latency, 2), "packet_loss": 0})
        except (OSError, subprocess.TimeoutExpired) as exc:
            return AdapterResult(False, {"latency_ms": None, "packet_loss": 100}, str(exc))

    async def get_device_info(self) -> AdapterResult: return await self._unsupported("get_device_info")
    async def get_interfaces(self) -> AdapterResult: return await self._unsupported("get_interfaces")
    async def get_traffic(self) -> AdapterResult: return await self._unsupported("get_traffic")
    async def get_connected_devices(self) -> AdapterResult: return await self._unsupported("get_connected_devices")
    async def get_system_info(self) -> AdapterResult: return await self._unsupported("get_system_info")
    async def get_capabilities(self) -> AdapterResult: return AdapterResult(True, {"health_check": True})
