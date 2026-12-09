import asyncio
import ipaddress
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import desc, select, update
from sqlalchemy.orm import Session

from ..adapters import AdapterManager
from ..database import get_db
from ..models.entities import Alert, ConnectivityIncident, LatencyMetric, NetworkDevice, NetworkEvent, NetworkInterface, Router, RouterCredentials, TrafficMetric
from ..schemas import DeviceRead, EventRead, RouterConnectionUpdate, RouterCreate, RouterRead
from ..security.auth import require_token
from ..security.crypto import encrypt_secret
from ..services.router_credentials import read_credentials
from ..services.telemetry import HistoryWindow, traffic_window
from ..websocket.manager import WebSocketManager

router = APIRouter(prefix="/api")
adapter_manager = AdapterManager()
ws_manager = WebSocketManager()


def _router(db: Session, router_id: int) -> Router:
    item = db.get(Router, router_id)
    if not item:
        raise HTTPException(404, "Router not found")
    return item


@router.get("/system")
def system():
    from ..config import get_settings
    settings = get_settings()
    return {"name": settings.app_name, "version": "0.1.0", "available_protocols": adapter_manager.available(), "auth": True}


@router.get("/routers", response_model=list[RouterRead], dependencies=[Depends(require_token)])
def list_routers(db: Session = Depends(get_db)):
    return db.scalars(select(Router).order_by(Router.name)).all()


def _validate_connection(host: str, protocol: str) -> None:
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise HTTPException(422, "host must be a valid IP address") from exc
    if not address.is_private and not address.is_loopback:
        raise HTTPException(422, "Only private or loopback addresses are allowed")
    if protocol != "auto" and protocol not in adapter_manager.registry:
        raise HTTPException(422, "Unknown router protocol")


def _save_credentials(item: Router, payload: RouterCreate | RouterConnectionUpdate) -> None:
    options = (item.snmp_options or {}).copy()
    for field in ("snmp_version", "snmp_user", "snmp_auth_protocol", "snmp_use_privacy", "snmp_wan", "snmp_lan"):
        if field in payload.model_fields_set:
            options[field] = getattr(payload, field)
    if options.get("snmp_wan") and options["snmp_wan"] == options.get("snmp_lan"):
        raise HTTPException(422, "WAN и LAN должны быть разными интерфейсами")
    if options:
        item.snmp_options = options
    openwrt = (item.openwrt_options or {}).copy()
    for field in ("openwrt_scheme", "openwrt_wan", "openwrt_lan"):
        if field in payload.model_fields_set:
            openwrt[field] = getattr(payload, field)
    if (openwrt.get("openwrt_wan") or "wan") == (openwrt.get("openwrt_lan") or "lan"):
        raise HTTPException(422, "OpenWrt: WAN и LAN должны быть разными интерфейсами")
    if openwrt:
        item.openwrt_options = openwrt
    web = (item.web_options or {}).copy()
    for field in ("web_scheme", "web_port"):
        if field in payload.model_fields_set:
            web[field] = getattr(payload, field)
    if web:
        item.web_options = web
    if not any((payload.username, payload.secret, payload.snmp_version, payload.snmp_community,
                payload.snmp_auth_key, payload.snmp_privacy_key)):
        return
    credentials = item.credentials or RouterCredentials()
    item.credentials = credentials
    if payload.username:
        credentials.username = payload.username
    if payload.secret:
        credentials.secret_encrypted = encrypt_secret(payload.secret)
    if payload.snmp_version:
        credentials.snmp_version = payload.snmp_version
    if payload.snmp_community:
        credentials.snmp_community_encrypted = encrypt_secret(payload.snmp_community)
    if payload.snmp_auth_key:
        credentials.snmp_auth_encrypted = encrypt_secret(payload.snmp_auth_key)
    if payload.snmp_privacy_key:
        credentials.snmp_privacy_encrypted = encrypt_secret(payload.snmp_privacy_key)


@router.post("/routers", response_model=RouterRead, status_code=201, dependencies=[Depends(require_token)])
def create_router(payload: RouterCreate, db: Session = Depends(get_db)):
    _validate_connection(payload.host, payload.protocol)
    item = Router(name=payload.name, host=payload.host, manufacturer=payload.manufacturer, model=payload.model, protocol=payload.protocol, status="unknown")
    db.add(item)
    _save_credentials(item, payload)
    db.commit()
    db.refresh(item)
    return item


@router.get("/routers/{router_id}", response_model=RouterRead, dependencies=[Depends(require_token)])
def get_router(router_id: int, db: Session = Depends(get_db)):
    return _router(db, router_id)


@router.patch("/routers/{router_id}/connection", response_model=RouterRead, dependencies=[Depends(require_token)])
def update_connection(router_id: int, payload: RouterConnectionUpdate, db: Session = Depends(get_db)):
    item = _router(db, router_id)
    _validate_connection(item.host, payload.protocol)
    item.protocol = payload.protocol
    item.capabilities = {}
    _save_credentials(item, payload)
    db.commit()
    return item


@router.delete("/routers/{router_id}", status_code=204, dependencies=[Depends(require_token)])
def delete_router(router_id: int, db: Session = Depends(get_db)):
    item = _router(db, router_id)
    db.execute(update(ConnectivityIncident).where(
        ConnectivityIncident.router_id == router_id, ConnectivityIncident.ended_at.is_(None),
    ).values(ended_at=datetime.now(timezone.utc), ended_reason="removed"))
    db.delete(item)
    db.commit()


@router.post("/routers/{router_id}/test", response_model=dict, dependencies=[Depends(require_token)])
async def test_router(router_id: int, payload: RouterConnectionUpdate | None = None, db: Session = Depends(get_db)):
    item = _router(db, router_id)
    protocol = payload.protocol if payload else item.protocol
    _validate_connection(item.host, protocol)
    try:
        credentials = read_credentials(item)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    if payload:
        secrets = {"secret", "snmp_community", "snmp_auth_key", "snmp_privacy_key"}
        credentials.update({
            key: value for key, value in payload.model_dump(exclude_unset=True, exclude={"protocol"}).items()
            if key not in secrets or value
        })
    results = await adapter_manager.probe(item.host, credentials, protocol)
    return {"router_id": item.id, "host": item.host, "protocols": results}


@router.post("/routers/test", response_model=dict, dependencies=[Depends(require_token)])
async def test_connection(payload: RouterCreate):
    _validate_connection(payload.host, payload.protocol)
    return {"protocols": await adapter_manager.probe(payload.host, payload.model_dump(), payload.protocol)}


@router.get("/devices", response_model=list[DeviceRead], dependencies=[Depends(require_token)])
def devices(router_id: int | None = Query(default=None), search: str | None = None, db: Session = Depends(get_db)):
    query = select(NetworkDevice).order_by(desc(NetworkDevice.last_seen))
    if router_id: query = query.where(NetworkDevice.router_id == router_id)
    if search: query = query.where((NetworkDevice.name.ilike(f"%{search}%")) | (NetworkDevice.ip_address.ilike(f"%{search}%")) | (NetworkDevice.mac_address.ilike(f"%{search}%")))
    return db.scalars(query).all()


@router.get("/devices/{device_id}", response_model=DeviceRead, dependencies=[Depends(require_token)])
def device(device_id: int, db: Session = Depends(get_db)):
    item = db.get(NetworkDevice, device_id)
    if not item: raise HTTPException(404, "Device not found")
    return item


@router.get("/interfaces", dependencies=[Depends(require_token)])
def interfaces(router_id: int | None = None, db: Session = Depends(get_db)):
    query = select(NetworkInterface)
    if router_id: query = query.where(NetworkInterface.router_id == router_id)
    return [{
        "id": row.id, "router_id": row.router_id, "name": row.name, "description": row.description,
        "status": row.status, "speed_mbps": row.speed_mbps, "last_sample_at": row.last_sample_at,
        "index": (row.interface_sample or {}).get("index"),
        "series": (row.interface_sample or {}).get("series"),
        "source": (row.interface_sample or {}).get("source", "snmp"),
        "download_bps": (row.interface_sample or {}).get("download_bps"),
        "upload_bps": (row.interface_sample or {}).get("upload_bps"),
    } for row in db.scalars(query.order_by(NetworkInterface.id)).all()]


@router.get("/connections", dependencies=[Depends(require_token)])
def connections(router_id: int | None = None, db: Session = Depends(get_db)):
    query = select(NetworkDevice).order_by(desc(NetworkDevice.last_seen))
    if router_id:
        query = query.where(NetworkDevice.router_id == router_id)
    return [{"device_id": x.id, "router_id": x.router_id, "ip_address": x.ip_address, "mac_address": x.mac_address, "connection_type": x.connection_type, "source": x.source, "online": x.online} for x in db.scalars(query).all()]


@router.get("/traffic", dependencies=[Depends(require_token)])
def traffic(router_id: int | None = None, hours: int = Query(24, ge=1, le=720), db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = select(TrafficMetric).where(TrafficMetric.recorded_at >= since).order_by(TrafficMetric.recorded_at)
    if router_id: query = query.where(TrafficMetric.router_id == router_id)
    return [{"interface": x.interface_name, "download_bps": x.download_bps, "upload_bps": x.upload_bps, "total_download_bytes": x.total_download_bytes, "total_upload_bytes": x.total_upload_bytes, "recorded_at": x.recorded_at} for x in db.scalars(query).all()]


@router.get("/history", dependencies=[Depends(require_token)])
def history(router_id: int | None = None, hours: int = Query(24, ge=1, le=720), db: Session = Depends(get_db)):
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    latency = select(LatencyMetric).where(LatencyMetric.recorded_at >= since).order_by(LatencyMetric.recorded_at)
    if router_id: latency = latency.where(LatencyMetric.router_id == router_id)
    return [{"latency_ms": x.latency_ms, "packet_loss": x.packet_loss, "recorded_at": x.recorded_at} for x in db.scalars(latency).all()]


@router.get("/telemetry", dependencies=[Depends(require_token)])
def telemetry(
    router_id: int,
    window: HistoryWindow = HistoryWindow.ALL,
    device_id: int | None = None,
    include_latency: bool = False,
    db: Session = Depends(get_db),
):
    _router(db, router_id)
    if device_id is not None:
        selected = db.get(NetworkDevice, device_id)
        if selected is None or selected.router_id != router_id:
            raise HTTPException(404, "Device not found on this router")
    return traffic_window(db, router_id, window.start(), device_id=device_id, include_latency=include_latency)


@router.get("/events", response_model=list[EventRead], dependencies=[Depends(require_token)])
def events(
    db: Session = Depends(get_db), router_id: int | None = None, window: HistoryWindow = HistoryWindow.ALL,
):
    query = select(NetworkEvent).order_by(desc(NetworkEvent.created_at), desc(NetworkEvent.id)).limit(100)
    if router_id is not None:
        query = query.where(NetworkEvent.router_id == router_id)
    since = window.start()
    if since is not None:
        query = query.where(NetworkEvent.created_at >= since)
    return db.scalars(query).all()


@router.get("/alerts", dependencies=[Depends(require_token)])
def alerts(db: Session = Depends(get_db)):
    return db.scalars(select(Alert).order_by(desc(Alert.created_at))).all()


@router.get("/dashboard", dependencies=[Depends(require_token)])
def dashboard(router_id: int | None = None, db: Session = Depends(get_db)):
    router_item = db.get(Router, router_id) if router_id else db.scalar(select(Router).order_by(Router.id))
    metrics = dict.fromkeys((
        "download_bps", "upload_bps", "total_download_bytes", "total_upload_bytes",
        "uptime_seconds", "connected_devices", "latency_ms", "packet_loss",
        "wan_status", "lan_status", "active_interfaces",
    ))
    if not router_item:
        return {"router": None, "metrics": metrics, "data_status": "No router configured"}
    capabilities = router_item.capabilities
    if any(capabilities.get(key) for key in ("miwifi_traffic", "snmp_traffic", "openwrt_traffic", "web_traffic")):
        wan = db.scalar(select(TrafficMetric).where(
            TrafficMetric.router_id == router_item.id, TrafficMetric.interface_name == "WAN",
        ).order_by(TrafficMetric.recorded_at.desc(), TrafficMetric.id.desc()).limit(1))
        if wan:
            metrics.update(
                download_bps=wan.download_bps, upload_bps=wan.upload_bps,
                total_download_bytes=wan.total_download_bytes, total_upload_bytes=wan.total_upload_bytes,
            )
    latency = db.scalar(select(LatencyMetric).where(
        LatencyMetric.router_id == router_item.id,
    ).order_by(LatencyMetric.recorded_at.desc()).limit(1))
    if latency:
        metrics.update(latency_ms=latency.latency_ms, packet_loss=latency.packet_loss)
    if capabilities.get("snmp_interface_count") is not None:
        interfaces = db.execute(select(NetworkInterface.status, NetworkInterface.interface_sample).where(
            NetworkInterface.router_id == router_item.id, NetworkInterface.status == "up",
        ))
        metrics["active_interfaces"] = sum((sample or {}).get("source", "snmp") == "snmp" for _, sample in interfaces)
    elif capabilities.get("openwrt_interface_count") is not None:
        metrics["active_interfaces"] = capabilities.get("openwrt_active_interfaces")
    elif capabilities.get("web_interface_count") is not None:
        metrics["active_interfaces"] = capabilities.get("web_active_interfaces")
    metrics.update(
        connected_devices=capabilities.get("web_clients", capabilities.get("miwifi_clients")),
        uptime_seconds=capabilities.get("web_uptime_seconds", capabilities.get("openwrt_uptime_seconds", capabilities.get("snmp_uptime_seconds", capabilities.get("miwifi_uptime_seconds")))),
        wan_status=capabilities.get("web_wan_status", capabilities.get("openwrt_wan_status", capabilities.get("snmp_wan_status", capabilities.get("miwifi_wan_status")))),
        lan_status=capabilities.get("web_lan_status", capabilities.get("openwrt_lan_status", capabilities.get("snmp_lan_status", capabilities.get("miwifi_lan_status")))),
    )
    return {
        "router": {"id": router_item.id, "name": router_item.name, "host": router_item.host, "status": router_item.status},
        "metrics": metrics,
        "data_status": capabilities.get("web_message") or capabilities.get("openwrt_message") or capabilities.get("snmp_message") or capabilities.get("miwifi_message")
        or "Availability via ICMP. Configure a supported adapter for more data.",
    }


@router.websocket("/ws/live")
async def live(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
