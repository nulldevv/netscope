from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class AdapterResult:
    supported: bool
    data: Any = None
    reason: str | None = None


class RouterAdapter(ABC):
    protocol = "base"

    def __init__(self, host: str, credentials: dict[str, Any] | None = None):
        self.host = host
        self.credentials = credentials or {}
        self.connected = False

    async def connect(self) -> AdapterResult:
        self.connected = True
        return AdapterResult(True)

    async def disconnect(self) -> AdapterResult:
        self.connected = False
        return AdapterResult(True)

    async def _unsupported(self, method: str) -> AdapterResult:
        return AdapterResult(False, reason=f"{method} is not supported by {self.protocol} adapter")

    @abstractmethod
    async def get_device_info(self) -> AdapterResult: ...

    @abstractmethod
    async def get_interfaces(self) -> AdapterResult: ...

    @abstractmethod
    async def get_traffic(self) -> AdapterResult: ...

    @abstractmethod
    async def get_connected_devices(self) -> AdapterResult: ...

    @abstractmethod
    async def get_system_info(self) -> AdapterResult: ...

    @abstractmethod
    async def get_capabilities(self) -> AdapterResult: ...

    async def health_check(self) -> AdapterResult:
        return AdapterResult(self.connected, reason=None if self.connected else "Adapter is not connected")
