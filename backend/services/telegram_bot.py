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
UPDATE_TYPES = ["message", "callback_query"]
COMMANDS = {
    "menu": "Открыть меню NetScope", "stats": "Статистика сети", "devices": "Устройства онлайн",
    "traffic": "Расход за 24 часа", "vpn": "Выбрать регион VPN", "alerts": "Настроить уведомления",
}
HOME = "NetScope\nВыберите раздел."
vpn_job: asyncio.Task | None = None


def buttons(*rows):
    return {"inline_keyboard": [[{"text": label, "callback_data": action} for label, action in row] for row in rows]}


MENU = buttons((("Статистика", "stats"), ("Устройства", "devices")),
               (("Трафик", "traffic"), ("VPN", "vpn")), (("Уведомления", "alerts"),))
BACK = (("‹ Меню", "menu"),)


def pairing_chats(token, code):
    key = sha256(token.encode()).digest()
    now = monotonic()
    return {chat for created, digest, seen_code, chat in PAIRING_CODES
            if digest == key and seen_code == code and now - created < 600}


def private_chat(chat, sender):
    if (isinstance(chat, dict) and chat.get("type") == "private" and type(chat.get("id")) is int
            and isinstance(sender, dict) and sender.get("id") == chat["id"] and not sender.get("is_bot")):
        return str(chat["id"])
    return None


def private_message(item):
    message = item.get("message") if isinstance(item, dict) else None
    if not isinstance(message, dict) or not isinstance(message.get("text"), str):
        return None
    chat = private_chat(message.get("chat"), message.get("from"))
    return (chat, message) if chat else None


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


async def register_commands(client, token, chat):
    await bot_api(client, token, "setMyCommands", {
        "scope": {"type": "chat", "chat_id": int(chat)},
        "commands": [{"command": command, "description": description} for command, description in COMMANDS.items()],
    })


async def show(client, token, chat, text, keyboard, message_id=None):
    text = text[:3900]
    if message_id is not None:
        try:
            await bot_api(client, token, "editMessageText", {
                "chat_id": chat, "message_id": message_id, "text": text, "reply_markup": keyboard,
                "link_preview_options": {"is_disabled": True},
            })
            return
        except TelegramError as exc:
            if exc.code != 400:
                raise
    await send_message(client, token, chat, text, keyboard)


async def open_menu(client, token, chat):
    notice = None
    try:
        notice = await send_message(client, token, chat, "Открываю меню NetScope.", {"remove_keyboard": True})
    except TelegramError:
        pass
    await show(client, token, chat, HOME, MENU)
    try:
        if isinstance(notice, dict) and type(notice.get("message_id")) is int:
            await bot_api(client, token, "deleteMessage", {"chat_id": chat, "message_id": notice["message_id"]})
        await register_commands(client, token, chat)
    except TelegramError as exc:
        logger.warning("Telegram menu setup: %s", exc)


async def finish_switch(client, token, settings, code, factory, message_id):
    try:
        text = await asyncio.to_thread(switch_region, code)
    except ValueError as exc:
        text = str(exc)
    except (OSError, subprocess.SubprocessError):
        text = "Не удалось связаться с VPN-шлюзом. Проверьте NetScope на ПК."
    for attempt in range(3):
        with factory() as db:
            if db.scalar(select(TelegramSettings.id).where(*binding(settings))) is None:
                return
        try:
            keyboard = buttons((("Регионы VPN", "vpn"),), BACK)
            await show(client, token, settings.chat_id, text, keyboard, message_id)
            return
        except TelegramError as exc:
            if exc.code in (400, 401, 403) or attempt == 2:
                logger.warning("Telegram could not send VPN switch result: %s", exc)
                return
            await asyncio.sleep(exc.retry_after)


async def respond(client, token, settings, command, argument, session_factory, message_id=None):
    global vpn_job
    chat = settings.chat_id
    keyboard = buttons(BACK)
    if command in ("/start", "/menu", "/help"):
        if message_id is None:
            await open_menu(client, token, chat)
        else:
            await show(client, token, chat, HOME, MENU, message_id)
        return
    elif command in ("/stats", "/devices", "/traffic"):
        def report():
            with session_factory() as db:
                return describe_network(db, command)
        text = await asyncio.to_thread(report) if session_factory is SessionLocal else report()
        keyboard = buttons((("Обновить", command[1:]),), BACK)
    elif command in ("/alerts", "/mute", "/unmute"):
        with session_factory() as db:
            if command != "/alerts":
                unmute = command == "/unmute"
                condition = TelegramSettings.device_alerts_after < 0 if unmute else TelegramSettings.device_alerts_after >= 0
                cutoff = db.scalar(select(func.coalesce(func.max(NetworkEvent.id), 0))) if unmute else -1
                db.execute(update(TelegramSettings).where(*binding(settings), condition).values(device_alerts_after=cutoff))
                db.commit()
            value = db.scalar(select(TelegramSettings.device_alerts_after).where(*binding(settings)))
            if value is None:
                return
            enabled = value >= 0
        text = f"Уведомления об устройствах {'включены' if enabled else 'отключены'}."
        toggle = ("Выключить", "mute") if enabled else ("Включить", "unmute")
        keyboard = buttons((toggle,), BACK)
    elif command == "/vpn":
        try:
            regions = list_regions()
            if argument:
                selected = next(((label, active) for code, label, active in regions if code == argument), None)
                if selected is None:
                    raise ValueError("Регион не найден. Откройте /vpn.")
                label, active = selected
                keyboard = buttons((("Регионы VPN", "vpn"),), BACK)
                if vpn_job is not None and not vpn_job.done():
                    text = "Переключение VPN уже выполняется."
                elif active:
                    text = f"Текущий регион · {label}"
                else:
                    notice = await send_message(client, token, chat, f"Проверяю регион · {label}.")
                    progress_message = notice.get("message_id") if isinstance(notice, dict) else None
                    vpn_job = asyncio.create_task(finish_switch(
                        client, token, settings, argument, session_factory, progress_message,
                    ))
                    return
            else:
                active = next((label for _, label, current in regions if current), None)
                text = f"Регион VPN · {active}" if active else "Выберите регион VPN."
                choices = [(f"✓ {label}" if current else label, f"region:{code}") for code, label, current in regions]
                rows = [choices[index:index + 2] for index in range(0, len(choices), 2)]
                keyboard = buttons(*rows, BACK)
        except ValueError as exc:
            text = str(exc)
        except (OSError, subprocess.SubprocessError):
            text = "Не удалось связаться с VPN-шлюзом. Проверьте NetScope на ПК."
    else:
        text, keyboard = "Команда не найдена. Выберите раздел.", MENU
    await show(client, token, chat, text, keyboard, message_id)


async def handle_update(client, token, settings, item, session_factory):
    incoming = private_message(item)
    if incoming is not None:
        chat, message = incoming
        parts = message["text"].strip().split(maxsplit=1)
        if not parts or not parts[0].startswith("/"):
            return
        command = parts[0].split("@", 1)[0].lower()
        argument = parts[1] if len(parts) == 2 else ""
        date = message.get("date")
        recent = type(date) is int and -30 <= datetime.now(timezone.utc).timestamp() - date < 600
        if recent and command == "/start" and re.fullmatch(r"[a-f0-9]{12}", argument):
            PAIRING_CODES.append((monotonic(), sha256(token.encode()).digest(), argument, chat))
        if chat == settings.chat_id:
            if not recent and (command in ("/mute", "/unmute") or command == "/vpn" and argument):
                await show(client, token, chat, "Команда устарела. Выберите действие в меню.", MENU)
            else:
                await respond(client, token, settings, command, argument, session_factory)
        return

    callback = item.get("callback_query")
    if not isinstance(callback, dict) or not isinstance(callback.get("message"), dict):
        return
    message = callback["message"]
    chat = private_chat(message.get("chat"), callback.get("from"))
    action, callback_id, message_id = callback.get("data"), callback.get("id"), message.get("message_id")
    if chat != settings.chat_id or not isinstance(action, str) or not isinstance(callback_id, str) or type(message_id) is not int:
        return
    try:
        await bot_api(client, token, "answerCallbackQuery", {"callback_query_id": callback_id})
    except TelegramError as exc:
        if exc.code != 400:
            raise
    if action.startswith("region:"):
        await respond(client, token, settings, "/vpn", action.removeprefix("region:"), session_factory, message_id)
    elif action in COMMANDS or action in ("mute", "unmute"):
        await respond(client, token, settings, f"/{action}", "", session_factory, message_id)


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
    payload = {"timeout": 4, "limit": 25, "allowed_updates": UPDATE_TYPES}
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
            if db.scalar(select(TelegramSettings.id).where(
                *binding(settings), TelegramSettings.last_update_id == last,
            )) is None:
                return
        try:
            await handle_update(client, token, settings, item, session_factory)
        except TelegramError as exc:
            if exc.code not in (400, 403):
                raise
            logger.warning("Telegram rejected a command reply: %s", exc)
        except Exception as exc:
            logger.error("Telegram command could not be processed (%s)", type(exc).__name__)
            await show(client, token, settings.chat_id, "Не удалось выполнить команду. Попробуйте ещё раз.", MENU)
        with session_factory() as db:
            claimed = db.execute(update(TelegramSettings).where(
                *binding(settings), TelegramSettings.last_update_id == last,
            ).values(last_update_id=update_id, last_update_at=datetime.now(timezone.utc)))
            db.commit()
            if not claimed.rowcount:
                return
        last = cursor = update_id


async def command_loop():
    async with bot_client() as client:
        while True:
            delay = 1
            try:
                await poll_commands(client)
            except TelegramError as exc:
                delay = exc.retry_after if exc.code == 429 else min(60, exc.retry_after)
                logger.warning("Telegram command polling: %s", exc)
            except Exception as exc:
                delay = 5
                logger.error("Telegram command cycle failed (%s)", type(exc).__name__)
            await asyncio.sleep(delay)
