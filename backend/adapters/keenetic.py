import asyncio
import hashlib
import re

import httpx

from .base import AdapterResult
from .router_web import RouterWebAdapter, RouterWebError, flag, interface_sample, uint


class KeeneticAdapter(RouterWebAdapter):
    protocol = "keenetic"
    label = "KeeneticOS"

    async def _login(self, username, password):
        challenge = await self.client.get("/auth")
        realm = challenge.headers.get("X-NDM-Realm")
        nonce = challenge.headers.get("X-NDM-Challenge")
        if challenge.status_code != 401 or not realm or not nonce:
            raise RouterWebError("прошивка не предоставила поддерживаемый запрос авторизации RCI")
        digest = hashlib.md5(f"{username}:{realm}:{password}".encode(), usedforsecurity=False).hexdigest()
        proof = hashlib.sha256((nonce + digest).encode()).hexdigest()
        await self._request("POST", "/auth", json={"login": username, "password": proof})
        version = await self._json("GET", "/rci/show/version")
        model = version.get("model") or version.get("hw_id")
        if not isinstance(model, str) or not model.strip():
            raise RouterWebError("RCI не вернул модель роутера")
        release = version.get("title") or version.get("release")
        return {"manufacturer": "Keenetic", "model": model, "firmware": release if isinstance(release, str) else None}

    async def _json(self, method, path, **kwargs):
        payload = (await self._request(method, path, **kwargs)).json()
        if not isinstance(payload, dict):
            raise RouterWebError("неожиданный ответ RCI")
        return payload

    async def _read(self, path):
        try:
            return AdapterResult(True, await self._json("GET", f"/rci/show/{path}"))
        except (httpx.HTTPError, RouterWebError, ValueError):
            return AdapterResult(False)

    async def _interface_counters(self, names):
        if not names:
            return {}
        commands = [{"show": {"interface": {"stat": {"name": name}}}} for name in names]
        try:
            response = await self._request("POST", "/rci/", json=commands)
            payload = response.json()
        except (httpx.HTTPError, RouterWebError, ValueError):
            return {}
        if not isinstance(payload, list):
            return {}
        counters = {}
        for name, entry in zip(names, payload):
            for key in ("show", "interface", "stat"):
                entry = entry.get(key) if isinstance(entry, dict) else None
            if isinstance(entry, dict):
                counters[name] = entry
        return counters

    async def get_system_info(self):
        result = await self._read("system")
        seconds = uint((result.data or {}).get("uptime"))
        return AdapterResult(seconds is not None, {"uptime": seconds})

    async def get_interfaces(self):
        result, internet = await asyncio.gather(self._read("interface"), self._read("internet/status"))
        if not result.supported:
            return AdapterResult(False, [])
        items = result.data.get("interface", result.data)
        if not isinstance(items, dict):
            return AdapterResult(False, [])
        interfaces = {}
        for key, interface in items.items():
            if not isinstance(interface, dict) or not any(field in interface for field in ("id", "name", "state", "link")):
                continue
            identifier = interface.get("id") or key
            if isinstance(identifier, str) and re.fullmatch(r"[A-Za-z0-9_.:/@-]{1,64}", identifier):
                interfaces[identifier] = interface
        if not interfaces:
            return AdapterResult(False, [])

        internet_info = internet.data or {}
        gateway = internet_info.get("gateway")
        active = internet_info.get("interface") or (gateway.get("interface") if isinstance(gateway, dict) else None)
        wan = next((name for name, row in interfaces.items()
                    if isinstance(active, str) and active in (name, row.get("name"))), None)
        if not wan:
            wan = next((name for name, row in interfaces.items() if flag(row.get("defaultgw")) is True), None)
        if not wan:
            wan = next((name for name, row in interfaces.items() if row.get("name") == "ISP" or name == "ISP"), None)
        lan = next((name for name, row in interfaces.items() if row.get("name") == "Home" or name == "Home"), None)
        lan = lan or ("Bridge0" if "Bridge0" in interfaces else None)
        roles = {name: role for name, role in ((wan, "WAN"), (lan, "LAN")) if name}
        details = await self._interface_counters(roles)

        rows = []
        for name, interface in interfaces.items():
            link = interface.get("link")
            state = interface.get("state")
            connected = flag(interface.get("connected"))
            status = "down" if "down" in (state, link) else "up" if link == "up" or connected is True else "unknown"
            counters = {**interface, **details.get(name, {})}
            description = interface.get("description") or interface.get("name")
            rows.append(interface_sample(
                name, status, role=roles.get(name), description=description[:255] if isinstance(description, str) else None,
                rx=uint(counters.get("rxbytes")), tx=uint(counters.get("txbytes")), uptime=uint(interface.get("uptime")),
            ))
        return AdapterResult(True, rows)

    async def get_connected_devices(self):
        result = await self._read("ip/hotspot")
        entries = (result.data or {}).get("host")
        if not isinstance(entries, list):
            return AdapterResult(False)
        return AdapterResult(True, [
            {"mac": entry.get("mac"), "name": entry.get("name") or entry.get("hostname"),
             "ip": entry.get("ip"), "online": {"up": True, "down": False}.get(str(entry.get("link")), flag(entry.get("active")))}
            for entry in entries if isinstance(entry, dict)
        ])
