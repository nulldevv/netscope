import csv
import io
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.entities import ConnectivityIncident, NetworkDevice, NetworkEvent, Router
from ..schemas import EventRead
from ..security.auth import require_token
from ..services.incidents import NOTIFICATION_TYPES
from ..services.telemetry import traffic_summaries


report_router = APIRouter(prefix="/api", dependencies=[Depends(require_token)])
DAYS = {"day": 1, "week": 7, "month": 30}


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


@report_router.get("/incidents")
def incidents(
    status: Literal["all", "open", "closed"] = "all", offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100), db: Session = Depends(get_db),
):
    now = datetime.now(timezone.utc)
    query = select(ConnectivityIncident)
    if status == "open":
        query = query.where(ConnectivityIncident.ended_at.is_(None))
    if status == "closed":
        query = query.where(ConnectivityIncident.ended_at.is_not(None))
    rows = db.scalars(query.order_by(
        ConnectivityIncident.started_at.desc(), ConnectivityIncident.id.desc(),
    ).offset(offset).limit(limit + 1)).all()
    items = []
    for incident in rows[:limit]:
        started = _utc(incident.started_at)
        ended = _utc(incident.ended_at) if incident.ended_at else None
        items.append({
            "id": incident.id, "scope": incident.scope, "subject": incident.subject,
            "started_at": started, "ended_at": ended, "ended_reason": incident.ended_reason,
            "duration_seconds": max(0, int(((ended or now) - started).total_seconds())),
        })
    return {"items": items, "has_more": len(rows) > limit}


@report_router.get("/notifications")
def notifications(
    unread_only: bool = False, offset: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100), db: Session = Depends(get_db),
):
    included = NetworkEvent.event_type.in_(NOTIFICATION_TYPES)
    unread = db.scalar(select(func.count()).where(included, NetworkEvent.acknowledged.is_(False)))
    query = select(NetworkEvent).where(included)
    if unread_only:
        query = query.where(NetworkEvent.acknowledged.is_(False))
    items = db.scalars(query.order_by(NetworkEvent.created_at.desc(), NetworkEvent.id.desc())
                       .offset(offset).limit(limit + 1)).all()
    return {"unread": unread, "items": [EventRead.model_validate(item) for item in items[:limit]],
            "has_more": len(items) > limit}


@report_router.patch("/notifications/{event_id}/read", response_model=EventRead)
def mark_read(event_id: int, db: Session = Depends(get_db)):
    item = db.get(NetworkEvent, event_id)
    if item is None or item.event_type not in NOTIFICATION_TYPES:
        raise HTTPException(404, "Notification not found")
    item.acknowledged = True
    db.commit()
    return item


def _volume(row: dict) -> dict[str, int | None]:
    return {key: row.get(key) for key in ("download_bytes", "upload_bytes")}


def _usage(db: Session, router_id: int, period: str) -> dict:
    router = db.get(Router, router_id)
    if router is None:
        raise HTTPException(404, "Router not found")
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=DAYS[period])
    wan, devices = traffic_summaries(db, router_id, start)
    by_device = {row["device_id"]: row for row in devices}
    ranking = []
    for device in db.scalars(select(NetworkDevice).where(NetworkDevice.router_id == router_id)):
        volume = _volume(by_device.get(device.id, {}))
        ranking.append({
            "device_id": device.id, "name": device.name or device.hostname or device.ip_address or "Без имени",
            "ip_address": device.ip_address, "mac_address": device.mac_address, **volume,
        })

    def rank(row: dict) -> tuple[int, str]:
        known = [row[key] for key in ("download_bytes", "upload_bytes") if row[key] is not None]
        return (-sum(known) if known else 1, row["name"].casefold())

    ranking.sort(key=rank)
    return {
        "router": router.name, "period": period, "started_at": start, "ended_at": now,
        "wan": _volume(wan), "devices": ranking,
    }


def _csv_text(value: str | None) -> str:
    if value is None:
        return ""
    if value.lstrip().startswith(("=", "+", "-", "@")) or value.startswith(("\t", "\r", "\n")):
        return "'" + value
    return value


@report_router.get("/usage")
def usage(
    router_id: int, period: Literal["day", "week", "month"] = "day", db: Session = Depends(get_db),
):
    return _usage(db, router_id, period)


@report_router.get("/usage.csv")
def usage_csv(
    router_id: int, period: Literal["day", "week", "month"] = "day", db: Session = Depends(get_db),
):
    data = _usage(db, router_id, period)
    output = io.StringIO()
    writer = csv.writer(output, delimiter=";")
    writer.writerow(("Источник", "Имя", "IP", "MAC", "Скачано, байт", "Отдано, байт", "Период с (UTC)", "Период по (UTC)"))
    dates = (data["started_at"].isoformat(), data["ended_at"].isoformat())
    wan = data["wan"]
    writer.writerow(("WAN", _csv_text(data["router"]), "", "", wan["download_bytes"], wan["upload_bytes"], *dates))
    for device in data["devices"]:
        writer.writerow(("Устройство", _csv_text(device["name"]), _csv_text(device["ip_address"]),
                         _csv_text(device["mac_address"]), device["download_bytes"], device["upload_bytes"], *dates))
    return Response(
        output.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="netscope-usage-{period}.csv"'},
    )
