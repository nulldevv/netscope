import ipaddress
import re
from datetime import datetime, timezone
from time import monotonic

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.xiaomi import XiaomiMiWiFiAdapter
from ..models.entities import DeviceTrafficMetric, NetworkDevice, NetworkEvent, Router, TrafficMetric
from ..services.router_credentials import read_credentials


def _counter(value: object) -> int | None:
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is int and 0 <= value < 2**63:
        return value
    return None


def _rate(current: int | None, previous: int | None, elapsed: float) -> float | None:
    if current is None or previous is None or current < previous or elapsed <= 0:
        return None
    return (current - previous) * 8 / elapsed


def store_wan(db: Session, router_id: int, wan: dict, now: datetime) -> bool:
    download, upload = _counter(wan.get("download")), _counter(wan.get("upload"))
    if download is None and upload is None:
        return False
    previous = db.scalar(select(TrafficMetric).where(
        TrafficMetric.router_id == router_id, TrafficMetric.interface_name == "WAN",
    ).order_by(TrafficMetric.recorded_at.desc(), TrafficMetric.id.desc()).limit(1))
    sample = TrafficMetric(
        router_id=router_id, interface_name="WAN", recorded_at=now,
        total_download_bytes=download, total_upload_bytes=upload,
    )
    if previous:
        recorded_at = previous.recorded_at
        if recorded_at.tzinfo is None:
            recorded_at = recorded_at.replace(tzinfo=timezone.utc)
        elapsed = (now - recorded_at).total_seconds()
        sample.download_bps = _rate(download, previous.total_download_bytes, elapsed)
        sample.upload_bps = _rate(upload, previous.total_upload_bytes, elapsed)
    db.add(sample)
    return True


def _device_ip(value: object) -> str | None:
    addresses = value if isinstance(value, list) else [value]
    for candidate in addresses:
        if isinstance(candidate, dict):
            candidate = candidate.get("ip")
        if isinstance(candidate, str):
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                continue
    return None


def _mac_address(value: object) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"(?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}", value):
        return value.lower()
    return None


def store_devices(
    db: Session, router: Router, devices: list, now: datetime, *, source="xiaomi", complete=False,
) -> tuple[int | None, dict[str, NetworkDevice]]:
    existing = {row.mac_address: row for row in db.scalars(select(NetworkDevice).where(
        NetworkDevice.router_id == router.id, NetworkDevice.source == source,
    ))}
    count_key = "miwifi_clients" if source == "xiaomi" else "web_clients"
    has_baseline = bool(existing) or router.capabilities.get(count_key) is not None
    previously_online = {mac: row.online for mac, row in existing.items()}
    seen: dict[str, NetworkDevice] = {}
    for entry in devices:
        if not isinstance(entry, dict):
            continue
        mac = _mac_address(entry.get("mac"))
        online = str(entry.get("online"))
        if mac is None or online not in ("0", "1", "True", "False"):
            continue
        row = existing.get(mac)
        if row is None:
            row = NetworkDevice(router_id=router.id, source=source, mac_address=mac, first_seen=now, last_seen=now)
            existing[mac] = row
            name = entry.get("name") or entry.get("oname")
            if isinstance(name, str):
                row.name = name[:120]
            db.add(row)
        seen[mac] = row
        row.online = online in ("1", "True")
        address = _device_ip(entry.get("ip"))
        if address:
            row.ip_address = address
        if row.online:
            row.last_seen = now
    if complete and len(seen) == len(devices):
        for mac in existing.keys() - seen.keys():
            existing[mac].online = False
    if has_baseline:
        for mac, row in existing.items():
            previous = previously_online.get(mac)
            if row.online and previous is None:
                kind, action = "device_joined", "Подключилось новое устройство"
            elif row.online and previous is False:
                kind, action = "device_connected", "Устройство подключилось"
            elif not row.online and previous is True:
                kind, action = "device_disconnected", "Устройство отключилось"
            else:
                continue
            address = f" ({row.ip_address})" if row.ip_address else ""
            db.add(NetworkEvent(router_id=router.id, event_type=kind, severity="INFO",
                                message=f"{router.name} — {action}: {row.name or mac}{address}", created_at=now))
    return (sum(row.online for row in seen.values()) if seen or not devices else None), existing


def _reported_bps(value: object) -> float | None:
    rate = _counter(value)
    return rate * 8.0 if rate is not None else None


def store_device_traffic(
    db: Session,
    devices: dict[str, NetworkDevice],
    entries: list,
    now: datetime,
    *,
    rate_fallback: list,
) -> None:
    db.flush()
    rates = {}
    for entry in rate_fallback:
        if not isinstance(entry, dict) or str(entry.get("online")) not in ("1", "True"):
            continue
        mac, statistics = _mac_address(entry.get("mac")), entry.get("statistics")
        if mac is not None and isinstance(statistics, dict):
            rates[mac] = statistics
    counters = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        mac = _mac_address(entry.get("mac"))
        if mac is not None:
            counters[mac] = entry

    for mac in counters.keys() | rates.keys():
        device = devices.get(mac)
        if device is None:
            continue
        entry, fallback = counters.get(mac, {}), rates.get(mac, {})
        values = {
            "download_bps": _reported_bps(entry.get("downspeed")),
            "upload_bps": _reported_bps(entry.get("upspeed")),
            "total_download_bytes": _counter(entry.get("download")),
            "total_upload_bytes": _counter(entry.get("upload")),
        }
        if values["download_bps"] is None:
            values["download_bps"] = _reported_bps(fallback.get("downspeed"))
        if values["upload_bps"] is None:
            values["upload_bps"] = _reported_bps(fallback.get("upspeed"))
        if any(value is not None for value in values.values()):
            db.add(DeviceTrafficMetric(device_id=device.id, recorded_at=now, **values))


class MiWiFiCollector:
    def __init__(self):
        self.sessions: dict[int, XiaomiMiWiFiAdapter] = {}
        self.retry_after: dict[int, float] = {}
        self.saved_passwords: dict[int, str | None] = {}

    async def discard(self, router_id: int) -> None:
        adapter = self.sessions.pop(router_id, None)
        if adapter:
            await adapter.disconnect()
        self.retry_after.pop(router_id, None)
        self.saved_passwords.pop(router_id, None)

    async def collect(self, db: Session, router: Router) -> bool:
        if router.protocol not in ("auto", "xiaomi"):
            await self.discard(router.id)
            return False
        try:
            credentials = read_credentials(router)
        except ValueError as error:
            await self.discard(router.id)
            router.capabilities = {"miwifi_message": str(error)}
            return False
        if not credentials.get("secret") and router.protocol == "auto":
            await self.discard(router.id)
            return False

        adapter = self.sessions.get(router.id)
        password = router.credentials.secret_encrypted if router.credentials else None
        if adapter is None or adapter.host != router.host or self.saved_passwords[router.id] != password:
            await self.discard(router.id)
            adapter = XiaomiMiWiFiAdapter(router.host, credentials)
            self.sessions[router.id] = adapter
            self.saved_passwords[router.id] = password
        if self.retry_after.get(router.id, 0) > monotonic():
            return False
        connected = await adapter.connect()
        if not connected.supported:
            self.retry_after[router.id] = monotonic() + 300
            router.capabilities = {"miwifi_message": connected.reason}
            return False

        status = await adapter.get_system_info()
        devices = await adapter.get_connected_devices()
        interfaces = await adapter.get_interfaces()
        now = datetime.now(timezone.utc)
        metrics = status.data if status.supported else {}
        wan = metrics.get("wan")
        traffic = isinstance(wan, dict) and store_wan(db, router.id, wan, now)
        count = None
        known_devices = {}
        if devices.supported:
            count, known_devices = store_devices(db, router, devices.data, now, complete=True)
        per_device = metrics.get("dev")
        # On R4ACv2 the device-list rates use the same bytes/s as misystem/status.
        fallback = devices.data if devices.supported and connected.data.get("model") == "R4ACv2" else []
        if isinstance(per_device, list) or fallback:
            if not devices.supported:
                known_devices = {row.mac_address: row for row in db.scalars(select(NetworkDevice).where(
                    NetworkDevice.router_id == router.id, NetworkDevice.source == "xiaomi",
                ))}
            store_device_traffic(db, known_devices, per_device if isinstance(per_device, list) else [], now, rate_fallback=fallback)
        if count is None and isinstance(metrics.get("count"), dict):
            count = _counter(metrics["count"].get("online"))
        uptime = _counter(str(metrics.get("upTime", "")).partition(".")[0])
        router.capabilities = {
            "miwifi_message": "MiWiFi data received" if status.supported or devices.supported else "MiWiFi telemetry is unavailable",
            "miwifi_traffic": traffic,
            "miwifi_clients": count,
            "miwifi_uptime_seconds": uptime,
            "miwifi_wan_status": interfaces.data["wan_status"],
            "miwifi_lan_status": interfaces.data["lan_status"],
        }
        router.manufacturer = router.manufacturer or "Xiaomi"
        router.model = router.model or connected.data.get("model")
        return status.supported or devices.supported or interfaces.supported
