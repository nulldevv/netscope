from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class RouterCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    host: str
    manufacturer: str | None = None
    model: str | None = None
    protocol: str = "auto"
    username: str | None = None
    secret: str | None = None
    snmp_version: str | None = None
    snmp_community: str | None = None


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
    last_seen: datetime | None


class RouterConnectionUpdate(BaseModel):
    protocol: str
    username: str | None = None
    secret: str | None = None
    snmp_version: str | None = None
    snmp_community: str | None = None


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
