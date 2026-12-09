from datetime import datetime, timezone
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, Float, ForeignKey, Index, Integer, JSON, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from ..database.session import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Router(Base):
    __tablename__ = "routers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    host: Mapped[str] = mapped_column(String(255), index=True)
    manufacturer: Mapped[str | None] = mapped_column(String(80), nullable=True)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    protocol: Mapped[str] = mapped_column(String(30), default="auto")
    status: Mapped[str] = mapped_column(String(30), default="unknown")
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    snmp_options: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    openwrt_options: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    web_options: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    credentials: Mapped["RouterCredentials | None"] = relationship(back_populates="router", cascade="all, delete-orphan")

    @property
    def username(self) -> str | None:
        return self.credentials.username if self.credentials else None


class RouterCredentials(Base):
    __tablename__ = "router_credentials"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"), unique=True)
    username: Mapped[str | None] = mapped_column(String(120), nullable=True)
    secret_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    snmp_version: Mapped[str | None] = mapped_column(String(10), nullable=True)
    snmp_community_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    snmp_auth_encrypted: Mapped[str | None] = mapped_column(Text)
    snmp_privacy_encrypted: Mapped[str | None] = mapped_column(Text)
    router: Mapped[Router] = relationship(back_populates="credentials")


class NetworkInterface(Base):
    __tablename__ = "network_interfaces"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="unknown")
    speed_mbps: Mapped[float | None] = mapped_column(Float, nullable=True)
    in_octets: Mapped[int | None] = mapped_column(Integer, nullable=True)
    out_octets: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_sample_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    interface_sample: Mapped[dict[str, Any] | None] = mapped_column("snmp_sample", JSON)


class NetworkDevice(Base):
    __tablename__ = "network_devices"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"), index=True)
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    mac_address: Mapped[str | None] = mapped_column(String(32), nullable=True)
    manufacturer: Mapped[str | None] = mapped_column(String(120), nullable=True)
    connection_type: Mapped[str | None] = mapped_column(String(50), nullable=True)
    source: Mapped[str] = mapped_column(String(50), default="unknown")
    hostname: Mapped[str | None] = mapped_column(String(255), nullable=True)
    online: Mapped[bool] = mapped_column(Boolean, default=True)
    first_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TrafficMetric(Base):
    __tablename__ = "traffic_metrics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"), index=True)
    interface_name: Mapped[str] = mapped_column(String(120))
    download_bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    upload_bps: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_download_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_upload_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    counter_origin: Mapped[str | None] = mapped_column(String(80))
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class DeviceTrafficMetric(Base):
    __tablename__ = "device_traffic_metrics"
    __table_args__ = (Index("ix_device_traffic_device_recorded", "device_id", "recorded_at", "id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    device_id: Mapped[int] = mapped_column(ForeignKey("network_devices.id", ondelete="CASCADE"))
    download_bps: Mapped[float | None] = mapped_column(Float)
    upload_bps: Mapped[float | None] = mapped_column(Float)
    total_download_bytes: Mapped[int | None] = mapped_column(BigInteger)
    total_upload_bytes: Mapped[int | None] = mapped_column(BigInteger)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class LatencyMetric(Base):
    __tablename__ = "latency_metrics"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"), index=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    packet_loss: Mapped[float | None] = mapped_column(Float, nullable=True)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class NetworkEvent(Base):
    __tablename__ = "network_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int | None] = mapped_column(ForeignKey("routers.id", ondelete="SET NULL"), nullable=True)
    event_type: Mapped[str] = mapped_column(String(60))
    severity: Mapped[str] = mapped_column(String(20), default="INFO")
    message: Mapped[str] = mapped_column(Text)
    acknowledged: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class TelegramSettings(Base):
    __tablename__ = "telegram_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    bot_token_encrypted: Mapped[str] = mapped_column(Text)
    chat_id: Mapped[str] = mapped_column(String(32))
    last_event_id: Mapped[int] = mapped_column(Integer, default=0)
    last_sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(200))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease: Mapped[str | None] = mapped_column(String(32))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_update_id: Mapped[int | None] = mapped_column(BigInteger)
    last_update_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    device_alerts_after: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class ConnectivityIncident(Base):
    __tablename__ = "connectivity_incidents"
    __table_args__ = (
        Index("ux_incident_active_target", "target", unique=True,
              sqlite_where=text("ended_at IS NULL"), postgresql_where=text("ended_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target: Mapped[str] = mapped_column(String(80))
    scope: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(120))
    router_id: Mapped[int | None] = mapped_column(ForeignKey("routers.id", ondelete="SET NULL"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_reason: Mapped[str | None] = mapped_column(String(20))


class Alert(Base):
    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    event_type: Mapped[str] = mapped_column(String(60))
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MonitoringSession(Base):
    __tablename__ = "monitoring_sessions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    router_id: Mapped[int] = mapped_column(ForeignKey("routers.id", ondelete="CASCADE"))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="running")


class UserSettings(Base):
    __tablename__ = "user_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    collection_interval_seconds: Mapped[int] = mapped_column(Integer, default=30)
    dashboard_refresh_seconds: Mapped[int] = mapped_column(Integer, default=5)
    history_retention_days: Mapped[int] = mapped_column(Integer, default=30)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
