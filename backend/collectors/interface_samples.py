from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models.entities import NetworkInterface, Router, TrafficMetric


def store_interface_snapshot(db: Session, router: Router, rows: list[dict], now: datetime, *, source: str, label: str):
    previous = {row.name: row for row in db.scalars(select(NetworkInterface).where(
        NetworkInterface.router_id == router.id,
    )) if (row.interface_sample or {}).get("source") == source}
    for sample in rows:
        row = previous.pop(sample["name"], None)
        if row is None:
            row = NetworkInterface(router_id=router.id, name=sample["name"])
            db.add(row)
        series = sample.get("role") or f"{label}:{sample['name']}"
        store_interface_sample(db, row, sample, sample["uptime"], now, series, source=source)
    for missing in previous.values():
        missing.status = "unknown"
        missing.interface_sample = {**missing.interface_sample, "identity": None}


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


def store_interface_sample(
    db: Session, row: NetworkInterface, sample: dict, uptime: int | None,
    now: datetime, series: str, *, source: str,
) -> None:
    previous = row.interface_sample or {}
    discontinuity = sample["discontinuity"]
    identity = sample.get("counter_identity", sample["name"])
    old_uptime = previous.get("uptime")
    reset = (
        not previous or previous.get("source", "snmp") != source
        or previous.get("series", series) != series
        or previous.get("identity", previous.get("label")) != identity
        or (uptime is not None and old_uptime is not None and uptime < old_uptime)
        or (discontinuity is not None and previous.get("discontinuity") is not None
            and discontinuity != previous["discontinuity"])
    )
    seconds = (now - _utc(row.last_sample_at)).total_seconds() if row.last_sample_at else 0
    origin = uuid4().hex if reset else previous["origin"]
    next_sample = {
        "index": sample["index"], "label": sample["name"], "uptime": uptime,
        "source": source, "identity": identity,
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
    row.interface_sample = {**next_sample, "download_bps": rate["input"], "upload_bps": rate["output"]}
    if sample["input"] or sample["output"]:
        db.add(TrafficMetric(
            router_id=row.router_id, interface_name=series, counter_origin=f"{source}:{origin}", recorded_at=now,
            download_bps=rate["input"], upload_bps=rate["output"],
            total_download_bytes=accumulated["input"], total_upload_bytes=accumulated["output"],
        ))
