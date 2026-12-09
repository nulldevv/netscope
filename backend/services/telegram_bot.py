"""Read commands exclusively from the private chat linked in NetScope."""

import asyncio
import logging
import re
import subprocess
from collections import deque
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from time import monotonic

from sqlalchemy import func, select, update

from gateway.regions import list_regions, switch_region

from ..database import SessionLocal
from ..models.entities import NetworkDevice, NetworkEvent, Router, TelegramSettings
from .telegram import CONFIG_ID, TelegramError, bot_api, bot_client, bot_token, send_message
from .telemetry import traffic_summaries


logger = logging.getLogger(__name__)
PAIRING_CODES = deque(maxlen=256)
UPDATES_LOCK = asyncio.Lock()
MENU = {"keyboard": [["/stats", "/devices"], ["/traffic", "/vpn"], ["/mute", "/unmute"]],
        "resize_keyboard": True}
HELP = (
    "NetScope\n/stats — состояние роутеров и число устройств\n/devices — устройства в сети\n"
    "/traffic — трафик WAN и устройств за 24 часа\n/vpn — выбрать регион\n"
    "/mute и /unmute — отключить или включить уведомления об устройствах"
)


def pairing_chats(token, code):
    key = sha256(token.encode()).digest()
    now = monotonic()
    return {chat for created, digest, seen_code, chat in PAIRING_CODES
            if digest == key and seen_code == code and now - created < 600}


def private_message(item):
    message = item.get("message") if isinstance(item, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("text"), str):
        return None
    chat, sender = message.get("chat"), message.get("from")
    if (isinstance(chat, dict) and chat.get("type") == "private" and type(chat.get("id")) is int
            and isinstance(sender, dict) and sender.get("id") == chat["id"] and not sender.get("is_bot")):
        return str(chat["id"]), message
    return None


def describe_network(db, command):
    if command == "/devices":
        ready = NetworkDevice.online.is_(True)
        count = db.scalar(select(func.count()).where(ready))
        devices = db.execute(select(NetworkDevice, Router.name).join(Router).where(ready)
                             .order_by(NetworkDevice.last_seen.desc()).limit(20))
        lines = [f"{device.name or device.hostname or device.mac_address or 'Без имени'} · "
                 f"{device.ip_address or 'без IP'} · {name}" for device, name in devices]
        return "\n".join([f"Устройства в сети · {count}", *lines, *(["Показаны первые 20."] if count > 20 else [])])

    routers = list(db.scalars(select(Router).order_by(Router.id).limit(10)))
    if not routers:
        return "Добавьте роутер в NetScope."
    if command == "/stats":
        counts = dict(db.execute(select(NetworkDevice.router_id, func.count())
                                 .where(NetworkDevice.online.is_(True)).group_by(NetworkDevice.router_id)).all())
        labels = {"online": "в сети", "offline": "недоступен", "unknown": "статус неизвестен"}
        return "\n".join(["Роутеры NetScope", *(
            f"{router.name} · {labels.get(router.status, router.status)} · устройств в сети {counts.get(router.id, 0)}"
            for router in routers
        )])

    lines = ["Трафик за последние 24 часа"]
    since = datetime.now(timezone.utc) - timedelta(days=1)
    for router in routers:
        wan, rows = traffic_summaries(db, router.id, since)
        lines.append(f"{router.name} · WAN {traffic_volume(wan)}")
        devices = {device.id: device for device in db.scalars(
            select(NetworkDevice).where(NetworkDevice.router_id == router.id)
        )}
        top = sorted(rows, key=lambda row: (row["download_bytes"] or 0) + (row["upload_bytes"] or 0), reverse=True)
        for row in top[:3]:
            device = devices.get(row["device_id"])
            if device and any(row[key] is not None for key in ("download_bytes", "upload_bytes")):
                lines.append(f"  {device.name or device.ip_address or device.mac_address or 'Без имени'} · {traffic_volume(row)}")
    return "\n".join(lines)


def traffic_volume(row):
    def mib(value):
        return f"{value / (1024 ** 2):.1f} МиБ" if value is not None else "нет данных"
    return f"↓ {mib(row.get('download_bytes'))} / ↑ {mib(row.get('upload_bytes'))}"


def utc(value):
    return value.replace(tzinfo=timezone.utc) if value and not value.tzinfo else value


def binding(settings):
    return (TelegramSettings.id == CONFIG_ID, TelegramSettings.chat_id == settings.chat_id,
            TelegramSettings.bot_token_encrypted == settings.bot_token_encrypted)


async def respond(client, token, settings, command, argument, session_factory):
    chat = settings.chat_id
    keyboard = None
    if command in ("/start", "/help"):
        text, keyboard = HELP, MENU
    elif command in ("/stats", "/devices", "/traffic"):
        def report():
            with session_factory() as db:
                return describe_network(db, command)
        text = await asyncio.to_thread(report) if session_factory is SessionLocal else report()
    elif command in ("/mute", "/unmute"):
        with session_factory() as db:
            enabled = command == "/unmute"
            cutoff = db.scalar(select(func.coalesce(func.max(NetworkEvent.id), 0))) if enabled else -1
            condition = TelegramSettings.device_alerts_after < 0 if enabled else TelegramSettings.device_alerts_after >= 0
            db.execute(update(TelegramSettings).where(*binding(settings), condition).values(device_alerts_after=cutoff))
            db.commit()
        text = f"Уведомления об устройствах {'включены' if enabled else 'отключены'}."
    elif command == "/vpn":
        try:
            if argument:
                labels = {code: label for code, label, _ in list_regions()}
                if argument not in labels:
                    raise ValueError("Регион не найден. Откройте /vpn.")
                await send_message(client, token, chat, f"Выбран регион · {labels[argument]}. Проверяю подключение.")
                text = await asyncio.to_thread(switch_region, argument)
                keyboard = MENU
            else:
                regions = list_regions()
                text = "\n".join(["Выберите регион VPN", *(
                    f"/vpn {code} · {label}{' · текущий' if active else ''}" for code, label, active in regions
                )])
                keyboard = {"keyboard": [[f"/vpn {code}"] for code, _, _ in regions] + [["/help"]],
                            "resize_keyboard": True, "one_time_keyboard": True}
        except ValueError as exc:
            text = str(exc)
        except (OSError, subprocess.SubprocessError):
            text = "Не удалось связаться с VPN-шлюзом. Проверьте NetScope на ПК."
    else:
        return
    await send_message(client, token, chat, text[:3900], keyboard)


async def poll_commands(client, session_factory=SessionLocal):
    with session_factory() as db:
        settings = db.get(TelegramSettings, CONFIG_ID)
    if settings is None:
        return
    token = bot_token(settings.bot_token_encrypted)
    now = datetime.now(timezone.utc)
    cursor = settings.last_update_id
    if not settings.last_update_at or now - utc(settings.last_update_at) >= timedelta(days=6):
        cursor = None
    payload = {"timeout": 4, "limit": 25, "allowed_updates": ["message"]}
    if cursor is not None:
        payload["offset"] = cursor + 1
    async with UPDATES_LOCK:
        items = await bot_api(client, token, "getUpdates", payload)
    if not isinstance(items, list):
        return
    last = settings.last_update_id
    for item in items:
        update_id = item.get("update_id") if isinstance(item, dict) else None
        if type(update_id) is not int or (cursor is not None and update_id <= cursor):
            continue
        with session_factory() as db:
            claimed = db.execute(update(TelegramSettings).where(
                *binding(settings), TelegramSettings.last_update_id == last,
            ).values(last_update_id=update_id, last_update_at=now))
            db.commit()
            if not claimed.rowcount:
                return
        last = cursor = update_id
        incoming = private_message(item)
        if incoming is None:
            continue
        chat, message = incoming
        command, _, argument = message["text"].strip().partition(" ")
        command = command.split("@", 1)[0].lower()
        argument = argument.strip()
        date = message.get("date")
        if type(date) is not int or not -30 <= now.timestamp() - date < 600:
            continue
        if command == "/start" and re.fullmatch(r"[a-f0-9]{12}", argument):
            PAIRING_CODES.append((monotonic(), sha256(token.encode()).digest(), argument, chat))
        if chat == settings.chat_id:
            await respond(client, token, settings, command, argument, session_factory)


async def command_loop():
    async with bot_client() as client:
        while True:
            delay = 1
            try:
                await poll_commands(client)
            except TelegramError as exc:
                delay = min(60, exc.retry_after)
                logger.warning("Telegram command polling: %s", exc)
            except Exception as exc:
                delay = 5
                logger.error("Telegram command cycle failed (%s)", type(exc).__name__)
            await asyncio.sleep(delay)
