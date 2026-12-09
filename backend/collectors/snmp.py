import asyncio
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.snmp import SnmpAdapter
from ..models.entities import NetworkInterface, Router
from ..services.router_credentials import read_credentials
from .interface_samples import store_interface_sample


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
    by_index = {row.interface_sample["index"]: row for row in db.scalars(select(NetworkInterface).where(
        NetworkInterface.router_id == router.id,
    )) if row.interface_sample and row.interface_sample.get('source', 'snmp') == 'snmp'}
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
        store_interface_sample(db, row, sample, uptime, now, series, source="snmp")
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
