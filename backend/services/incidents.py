from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.entities import ConnectivityIncident, NetworkEvent, Router


DEVICE_NOTIFICATIONS = ("device_joined", "device_connected", "device_disconnected")
NOTIFICATION_TYPES = ("outage_started", "outage_recovered", *DEVICE_NOTIFICATIONS)
SCOPES = {
    "router": ("Роутер недоступен", "Связь с роутером восстановлена", "CRITICAL"),
    "wan": ("WAN отключён", "WAN подключён", "CRITICAL"),
    "internet": ("Внешние проверки недоступны", "Внешние проверки снова доступны", "WARNING"),
    "icmp": ("Роутер не отвечает на ICMP", "ICMP снова отвечает", "WARNING"),
}


class IncidentTracker:
    def __init__(self) -> None:
        self.pending: dict[str, datetime] = {}

    def observe(
        self, db: Session, scope: str, healthy: bool | None, now: datetime, router: Router | None = None,
    ) -> None:
        target = f"{scope}:{router.id}" if router else scope
        if healthy is None:
            self.pending.pop(target, None)
            return

        incident = db.scalar(select(ConnectivityIncident).where(
            ConnectivityIncident.target == target, ConnectivityIncident.ended_at.is_(None),
        ))
        down, recovered, severity = SCOPES[scope]
        subject = router.name if router else "Сервер NetScope"
        router_id = router.id if router else None
        if healthy:
            self.pending.pop(target, None)
            if incident:
                incident.ended_at = now
                incident.ended_reason = "recovered"
                db.add(NetworkEvent(router_id=router_id, event_type="outage_recovered", severity="INFO",
                                    message=f"{subject} — {recovered}", created_at=now))
            return
        if incident:
            self.pending.pop(target, None)
            return
        started_at = self.pending.pop(target, None)
        if started_at is None:
            self.pending[target] = now
            return
        db.add(ConnectivityIncident(
            target=target, scope=scope, subject=subject, router_id=router_id, started_at=started_at,
        ))
        db.add(NetworkEvent(router_id=router_id, event_type="outage_started", severity=severity,
                            message=f"{subject} — {down}", created_at=now))

    def forget_removed(self, router_ids: set[int]) -> None:
        for target in list(self.pending):
            _, _, router_id = target.partition(":")
            if router_id and int(router_id) not in router_ids:
                self.pending.pop(target)
