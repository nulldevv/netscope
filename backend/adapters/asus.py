import asyncio
import base64
import re

import httpx

from .base import AdapterResult
from .router_web import RouterWebAdapter, RouterWebError, flag, interface_sample, uint


class AsusAdapter(RouterWebAdapter):
    protocol = "asus"
    label = "ASUSWRT"
    headers = {"User-Agent": "asusrouter-Android-DUTUtil-1.0.0.245"}

    async def _login(self, username, password):
        authorization = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
        response = await self._request("POST", "/login.cgi", headers=self.headers,
                                       data={"login_authorization": authorization})
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        cookie = self.client.cookies.get("asus_token")
        token = cookie or (payload.get("asus_token") if isinstance(payload, dict) else None)
        if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9+/=_-]{1,256}", token):
            raise RouterWebError("вход через login.cgi не прошёл. Проверьте логин и поддержку этого API в прошивке")
        if not cookie:
            self.client.cookies.set("asus_token", token)
        model = (await self._json_hook("nvram_get(productid)")).get("productid")
        if not isinstance(model, str) or not model.strip():
            raise RouterWebError("API не вернул модель ASUS")
        version = (await self._read_json("nvram_get(firmver);nvram_get(buildno)")).data or {}
        firmware = "_".join(version[key] for key in ("firmver", "buildno")
                            if isinstance(version.get(key), str) and version[key])
        return {"manufacturer": "ASUS", "model": model, "firmware": firmware or None}

    async def _hook(self, hook):
        response = await self._request("POST", "/appGet.cgi", headers=self.headers, data={"hook": hook})
        if response.text.lstrip().startswith("<"):
            self.connected = False
            raise RouterWebError("веб-сессия истекла или прошивка не поддерживает appGet.cgi")
        return response

    async def _json_hook(self, hook):
        payload = (await self._hook(hook)).json()
        if not isinstance(payload, dict) or "error_status" in payload:
            raise RouterWebError("appGet.cgi не вернул данные")
        return payload

    async def _read_json(self, hook):
        try:
            return AdapterResult(True, await self._json_hook(hook))
        except (httpx.HTTPError, RouterWebError, ValueError):
            return AdapterResult(False)

    async def get_system_info(self):
        result = await self._read_json("uptime()")
        uptime = (result.data or {}).get("uptime")
        if isinstance(uptime, str):
            match = re.search(r"\((\d{1,19})\s+(?:secs?|seconds?)\b", uptime)
            if match:
                uptime = match[1]
        seconds = uint(uptime)
        return AdapterResult(seconds is not None, {"uptime": seconds})

    async def _wan_status(self):
        try:
            response = await self._hook("wanlink()")
            match = re.search(r"function\s+wanlink_status\(\)\s*\{\s*return\s+([01])\s*;", response.text)
            if match:
                return "up" if match[1] == "1" else "down"
        except (httpx.HTTPError, RouterWebError):
            pass
        return "unknown"

    async def get_interfaces(self):
        result, wan_status = await asyncio.gather(self._read_json("netdev(appobj)"), self._wan_status())
        values = (result.data or {}).get("netdev")
        rows = []
        if isinstance(values, dict):
            names = {key.rsplit("_", 1)[0] for key in values if re.fullmatch(r"[A-Za-z0-9_]{1,64}_(?:rx|tx)", key)}
            for name in sorted(names):
                rows.append(interface_sample(
                    name, wan_status if name == "INTERNET" else "unknown",
                    role={"INTERNET": "WAN", "BRIDGE": "LAN"}.get(name),
                    rx=uint(values.get(f"{name}_rx"), hexadecimal=True),
                    tx=uint(values.get(f"{name}_tx"), hexadecimal=True),
                ))
        if wan_status != "unknown" and not any(row["role"] == "WAN" for row in rows):
            rows.append(interface_sample("INTERNET", wan_status, role="WAN"))
        return AdapterResult(bool(rows), rows)

    async def get_connected_devices(self):
        result = await self._read_json("get_clientlist()")
        entries = (result.data or {}).get("get_clientlist")
        if not isinstance(entries, dict):
            return AdapterResult(False)
        return AdapterResult(True, [
            {"mac": entry.get("mac") or mac, "name": entry.get("nickName") or entry.get("name"),
             "ip": entry.get("ip"), "online": flag(entry.get("isOnline"))}
            for mac, entry in entries.items() if isinstance(entry, dict)
        ])
