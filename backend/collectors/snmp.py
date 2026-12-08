import asyncio
from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.snmp import SnmpAdapter
from ..models.entities import NetworkInterface, Router, TrafficMetric
from ..services.router_credentials import read_credentials


def counter_delta(previous: list[int], current: tuple[int, int], seconds: float, speed: int | None) -> int | None:
    old, previous_bits = previous
    new, bits = current
    if bits != previous_bits or seconds <= 0:
        return None
    maximum = speed * seconds / 8 if speed else None
    # Two or more wraps cannot be distinguished from a smaller increase.
    if bits == 32 and (maximum is None or maximum >= 2**32):
        return None
    delta = new - old
    if delta < 0:
        if bits != 32:
            return None
        delta += 2**32
    return delta if maximum is None or delta <= maximum * 1.15 else None


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _store_sample(db: Session, row: NetworkInterface, sample: dict, uptime: int, now: datetime, series: str) -> None:
    previous = row.snmp_sample or {}
    discontinuity = sample["discontinuity"]
    reset = (
        not previous or previous.get("label") != sample["name"] or uptime < previous["uptime"]
        or (discontinuity is not None and previous.get("discontinuity") is not None
            and discontinuity != previous["discontinuity"])
    )
    seconds = (now - _utc(row.last_sample_at)).total_seconds() if row.last_sample_at else 0
    origin = uuid4().hex if reset else previous["origin"]
    next_sample = {
        "index": sample["index"], "label": sample["name"], "uptime": uptime,
        "discontinuity": discontinuity, "origin": origin, "series": series,
    }
    rate, accumulated = {}, {}
    for direction in ("input", "output"):
        current = sample[direction]
        historic = previous.get(direction)
        total = 0 if reset else previous.get(f"{direction}_total", 0)
        delta = counter_delta(historic, current, seconds, sample["speed_bps"]) if not reset and historic and current else None
        if delta is not None:
            total += delta
        next_sample[direction] = current
        next_sample[f"{direction}_total"] = total
        rate[direction] = delta * 8 / seconds if delta is not None else None
        accumulated[direction] = total if current and (reset or delta is not None) else None

    row.name = sample["name"][:120]
    row.description = sample["description"]
    row.status = sample["status"]
    row.speed_mbps = sample["speed_bps"] / 1_000_000 if sample["speed_bps"] else None
    row.last_sample_at = now
    row.snmp_sample = {**next_sample, "download_bps": rate["input"], "upload_bps": rate["output"]}
    if sample["input"] or sample["output"]:
        db.add(TrafficMetric(
            router_id=row.router_id, interface_name=series, counter_origin=f"snmp:{origin}", recorded_at=now,
            download_bps=rate["input"], upload_bps=rate["output"],
            total_download_bytes=accumulated["input"], total_upload_bytes=accumulated["output"],
        ))


def _interface_role(sample: dict | None) -> str | None:
    if sample is None:
        return None
    return {
        "up": "Link up", "down": "Link down", "lower layer down": "Link down",
        "not present": "Link down",
    }.get(sample["status"])


def _select_interface(rows: list[dict], label: str | None) -> dict | None:
    if not label:
        return None
    matches = [row for row in rows if row["name"] == label]
    return matches[0] if len(matches) == 1 else None


async def collect_snmp(db: Session, router: Router) -> bool:
    if router.protocol not in ("snmp", "auto"):
        return False
    options = router.snmp_options or {}
    if router.protocol == "auto" and not (
        options.get("snmp_version") or (router.credentials and router.credentials.snmp_community_encrypted)
    ):
        return False
    try:
        credentials = read_credentials(router)
    except ValueError as error:
        router.capabilities = {"snmp_message": str(error)}
        return False

    adapter = SnmpAdapter(router.host, credentials)
    try:
        async with asyncio.timeout(30):
            connected = await adapter.connect()
            if not connected.supported:
                router.capabilities = {"snmp_message": connected.reason}
                return False
            interfaces = await adapter.get_interfaces()
    except (TimeoutError, OSError, ValueError):
        router.capabilities = {"snmp_message": "Не удалось получить ответ SNMP-агента"}
        return False
    finally:
        await adapter.disconnect()

    now = datetime.now(timezone.utc)
    by_index = {row.snmp_sample["index"]: row for row in db.scalars(select(NetworkInterface).where(
        NetworkInterface.router_id == router.id,
    )) if row.snmp_sample}
    rows = interfaces.data or []
    wan = _select_interface(rows, options.get("snmp_wan"))
    lan = _select_interface(rows, options.get("snmp_lan"))
    uptime = connected.data["uptime_ticks"]
    for sample in rows:
        index = sample["index"]
        row = by_index.pop(index, None)
        if row is None:
            row = NetworkInterface(router_id=router.id, name=sample["name"][:120])
            db.add(row)
        series = "WAN" if sample is wan else "LAN" if sample is lan else f"SNMP:{index}"
        _store_sample(db, row, sample, uptime, now, series)
    for missing in by_index.values():
        missing.status = "unknown"
    if not router.manufacturer:
        router.manufacturer = connected.data["manufacturer"]
    router.capabilities = {
        "snmp_message": interfaces.reason or ("SNMP: данные IF-MIB" if wan else "SNMP: выберите WAN-интерфейс в настройках роутера"),
        "snmp_uptime_seconds": uptime // 100,
        "snmp_description": connected.data["description"],
        "snmp_interface_count": len(rows) if interfaces.supported else None,
        "snmp_traffic": bool(wan and (wan["input"] or wan["output"])),
        "snmp_wan_status": _interface_role(wan), "snmp_lan_status": _interface_role(lan),
    }
    return True
