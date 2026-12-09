import asyncio
import ipaddress
import re
import ssl

import httpx

from ..config import get_settings
from .base import AdapterResult, RouterAdapter


LAN_NETWORKS = tuple(map(ipaddress.ip_network, ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7")))
ANONYMOUS_SESSION = "0" * 32


class RpcError(Exception):
    pass


def _uint(value, maximum=2**64 - 1) -> int | None:
    return value if type(value) is int and 0 <= value <= maximum else None


def _safe_name(value) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:@-]{1,64}", value):
        return value
    return None


def _build_interfaces(logical: list, devices: dict) -> list[dict]:
    rows = {}
    for item in logical:
        if not isinstance(item, dict) or not (name := _safe_name(item.get("interface"))):
            continue
        up = item.get("up")
        device = _safe_name(item.get("l3_device"))
        detail = devices.get(device, {})
        stats = detail.get("statistics") if isinstance(detail, dict) else None
        rx = _uint(stats.get("rx_bytes")) if isinstance(stats, dict) and up is True else None
        tx = _uint(stats.get("tx_bytes")) if isinstance(stats, dict) and up is True else None
        pending = item.get("pending") is True
        rows[name] = {
            "name": name, "index": None, "description": device, "speed_bps": None,
            "status": "up" if up is True else "dormant" if pending else "down" if up is False else "unknown",
            "counter_identity": device, "uptime": _uint(item.get("uptime")),
            "discontinuity": None,
            "input": (rx, 64) if rx is not None else None, "output": (tx, 64) if tx is not None else None,
        }
    return list(rows.values())


class OpenWrtAdapter(RouterAdapter):
    protocol = "openwrt"

    def __init__(self, host: str, credentials: dict | None = None):
        super().__init__(host, credentials)
        self.client: httpx.AsyncClient | None = None
        self.token = ANONYMOUS_SESSION
        self.sequence = 0
        self.info: dict = {}
        self.interfaces: AdapterResult | None = None

    async def connect(self) -> AdapterResult:
        username, password = self.credentials.get("username"), self.credentials.get("secret")
        scheme = self.credentials.get("openwrt_scheme") or "https"
        address = ipaddress.ip_address(self.host)
        if not address.is_loopback and not any(address in network for network in LAN_NETWORKS):
            return AdapterResult(False, reason="OpenWrt: требуется локальный IP-адрес")
        if scheme not in ("https", "http") or not username or not password:
            return AdapterResult(False, reason="OpenWrt: укажите логин, пароль и HTTP или HTTPS")
        await self.disconnect()
        host = f"[{address}]" if address.version == 6 else str(address)
        settings = get_settings()
        try:
            verify = ssl.create_default_context(cafile=settings.openwrt_ca_file) if scheme == "https" and settings.openwrt_ca_file else True
            self.client = httpx.AsyncClient(
                base_url=f"{scheme}://{host}", verify=verify, trust_env=False, follow_redirects=False,
                timeout=4,
            )
            result = await self._call("session", "login", {"username": username, "password": password, "timeout": 45})
            token = result.get("ubus_rpc_session")
            if not isinstance(token, str) or token == ANONYMOUS_SESSION or not re.fullmatch(r"[0-9a-fA-F]{32}", token):
                raise RpcError("Некорректная сессия rpcd")
            self.token = token
            board = await self._call("system", "board")
            release = board.get("release")
            if not isinstance(release, dict) or str(release.get("distribution")).lower() != "openwrt":
                return AdapterResult(False, reason="system.board не подтвердил OpenWrt")
            self.info = {"model": board.get("model"), "firmware": release.get("version"), "hostname": board.get("hostname")}
            self.connected = True
            return AdapterResult(True, self.info)
        except (RpcError, httpx.HTTPError, ValueError, OSError) as error:
            return AdapterResult(False, reason=self._failure(error))
        finally:
            if not self.connected:
                await self.disconnect()

    async def disconnect(self) -> AdapterResult:
        if self.client is not None:
            await self.client.aclose()
        self.client = None
        self.token = ANONYMOUS_SESSION
        self.interfaces = None
        self.info = {}
        return await super().disconnect()

    @staticmethod
    def _failure(error: Exception) -> str:
        if isinstance(error, RpcError):
            return f"OpenWrt: {error}"
        if isinstance(error, httpx.HTTPStatusError):
            return f"OpenWrt: /ubus вернул HTTP {error.response.status_code}. Проверьте настройки uhttpd."
        return "OpenWrt: не удалось прочитать /ubus. Проверьте адрес, протокол и сертификат HTTPS."

    async def _call(self, service: str, method: str, params: dict | None = None) -> dict:
        assert self.client is not None
        self.sequence += 1
        request_id = self.sequence
        response = await self.client.post("/ubus", json={
            "jsonrpc": "2.0", "id": request_id, "method": "call",
            "params": [self.token, service, method, params or {}],
        })
        response.raise_for_status()
        packet = response.json()
        result = packet.get("result") if isinstance(packet, dict) and packet.get("id") == request_id else None
        if isinstance(result, list) and result and type(result[0]) is int:
            if result[0] == 0 and len(result) == 2 and isinstance(result[1], dict):
                return result[1]
            if result[0] != 0:
                raise RpcError(f"{service}.{method}: код ubus {result[0]}. Проверьте логин и права rpcd.")
        raise RpcError("неожиданный ответ /ubus")

    async def _read(self, service: str, method: str) -> AdapterResult:
        try:
            return AdapterResult(True, await self._call(service, method))
        except (RpcError, httpx.HTTPError, ValueError) as error:
            return AdapterResult(False, reason=self._failure(error))

    async def get_device_info(self) -> AdapterResult:
        return AdapterResult(self.connected, self.info)

    async def get_system_info(self) -> AdapterResult:
        return await self._read("system", "info")

    async def get_interfaces(self) -> AdapterResult:
        if self.interfaces is None:
            logical, devices = await asyncio.gather(
                self._read("network.interface", "dump"), self._read("network.device", "status"),
            )
            items = logical.data.get("interface") if logical.supported else None
            self.interfaces = AdapterResult(
                isinstance(items, list),
                _build_interfaces(items, devices.data or {}) if isinstance(items, list) else [],
                logical.reason or devices.reason,
            )
        return self.interfaces

    async def get_traffic(self) -> AdapterResult:
        interfaces = await self.get_interfaces()
        rows = [row for row in interfaces.data if row["input"] or row["output"]]
        return AdapterResult(bool(rows), rows, interfaces.reason)

    async def get_connected_devices(self) -> AdapterResult:
        return await self._unsupported("get_connected_devices")

    async def get_capabilities(self) -> AdapterResult:
        system, interfaces = await asyncio.gather(self.get_system_info(), self.get_interfaces())
        return AdapterResult(True, {
            "system_info": system.supported, "interfaces": interfaces.supported,
            "traffic": any(row["input"] or row["output"] for row in interfaces.data),
        })
