from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class SnmpSettings(BaseModel):
    snmp_version: Literal["v1", "v2c", "v3"] | None = None
    snmp_community: str | None = None
    snmp_user: str | None = None
    snmp_auth_key: str | None = None
    snmp_privacy_key: str | None = None
    snmp_auth_protocol: Literal["sha1", "sha256"] | None = None
    snmp_use_privacy: bool | None = None
    snmp_wan: str | None = Field(default=None, max_length=255)
    snmp_lan: str | None = Field(default=None, max_length=255)


class MonitoringProtocolSettings(SnmpSettings):
    openwrt_scheme: Literal["http", "https"] | None = None
    openwrt_wan: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:@-]+$")
    openwrt_lan: str | None = Field(default=None, min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_.:@-]+$")
    web_scheme: Literal["http", "https"] | None = None
    web_port: int | None = Field(default=None, ge=1, le=65535)


class RouterCreate(MonitoringProtocolSettings):
    name: str = Field(min_length=1, max_length=120)
    host: str
    manufacturer: str | None = None
    model: str | None = None
    protocol: str = "auto"
    username: str | None = None
    secret: str | None = None


class RouterRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str
    host: str
    manufacturer: str | None
    model: str | None
    protocol: str
    status: str
    capabilities: dict[str, Any]
    snmp_options: dict[str, Any] | None
    openwrt_options: dict[str, Any] | None
    web_options: dict[str, Any] | None
    username: str | None
    last_seen: datetime | None


class RouterConnectionUpdate(MonitoringProtocolSettings):
    protocol: str
    username: str | None = None
    secret: str | None = None


class DeviceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    name: str | None
    ip_address: str | None
    mac_address: str | None
    manufacturer: str | None
    connection_type: str | None
    source: str
    hostname: str | None
    online: bool
    first_seen: datetime
    last_seen: datetime


class EventRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event_type: str
    severity: str
    message: str
    acknowledged: bool
    created_at: datetime


class SettingsRead(BaseModel):
    collection_interval_seconds: int
    dashboard_refresh_seconds: int
    history_retention_days: int


class TestConnectionResponse(BaseModel):
    protocol: str
    supported: bool
    reason: str | None = None
