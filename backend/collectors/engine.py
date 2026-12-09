import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select

from ..adapters import AdapterManager
from ..config import get_settings
from ..database import SessionLocal
from ..models.entities import LatencyMetric, Router
from ..services.incidents import IncidentTracker
from .internet import internet_reachable
from .miwifi import MiWiFiCollector
from .openwrt import collect_openwrt
from .router_web import RouterWebCollector
from .snmp import collect_snmp


logger = logging.getLogger(__name__)


class MonitoringEngine:
    def __init__(self, broadcast):
        self.broadcast = broadcast
        self.adapters = AdapterManager()
        self.miwifi = MiWiFiCollector()
        self.router_web = RouterWebCollector(self.adapters)
        self.incidents = IncidentTracker()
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
        for router_id in list(self.router_web.sessions):
            await self.router_web.discard(router_id)

    async def run(self):
        interval = max(get_settings().collection_interval_seconds, 5)
        while self.running:
            try:
                await self.collect_once()
            except Exception as error:
                logger.error("Monitoring cycle failed (%s)", type(error).__name__)
            await asyncio.sleep(interval)

    async def collect_once(self):
        with SessionLocal() as db:
            routers = db.scalars(select(Router)).all()
            ids = {item.id for item in routers}
            self.incidents.forget_removed(ids)
            for router_id in self.miwifi.sessions.keys() - ids:
                await self.miwifi.discard(router_id)
            for router_id in self.router_web.sessions.keys() - ids:
                await self.router_web.discard(router_id)
            for item in routers:
                adapter = self.adapters.create("icmp", item.host)
                result = await adapter.health_check()
                telemetry = await self.miwifi.collect(db, item)
                if not telemetry:
                    telemetry = await collect_snmp(db, item)
                if not telemetry:
                    telemetry = await collect_openwrt(db, item)
                if not telemetry or item.id in self.router_web.sessions:
                    telemetry = await self.router_web.collect(db, item) or telemetry
                now = datetime.now(timezone.utc)
                probe = result.data or {}
                loss = probe.get("packet_loss")
                reachable = True if result.supported or telemetry else False if loss == 100 else None
                item.status = {True: "online", False: "offline", None: "unknown"}[reachable]
                item.last_seen = now if item.status == "online" else item.last_seen
                latency = probe.get("latency_ms")
                db.add(LatencyMetric(router_id=item.id, latency_ms=latency, packet_loss=loss, recorded_at=now))
                self.incidents.observe(db, "router", reachable, now, item)
                icmp = True if result.supported else False if loss == 100 and telemetry else None
                self.incidents.observe(db, "icmp", icmp, now, item)
                wan = (item.capabilities.get("miwifi_wan_status") or item.capabilities.get("snmp_wan_status")
                       or item.capabilities.get("openwrt_wan_status") or item.capabilities.get("web_wan_status")) if telemetry else None
                wan_health = {"Connected": True, "Disconnected": False, "Connection failed": False,
                              "Link up": True, "Link down": False}.get(wan)
                self.incidents.observe(db, "wan", wan_health, now, item)
                db.commit()
                await self.broadcast({"type": "router_health", "router_id": item.id, "status": item.status, "latency_ms": latency})
            if routers and get_settings().internet_checks_enabled:
                internet = await internet_reachable()
                self.incidents.observe(db, "internet", internet, datetime.now(timezone.utc))
                db.commit()
