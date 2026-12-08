from datetime import datetime, timedelta, timezone
from enum import Enum
from math import ceil

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session

from ..models.entities import DeviceTrafficMetric, LatencyMetric, NetworkDevice, TrafficMetric


class HistoryWindow(str, Enum):
    ALL = "all"
    MIN_30 = "30"
    MIN_15 = "15"
    MIN_5 = "5"
    MIN_1 = "1"

    def start(self) -> datetime | None:
        if self is HistoryWindow.ALL:
            return None
        return datetime.now(timezone.utc) - timedelta(minutes=int(self.value))


def _within(query, metric, since: datetime | None):
    return query.where(metric.recorded_at >= since) if since is not None else query


def _points(db: Session, metric, conditions, since: datetime | None, fields: tuple[str, ...]) -> list[dict]:
    columns = [metric.recorded_at, *(getattr(metric, field) for field in fields)]
    query = select(*columns, func.count().over().label("sample_count")).where(*conditions)
    ordered = _within(query, metric, since).order_by(metric.recorded_at, metric.id)
    points = []
    for index, row in enumerate(db.execute(ordered.execution_options(yield_per=512)).mappings()):
        # Keep the endpoints and sample across the entire range for long histories.
        count = row["sample_count"]
        stride = max(1, ceil((count - 1) / 1199))
        if index % stride == 0 or index == count - 1:
            point = {column.key: row[column.key] for column in columns}
            time = point["recorded_at"]
            if time.tzinfo is None:
                point["recorded_at"] = time.replace(tzinfo=timezone.utc)
            points.append(point)
    return points


def _counter_samples(metric, conditions, since: datetime | None, *, partition=None):
    chronological = {"partition_by": partition, "order_by": (metric.recorded_at, metric.id)}
    latest = {"partition_by": partition, "order_by": (metric.recorded_at.desc(), metric.id.desc())}
    columns = [
        metric.recorded_at, metric.download_bps, metric.upload_bps,
        metric.total_download_bytes, metric.total_upload_bytes,
        func.lag(metric.total_download_bytes).over(**chronological).label("prev_download"),
        func.lag(metric.total_upload_bytes).over(**chronological).label("prev_upload"),
        func.lag(metric.recorded_at).over(**chronological).label("prev_recorded_at"),
        func.row_number().over(**latest).label("newest"),
    ]
    if metric is TrafficMetric:
        columns.extend([
            metric.counter_origin,
            func.lag(metric.counter_origin).over(**chronological).label("prev_origin"),
        ])
    if partition is not None:
        columns.append(partition)
    return _within(select(*columns).where(*conditions), metric, since).subquery()


def _summary(samples):
    row = samples.c
    consecutive = row.recorded_at > row.prev_recorded_at
    if "counter_origin" in row:
        consecutive &= row.counter_origin.is_not_distinct_from(row.prev_origin)
    return select(
        func.sum(case((
            consecutive & (row.total_download_bytes >= row.prev_download),
            row.total_download_bytes - row.prev_download,
        ))).label("download_bytes"),
        func.sum(case((
            consecutive & (row.total_upload_bytes >= row.prev_upload),
            row.total_upload_bytes - row.prev_upload,
        ))).label("upload_bytes"),
        func.max(case((row.newest == 1, row.download_bps))).label("download_bps"),
        func.max(case((row.newest == 1, row.upload_bps))).label("upload_bps"),
        func.max(row.recorded_at).label("recorded_at"),
    )


def traffic_summaries(db: Session, router_id: int, since: datetime | None) -> tuple[dict, list[dict]]:
    wan = TrafficMetric
    wan_conditions = (wan.router_id == router_id, wan.interface_name == "WAN")
    wan_samples = _counter_samples(wan, wan_conditions, since)
    devices = DeviceTrafficMetric
    client_ids = select(NetworkDevice.id).where(NetworkDevice.router_id == router_id)
    client_samples = _counter_samples(devices, (devices.device_id.in_(client_ids),), since, partition=devices.device_id)
    summaries = _summary(client_samples).add_columns(client_samples.c.device_id).group_by(client_samples.c.device_id)
    return dict(db.execute(_summary(wan_samples)).mappings().one()), [dict(row) for row in db.execute(summaries).mappings()]


def traffic_window(db: Session, router_id: int, since: datetime | None, *, device_id: int | None, include_latency: bool) -> dict:
    wan, devices = TrafficMetric, DeviceTrafficMetric
    wan_conditions = (wan.router_id == router_id, wan.interface_name == "WAN")
    wan_totals, device_totals = traffic_summaries(db, router_id, since)
    speed_fields = ("download_bps", "upload_bps")
    return {
        "wan": wan_totals,
        "wan_points": _points(db, wan, wan_conditions, since, speed_fields),
        "devices": device_totals,
        "device_points": _points(db, devices, (devices.device_id == device_id,), since, speed_fields) if device_id else [],
        "latency": _points(
            db, LatencyMetric, (LatencyMetric.router_id == router_id,), since, ("latency_ms", "packet_loss"),
        ) if include_latency else [],
    }
