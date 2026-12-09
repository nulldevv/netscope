import asyncio
import re

import httpx
from sqlalchemy import select

from backend.adapters.xiaomi import XiaomiMiWiFiAdapter
from backend.database.session import SessionLocal
from backend.models.entities import Router
from backend.services.router_credentials import read_credentials


class MiWiFiVpn(XiaomiMiWiFiAdapter):
    async def call(self, endpoint, method="GET", **kwargs):
        try:
            payload = await self._json(method, f";stok={self.token}/api/{endpoint}", **kwargs)
        except (ValueError, httpx.HTTPError):
            raise ValueError(f"MiWiFi не ответил на {endpoint}.") from None
        if payload.get("code") != 0:
            raise ValueError(f"MiWiFi отклонил операцию {endpoint}.")
        return payload

    async def configure(self, listen_ip, password, gateway_mac, devices):
        profiles = await self.call("xqsystem/vpn")
        status = await self.call("xqsystem/vpn_status")
        smart = (await self.call("misystem/smartvpn_info"))["info"]
        saved = [row for row in profiles["list"] if row.get("oname") == "NetScope"]
        if len(saved) > 1:
            raise ValueError("В MiWiFi есть несколько профилей NetScope. Оставьте только нужный.")
        saved = saved[0] if saved else {}
        identifier = saved.get("id")
        current = (profiles.get("current") or {}).get("id")
        active = str(status.get("status")) in ("0", "1") and not status.get("errcode")
        if active and (not identifier or current != identifier):
            raise ValueError("Активен другой VPN-профиль MiWiFi. Отключите его перед переключением.")

        desired = {"oname": "NetScope", "proto": "l2tp", "server": listen_ip,
                   "username": "netscope", "password": password}
        update = any(saved.get(key) != value for key, value in desired.items())
        existing = {str(mac).upper() for mac in (smart.get("mlist") or [])}
        device_mode = str(smart.get("switch")) == "1" and str(smart.get("mode")) == "2"
        if gateway_mac in existing or gateway_mac in devices:
            raise ValueError("Уберите MAC компьютера со шлюзом из Smart VPN, чтобы избежать петли.")
        if not devices and (not device_mode or not existing):
            raise ValueError("Укажите MAC нужного устройства через --device, чтобы настроить Smart VPN.")
        missing = sorted(devices - existing)
        reconfigure = update or not device_mode or bool(missing)

        if active and reconfigure:
            await self.disconnect_vpn(identifier)
            active = False
        if update:
            if identifier:
                desired["id"] = identifier
            await self.call("xqsystem/set_vpn", "POST", data=desired)
            candidates = (await self.call("xqsystem/vpn"))["list"]
            saved = next((row for row in candidates if row.get("oname") == "NetScope"
                          and row.get("server") == listen_ip), {})
            identifier = saved.get("id")
        if not identifier:
            raise ValueError("MiWiFi не вернул сохранённый профиль NetScope.")
        if not device_mode:
            await self.call("misystem/smartvpn_switch", params={"enable": 1, "mode": 2})
        if missing:
            await self.call("misystem/smartvpn_mac", "POST", data={"macs": ",".join(missing), "opt": 0})
        if reconfigure:
            smart = (await self.call("misystem/smartvpn_info"))["info"]
            actual = {str(mac).upper() for mac in (smart.get("mlist") or [])}
            if (str(smart.get("switch")) != "1" or str(smart.get("mode")) != "2"
                    or not actual or gateway_mac in actual or devices - actual):
                raise ValueError("Не удалось подтвердить настройки Smart VPN на MiWiFi.")
        if not active:
            await self.call("xqsystem/vpn_switch", params={"id": identifier, "conn": 1})
        return identifier

    async def disconnect_vpn(self, identifier):
        await self.call("xqsystem/vpn_switch", params={"id": identifier, "conn": 0})
        for _ in range(15):
            status = await self.call("xqsystem/vpn_status")
            if str(status.get("status")) in ("2", "3", "4"):
                return
            await asyncio.sleep(1)
        raise ValueError("MiWiFi не завершил отключение профиля NetScope.")

    async def retry_connection(self, identifier):
        current = (await self.call("xqsystem/vpn")).get("current") or {}
        if current.get("id") != identifier:
            raise ValueError("В MiWiFi выбран другой VPN-профиль.")
        status = await self.call("xqsystem/vpn_status")
        if str(status.get("status")) in ("0", "1"):
            await self.disconnect_vpn(identifier)
        await self.call("xqsystem/vpn_switch", params={"id": identifier, "conn": 1})

    async def vpn_connected(self, identifier):
        status = await self.call("xqsystem/vpn_status")
        if str(status.get("status")) != "0" or status.get("errcode"):
            return False
        current = (await self.call("xqsystem/vpn")).get("current") or {}
        return current.get("id") == identifier


def open_miwifi(router_ip):
    with SessionLocal() as db:
        routers = db.scalars(select(Router).where(Router.host == router_ip))
        for router in routers:
            if router.protocol in ("xiaomi", "auto") and router.credentials and router.credentials.secret_encrypted:
                return MiWiFiVpn(router_ip, read_credentials(router))
    raise ValueError("Сохраните пароль админки этого роутера в NetScope → Routers → Xiaomi MiWiFi.")


def device_mac(value):
    value = value.replace("-", ":").upper()
    if not re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", value):
        raise ValueError("Ожидается MAC-адрес устройства, например 12:34:56:78:9A:BC.")
    return value
