import hashlib
import ipaddress
import re
import secrets
import time

import httpx

from .base import AdapterResult, RouterAdapter


class XiaomiMiWiFiAdapter(RouterAdapter):
    protocol = "xiaomi"

    def __init__(self, host: str, credentials: dict | None = None):
        super().__init__(host, credentials)
        self.client: httpx.AsyncClient | None = None
        self.token: str | None = None
        self.info: dict = {}

    async def connect(self) -> AdapterResult:
        if self.connected:
            return AdapterResult(True, self.info)
        address = ipaddress.ip_address(self.host)
        if address.version != 4 or not address.is_private or address.is_loopback or address.is_link_local or address.is_unspecified:
            return AdapterResult(False, reason="MiWiFi requires a private LAN IPv4 address")
        await self.disconnect()
        self.client = httpx.AsyncClient(
            base_url=f"http://{address}/cgi-bin/luci/",
            timeout=4, follow_redirects=False, trust_env=False,
        )
        try:
            info = await self._json("GET", "api/xqsystem/init_info")
            hardware = info.get("hardware")
            model = info.get("model")
            if info.get("code") != 0 or not (
                isinstance(model, str) and model.startswith("xiaomi.router.")
                or isinstance(hardware, str) and hardware and "inited" in info
            ):
                return AdapterResult(False, reason="MiWiFi firmware was not detected")
            self.info = {"model": hardware or model, "firmware": info.get("romversion")}
            password = self.credentials.get("secret")
            if not password:
                return AdapterResult(False, self.info, "Enter the MiWiFi web administration password")
            page = await self.client.get("web")
            page.raise_for_status()
            key = re.search(r"\b(?:key|k\s+e\s+y)\s*[:=]\s*['\"]([^'\"]+)", page.text, re.I)
            device = re.search(r"\b(?:deviceId|d\s+e\s+v\s+i\s+c\s+e\s+I\s+d)\s*[:=]\s*['\"]([^'\"]+)", page.text, re.I)
            if not key or not device:
                return AdapterResult(False, self.info, "This firmware's MiWiFi login form is unsupported")
            nonce = f"0_{device[1]}_{int(time.time())}_{secrets.randbelow(10000)}"
            digest = hashlib.sha256 if str(info.get("newEncryptMode")) == "1" else hashlib.sha1
            password_hash = digest((nonce + digest((password + key[1]).encode()).hexdigest()).encode()).hexdigest()
            reply = await self._json("POST", "api/xqsystem/login", data={
                "username": "admin", "password": password_hash, "logtype": "2", "nonce": nonce,
            })
            token = reply.get("token")
            if reply.get("code") != 0 or not isinstance(token, str) or not re.fullmatch(r"[a-fA-F0-9]{32,128}", token):
                return AdapterResult(False, self.info, "MiWiFi rejected the login. Check the web administration password.")
            self.token = token
            self.connected = True
            return AdapterResult(True, self.info)
        except (httpx.HTTPError, ValueError):
            return AdapterResult(False, self.info, "MiWiFi web interface did not return a compatible response")
        finally:
            if not self.connected:
                await self.disconnect()

    async def disconnect(self) -> AdapterResult:
        if self.client is not None:
            await self.client.aclose()
        self.client = None
        self.token = None
        return await super().disconnect()

    async def _json(self, method: str, path: str, **kwargs) -> dict:
        assert self.client is not None
        response = await self.client.request(method, path, **kwargs)
        if response.status_code in (401, 403) and self.connected:
            self.connected = False
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Expected a MiWiFi response object")
        return payload

    async def _read(self, path: str) -> AdapterResult:
        if not self.connected:
            return AdapterResult(False, reason="MiWiFi session is unavailable")
        try:
            payload = await self._json("GET", f";stok={self.token}/api/{path}")
        except (httpx.HTTPError, ValueError):
            return AdapterResult(False, reason="MiWiFi endpoint did not return a compatible response")
        if payload.get("code") in (401, 403, "401", "403"):
            self.connected = False
        if payload.get("code") != 0:
            return AdapterResult(False, reason="MiWiFi endpoint is unavailable on this session or firmware")
        return AdapterResult(True, payload)

    async def get_device_info(self) -> AdapterResult:
        return AdapterResult(bool(self.info), self.info)

    async def get_system_info(self) -> AdapterResult:
        return await self._read("misystem/status")

    async def get_interfaces(self) -> AdapterResult:
        wan = await self._read("xqnetwork/pppoe_status")
        statuses = {"1": "Connecting", "2": "Connected", "3": "Connection failed", "4": "Disconnected"}
        wan_status = statuses.get(str(wan.data.get("status"))) if wan.supported else None
        if wan_status is None and self.connected:
            result = await self._read("xqnetwork/get_wan_status")
            if result.supported:
                ipv4, ipv6 = result.data.get("ipv4"), result.data.get("ipv6")
                if isinstance(ipv4, dict):
                    wan_status = statuses.get(str(ipv4.get("status")))
                wan6 = ipv6.get("wan6_info") if isinstance(ipv6, dict) else None
                if isinstance(wan6, dict) and wan6.get("up") is True:
                    wan_status = "Connected"
        information = await self._read("xqsystem/information")
        lan = information.data.get("lan") if information.supported else None
        lan_status = None
        if isinstance(lan, dict):
            lan_status = {
                "1": "Enabled", "0": "Disabled", "True": "Enabled", "False": "Disabled",
            }.get(str(lan.get("status")))
        return AdapterResult(
            bool(wan_status or lan_status), {"wan_status": wan_status, "lan_status": lan_status},
        )

    async def get_traffic(self) -> AdapterResult:
        status = await self.get_system_info()
        if status.supported and isinstance(status.data.get("wan"), dict):
            return AdapterResult(True, status.data["wan"])
        return AdapterResult(False, reason="MiWiFi WAN counters are unavailable")

    async def get_connected_devices(self) -> AdapterResult:
        result = await self._read("misystem/devicelist")
        if result.supported and isinstance(result.data.get("list"), list):
            return AdapterResult(True, result.data["list"])
        return AdapterResult(False, reason="MiWiFi device list is unavailable")

    async def get_capabilities(self) -> AdapterResult:
        system = await self.get_system_info()
        devices = await self.get_connected_devices()
        wan = system.data.get("wan") if system.supported else None
        return AdapterResult(True, {
            "system_info": system.supported,
            "connected_devices": devices.supported,
            "traffic": isinstance(wan, dict) and any(wan.get(key) is not None for key in ("download", "upload")),
        })
