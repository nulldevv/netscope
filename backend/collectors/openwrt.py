import asyncio
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..adapters.openwrt import OpenWrtAdapter
from ..models.entities import NetworkInterface, Router
from ..services.router_credentials import read_credentials
from .interface_samples import store_interface_sample


def _link(row: dict | None) -> str | None:
    return {"up": "Connected", "down": "Disconnected", "dormant": "Connecting"}.get(row["status"]) if row else None


async def collect_openwrt(db: Session, router: Router) -> bool:
    if router.protocol != "openwrt":
        return False
    try:
        credentials = read_credentials(router)
    except ValueError as error:
        router.capabilities = {"openwrt_message": str(error)}
        return False
    adapter = OpenWrtAdapter(router.host, credentials)
    try:
        async with asyncio.timeout(16):
            connected = await adapter.connect()
            if not connected.supported:
                router.capabilities = {"openwrt_message": connected.reason}
                return False
            system, interfaces = await asyncio.gather(adapter.get_system_info(), adapter.get_interfaces())
    except TimeoutError:
        router.capabilities = {"openwrt_message": "OpenWrt: /ubus не ответил вовремя"}
        return False
    finally:
        await adapter.disconnect()

    rows = interfaces.data
    options = router.openwrt_options or {}
    wan_name = options.get("openwrt_wan") or "wan"
    lan_name = options.get("openwrt_lan") or "lan"
    lookup = {row["name"]: row for row in rows}
    wan, lan = lookup.get(wan_name), lookup.get(lan_name)
    message = interfaces.reason or system.reason
    if not message and not wan:
        message = f"OpenWrt: интерфейс WAN «{wan_name}» не найден"

    uptime = (system.data or {}).get("uptime")
    uptime = uptime if type(uptime) is int and 0 <= uptime < 2**63 else None
    if interfaces.supported:
        _store_interfaces(db, router, rows, wan, lan)
    board = connected.data
    if not router.model and isinstance(board.get("model"), str) and board["model"]:
        router.model = board["model"][:120]
    router.capabilities = {
        "openwrt_message": message or "OpenWrt: данные ubus",
        "openwrt_firmware": board.get("firmware") if isinstance(board.get("firmware"), str) else None,
        "openwrt_uptime_seconds": uptime,
        "openwrt_interface_count": len(rows) if interfaces.supported else None,
        "openwrt_active_interfaces": sum(row["status"] == "up" for row in rows) if interfaces.supported else None,
        "openwrt_traffic": bool(wan and (wan["input"] or wan["output"])),
        "openwrt_wan_status": _link(wan), "openwrt_lan_status": _link(lan),
    }
    return True


def _store_interfaces(db: Session, router: Router, rows: list[dict], wan: dict | None, lan: dict | None) -> None:
    previous = {row.name: row for row in db.scalars(select(NetworkInterface).where(
        NetworkInterface.router_id == router.id,
    )) if (row.interface_sample or {}).get("source") == "openwrt"}
    now = datetime.now(timezone.utc)
    for sample in rows:
        row = previous.pop(sample["name"], None)
        if row is None:
            row = NetworkInterface(router_id=router.id, name=sample["name"])
            db.add(row)
        series = "WAN" if sample is wan else "LAN" if sample is lan else f"OpenWrt:{sample['name']}"
        store_interface_sample(db, row, sample, sample["uptime"], now, series, source="openwrt")
    for missing in previous.values():
        missing.status = "unknown"
        missing.interface_sample = {**missing.interface_sample, "identity": None}
