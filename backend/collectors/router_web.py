import asyncio
from datetime import datetime, timezone
from time import monotonic

from sqlalchemy.orm import Session

from ..adapters.manager import WEB_PROBES, AdapterManager
from ..adapters.router_web import RouterWebAdapter
from ..models.entities import Router
from ..services.router_credentials import read_credentials
from .interface_samples import store_interface_snapshot
from .miwifi import store_devices


LINK_STATUS = {"up": "Connected", "down": "Disconnected", "dormant": "Connecting"}


class RouterWebCollector:
    def __init__(self, manager: AdapterManager):
        self.manager = manager
        self.sessions: dict[int, RouterWebAdapter] = {}
        self.retry_after: dict[int, float] = {}

    async def discard(self, router_id: int):
        adapter = self.sessions.pop(router_id, None)
        if adapter:
            await adapter.disconnect()
        self.retry_after.pop(router_id, None)

    async def collect(self, db: Session, router: Router) -> bool:
        if router.protocol not in WEB_PROBES:
            await self.discard(router.id)
            return False
        try:
            credentials = read_credentials(router)
        except ValueError as error:
            await self.discard(router.id)
            router.capabilities = {"web_message": str(error)}
            return False

        adapter = self.sessions.get(router.id)
        if (adapter is None or adapter.host != router.host or adapter.protocol != router.protocol
                or adapter.credentials != credentials):
            await self.discard(router.id)
            adapter = self.manager.create(router.protocol, router.host, credentials)
            self.sessions[router.id] = adapter
        if self.retry_after.get(router.id, 0) > monotonic():
            return False

        try:
            async with asyncio.timeout(18):
                connected = await adapter.connect()
                if not connected.supported:
                    self.retry_after[router.id] = monotonic() + 300
                    router.capabilities = {"web_message": connected.reason}
                    return False
                system, interfaces, devices = await asyncio.gather(
                    adapter.get_system_info(), adapter.get_interfaces(), adapter.get_connected_devices(),
                )
        except TimeoutError:
            router.capabilities = {"web_message": f"{adapter.label}: веб-интерфейс не ответил вовремя"}
            return False

        now = datetime.now(timezone.utc)
        rows = interfaces.data or []
        roles = {row["role"]: row for row in rows if row["role"]}
        wan = roles.get("WAN", {})
        if interfaces.supported:
            store_interface_snapshot(db, router, rows, now, source=router.protocol, label=adapter.label)
        count = None
        if devices.supported:
            count, _ = store_devices(db, router, devices.data, now, source=router.protocol, complete=True)
        data = connected.data
        router.manufacturer = router.manufacturer or data["manufacturer"]
        router.model = router.model or data["model"][:120]
        available = system.supported or interfaces.supported or devices.supported
        router.capabilities = {
            "web_message": f"{adapter.label}: данные веб-интерфейса" if available else f"{adapter.label}: телеметрия недоступна",
            "web_firmware": data.get("firmware"), "web_clients": count,
            "web_uptime_seconds": (system.data or {}).get("uptime"),
            "web_interface_count": len(rows) if interfaces.supported else None,
            "web_active_interfaces": (sum(row["status"] == "up" for row in rows)
                                      if any(row["status"] != "unknown" for row in rows) else None),
            "web_traffic": bool(wan.get("input") or wan.get("output")),
            "web_wan_status": LINK_STATUS.get(wan.get("status")),
            "web_lan_status": LINK_STATUS.get(roles.get("LAN", {}).get("status")),
        }
        return available or adapter.connected
