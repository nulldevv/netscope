import asyncio
import ipaddress
import re

from pysnmp.hlapi.v3arch import asyncio as snmp
from pysnmp.proto import rfc1905

from .base import AdapterResult, RouterAdapter


SYSTEM = "1.3.6.1.2.1.1"
IF_TABLE = "1.3.6.1.2.1.2.2.1"
IF_EXTENDED = "1.3.6.1.2.1.31.1.1.1"
VENDORS = {"11863": "TP-Link", "171": "D-Link"}
ORDINARY = {
    "description": f"{IF_TABLE}.2", "speed": f"{IF_TABLE}.5", "status": f"{IF_TABLE}.8",
    "input32": f"{IF_TABLE}.10", "output32": f"{IF_TABLE}.16",
}
EXTENDED = {
    "name": f"{IF_EXTENDED}.1", "input64": f"{IF_EXTENDED}.6", "output64": f"{IF_EXTENDED}.10",
    "speed_mbps": f"{IF_EXTENDED}.15", "discontinuity": f"{IF_EXTENDED}.19",
}
MISSING = (rfc1905.NoSuchObject, rfc1905.NoSuchInstance, rfc1905.EndOfMibView)
MAX_INTERFACES = 128


def _text(value) -> str | None:
    return value.prettyPrint().strip()[:255] if value is not None else None


def _integer(value) -> int | None:
    try:
        number = int(value)
    except (ValueError, TypeError):
        return None
    return number if number >= 0 else None


def _interface(index: int, values: dict) -> dict:
    description = _text(values.get("description"))
    name = _text(values.get("name")) or description or f"ifIndex {index}"
    status = {1: "up", 2: "down", 3: "testing", 5: "dormant", 6: "not present", 7: "lower layer down"}
    speed = _integer(values.get("speed"))
    speed_mbps = _integer(values.get("speed_mbps"))
    return {
        "index": index, "name": name, "description": description,
        "status": status.get(_integer(values.get("status")), "unknown"),
        "speed_bps": speed_mbps * 1_000_000 if speed_mbps and (speed is None or speed == 2**32 - 1)
        else speed if speed and speed < 2**32 - 1 else None,
        "discontinuity": _integer(values.get("discontinuity")),
        "input": _counter(values, "input"), "output": _counter(values, "output"),
    }


def _counter(values: dict, direction: str) -> tuple[int, int] | None:
    for bits in (64, 32):
        value = _integer(values.get(f"{direction}{bits}"))
        if value is not None and value < 2**bits:
            return value, bits
    return None


class SnmpAdapter(RouterAdapter):
    protocol = "snmp"

    def __init__(self, host: str, credentials: dict | None = None):
        super().__init__(host, credentials)
        self.engine: snmp.SnmpEngine | None = None
        self.info: dict = {}
        self.interface_snapshot: AdapterResult | None = None

    def _auth_data(self):
        if self.version in ("v1", "v2c"):
            community = self.credentials.get("snmp_community")
            if community:
                return snmp.CommunityData(community, mpModel=int(self.version == "v2c"))
            return None
        if self.version == "v3":
            username = self.credentials.get("snmp_user")
            auth_key = self.credentials.get("snmp_auth_key")
            priv_key = self.credentials.get("snmp_privacy_key")
            privacy = self.credentials.get("snmp_use_privacy")
            if privacy is False:
                priv_key = None
            if username and auth_key and len(auth_key.encode()) >= 8 and (not privacy or priv_key) and (not priv_key or len(priv_key.encode()) >= 8):
                auth_protocol = snmp.usmHMAC192SHA256AuthProtocol if self.credentials.get("snmp_auth_protocol") == "sha256" else snmp.usmHMACSHAAuthProtocol
                return snmp.UsmUserData(
                    username, auth_key, priv_key, authProtocol=auth_protocol,
                    privProtocol=snmp.usmAesCfb128Protocol if priv_key else snmp.usmNoPrivProtocol,
                )
        return None

    async def connect(self) -> AdapterResult:
        if self.engine is not None:
            await self.disconnect()
        self.interface_snapshot = None
        self.version = self.credentials.get("snmp_version") or "v2c"
        address = ipaddress.ip_address(self.host)
        if not address.is_private or address.is_multicast or address.is_unspecified:
            return AdapterResult(False, reason="SNMP requires a local IP address")
        self.auth = self._auth_data()
        if self.auth is None:
            return AdapterResult(False, reason="Укажите community или пользователя и ключи SNMPv3. Ключи должны содержать не менее 8 байт.")
        transport = snmp.UdpTransportTarget if address.version == 4 else snmp.Udp6TransportTarget
        self.engine = snmp.SnmpEngine()
        self.target = await transport.create((self.host, 161), timeout=1.5, retries=1)
        uptime_oid = f"{SYSTEM}.3.0"
        uptime = await self._get([uptime_oid])
        ticks = _integer(uptime.get(uptime_oid))
        if ticks is None:
            return AdapterResult(False, reason="SNMP-агент не вернул sysUpTime. Проверьте UDP 161, версию и доступ на чтение.")
        desc_oid, id_oid = f"{SYSTEM}.1.0", f"{SYSTEM}.2.0"
        identification = await self._get([desc_oid, id_oid])
        object_id = _text(identification.get(id_oid))
        parts = object_id.split(".") if object_id else []
        vendor = VENDORS.get(parts[6]) if parts[:6] == ["1", "3", "6", "1", "4", "1"] and len(parts) > 6 else None
        description = _text(identification.get(desc_oid))
        if not vendor and description:
            label = re.search(r"\b(TP|D)[ -]?Link\b", description, re.IGNORECASE)
            if label:
                vendor = f"{label[1].upper()}-Link"
        self.info = {
            "description": description, "object_id": object_id,
            "manufacturer": vendor, "uptime_ticks": ticks,
        }
        self.connected = True
        return AdapterResult(True, self.info)

    async def disconnect(self) -> AdapterResult:
        if self.engine is not None:
            self.engine.close_dispatcher()
            self.engine = None
        return await super().disconnect()

    async def _get(self, oids: list[str]) -> dict:
        errors, status, _index, values = await snmp.get_cmd(
            self.engine, self.auth, self.target, snmp.ContextData(),
            *(snmp.ObjectType(snmp.ObjectIdentity(oid)) for oid in oids), lookupMib=False,
        )
        if errors or status:
            return {}
        return {key.prettyPrint(): value for key, value in values if not isinstance(value, MISSING)}

    async def _indices(self) -> list[int] | None:
        root = f"{IF_TABLE}.1"
        oid = snmp.ObjectType(snmp.ObjectIdentity(root))
        args = (self.engine, self.auth, self.target, snmp.ContextData())
        options = dict(lexicographicMode=False, lookupMib=False, maxRows=MAX_INTERFACES, maxCalls=MAX_INTERFACES)
        walker = snmp.walk_cmd(*args, oid, **options) if self.version == "v1" else snmp.bulk_walk_cmd(*args, 0, 16, oid, **options)
        indices = set()
        async with asyncio.timeout(12):
            async for error, status, _, bindings in walker:
                if error or status:
                    return None
                for key, value in bindings:
                    name = key.prettyPrint()
                    index = _integer(value)
                    if index and name == f"{root}.{index}":
                        indices.add(index)
        return sorted(indices)[:MAX_INTERFACES]

    async def get_device_info(self) -> AdapterResult:
        return AdapterResult(bool(self.info), self.info)

    async def get_interfaces(self) -> AdapterResult:
        if not self.connected:
            return AdapterResult(False, reason="SNMP-агент недоступен")
        if self.interface_snapshot is None:
            self.interface_snapshot = await self._read_interfaces()
        return self.interface_snapshot

    async def _read_interfaces(self) -> AdapterResult:
        try:
            indices = await self._indices()
            if indices is None:
                return AdapterResult(False, reason="SNMP-агент не отдаёт список IF-MIB")
            columns = ORDINARY if self.version == "v1" else ORDINARY | EXTENDED
            interfaces = []
            async with asyncio.timeout(15):
                for offset in range(0, len(indices), 4):
                    batch = indices[offset:offset + 4]
                    values = await self._get([f"{oid}.{index}" for index in batch for oid in columns.values()])
                    if not values and self.version == "v1":
                        # SNMPv1 rejects a whole GET when an optional OID is absent.
                        for column in columns.values():
                            values.update(await self._get([f"{column}.{index}" for index in batch]))
                    for index in batch:
                        fields = {name: values[f"{oid}.{index}"] for name, oid in columns.items() if f"{oid}.{index}" in values}
                        if fields:
                            interfaces.append(_interface(index, fields))
            return AdapterResult(bool(interfaces), interfaces, None if interfaces else "IF-MIB не вернул данные интерфейсов")
        except TimeoutError:
            return AdapterResult(False, reason="SNMP-агент не успел вернуть данные интерфейсов")

    async def get_traffic(self) -> AdapterResult:
        interfaces = await self.get_interfaces()
        if not interfaces.supported:
            return interfaces
        counters = [row for row in interfaces.data if row["input"] is not None or row["output"] is not None]
        return AdapterResult(bool(counters), counters, None if counters else "IF-MIB не вернул счётчики трафика")

    async def get_connected_devices(self) -> AdapterResult:
        return await self._unsupported("get_connected_devices")

    async def get_system_info(self) -> AdapterResult:
        return await self.get_device_info()

    async def get_capabilities(self) -> AdapterResult:
        interfaces = await self.get_interfaces()
        return AdapterResult(True, {
            "system_info": self.connected, "interfaces": interfaces.supported,
            "traffic": any(row["input"] or row["output"] for row in interfaces.data or []),
        })
