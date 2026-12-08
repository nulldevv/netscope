import asyncio
from datetime import datetime, timezone

from sqlalchemy import select

from ..adapters import AdapterManager
from ..config import get_settings
from ..database import SessionLocal
from ..models.entities import LatencyMetric, NetworkEvent, Router
from .miwifi import MiWiFiCollector


class MonitoringEngine:
    def __init__(self, broadcast):
        self.broadcast = broadcast
        self.adapters = AdapterManager()
        self.miwifi = MiWiFiCollector()
        self.task: asyncio.Task | None = None
        self.running = False

    async def start(self):
        self.running = True
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        self.running = False
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        for router_id in list(self.miwifi.sessions):
            await self.miwifi.discard(router_id)

    async def run(self):
        interval = max(get_settings().collection_interval_seconds, 5)
        while self.running:
            await self.collect_once()
            await asyncio.sleep(interval)

    async def collect_once(self):
        with SessionLocal() as db:
            routers = db.scalars(select(Router)).all()
            for router_id in self.miwifi.sessions.keys() - {item.id for item in routers}:
                await self.miwifi.discard(router_id)
            for item in routers:
                adapter = self.adapters.create("icmp", item.host)
                result = await adapter.health_check()
                telemetry = await self.miwifi.collect(db, item)
                now = datetime.now(timezone.utc)
                previous_status = item.status
                item.status = "online" if result.supported or telemetry else "offline"
                item.last_seen = now if item.status == "online" else item.last_seen
                db.add(LatencyMetric(router_id=item.id, latency_ms=(result.data or {}).get("latency_ms"), packet_loss=(result.data or {}).get("packet_loss"), recorded_at=now))
                if previous_status != item.status:
                    db.add(NetworkEvent(router_id=item.id, event_type="Router Online" if item.status == "online" else "Router Offline", severity="INFO" if item.status == "online" else "CRITICAL", message=f"{item.name} is {item.status}", created_at=now))
                db.commit()
                await self.broadcast({"type": "router_health", "router_id": item.id, "status": item.status, "latency_ms": (result.data or {}).get("latency_ms")})
