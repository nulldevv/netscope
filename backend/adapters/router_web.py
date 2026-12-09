import asyncio
import ipaddress
import re
import ssl

import httpx

from ..config import get_settings
from .base import AdapterResult, RouterAdapter


LAN_NETWORKS = tuple(ipaddress.ip_network(network) for network in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fc00::/7",
))


def uint(value, *, hexadecimal=False):
    if isinstance(value, str):
        if hexadecimal and re.fullmatch(r"0[xX][0-9a-fA-F]{1,16}", value):
            value = int(value, 16)
        elif re.fullmatch(r"[0-9]{1,20}", value):
            value = int(value)
    return value if type(value) is int and 0 <= value < 2**64 else None


def flag(value):
    return {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}.get(str(value).lower())


def interface_sample(name, status="unknown", *, role=None, description=None, rx=None, tx=None, uptime=None):
    return {
        "name": name, "index": None, "description": description, "status": status, "speed_bps": None,
        "role": role, "input": (rx, 64) if rx is not None else None,
        "output": (tx, 64) if tx is not None else None, "discontinuity": None, "uptime": uptime,
    }


class RouterWebError(Exception):
    pass


class RouterWebAdapter(RouterAdapter):
    label = "Router"

    def __init__(self, host, credentials=None):
        super().__init__(host, credentials)
        self.client: httpx.AsyncClient | None = None
        self.info: dict = {}

    async def connect(self) -> AdapterResult:
        if self.connected:
            return AdapterResult(True, self.info)
        await self.disconnect()
        try:
            address = ipaddress.ip_address(self.host)
            if not address.is_loopback and not any(address in network for network in LAN_NETWORKS):
                raise RouterWebError("требуется локальный IP-адрес роутера")
            username = self.credentials.get("username") or "admin"
            password = self.credentials.get("secret")
            scheme = self.credentials.get("web_scheme") or "http"
            if not password or scheme not in ("http", "https"):
                raise RouterWebError("укажите пароль веб-интерфейса и HTTP или HTTPS")
            port = self.credentials.get("web_port")
            ca_file = get_settings().router_web_ca_file
            verify = ssl.create_default_context(cafile=ca_file) if scheme == "https" and ca_file else True
            self.client = httpx.AsyncClient(
                base_url=httpx.URL(scheme=scheme, host=str(address), port=port),
                verify=verify, timeout=4, trust_env=False, follow_redirects=False,
            )
            self.info = await self._login(username, password)
            self.connected = True
            return AdapterResult(True, self.info)
        except RouterWebError as error:
            return AdapterResult(False, reason=f"{self.label}: {error}")
        except (httpx.HTTPError, ValueError, OSError):
            return AdapterResult(False, reason=f"{self.label}: проверьте IP, веб-порт и сертификат HTTPS")
        finally:
            if not self.connected:
                await self.disconnect()

    async def disconnect(self) -> AdapterResult:
        if self.client is not None:
            await self.client.aclose()
        self.client = None
        self.info = {}
        return await super().disconnect()

    async def _request(self, method, path, **kwargs):
        if self.client is None:
            raise RouterWebError("сессия веб-интерфейса недоступна")
        response = await self.client.request(method, path, **kwargs)
        if response.status_code in (401, 403) or (
            response.is_redirect and "login" in response.headers.get("location", "").lower()
        ):
            self.connected = False
            raise RouterWebError("веб-интерфейс отклонил сессию или учётные данные")
        response.raise_for_status()
        return response

    async def get_device_info(self) -> AdapterResult:
        return AdapterResult(self.connected, self.info)

    async def get_traffic(self) -> AdapterResult:
        interfaces = await self.get_interfaces()
        rows = [row for row in interfaces.data or [] if row["input"] or row["output"]]
        return AdapterResult(bool(rows), rows, interfaces.reason)

    async def get_capabilities(self) -> AdapterResult:
        system, interfaces, devices = await asyncio.gather(
            self.get_system_info(), self.get_interfaces(), self.get_connected_devices(),
        )
        return AdapterResult(True, {
            "system_info": system.supported, "interfaces": interfaces.supported, "connected_devices": devices.supported,
            "traffic": any(row["input"] or row["output"] for row in interfaces.data or []),
        })
