import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import or_, select, update

from ..database import SessionLocal
from ..models.entities import NetworkEvent, TelegramSettings
from ..security.crypto import decrypt_secret
from .incidents import DEVICE_NOTIFICATIONS, NOTIFICATION_TYPES


logger = logging.getLogger(__name__)
CONFIG_ID = 1
POLL_SECONDS = 5


class TelegramError(Exception):
    def __init__(self, message: str, retry_after: int = 60, code: int | None = None):
        super().__init__(message)
        self.retry_after = retry_after
        self.code = code


async def bot_api(client: httpx.AsyncClient, token: str, method: str, params: dict):
    try:
        response = await client.post(f"https://api.telegram.org/bot{token}/{method}", json=params)
    except httpx.HTTPError:
        raise TelegramError("Telegram недоступен. Проверьте подключение к интернету.", 5) from None

    try:
        reply = response.json()
    except ValueError:
        reply = {}
    if not isinstance(reply, dict):
        reply = {}
    if response.is_success and reply.get("ok") is True:
        return reply.get("result")
    code = reply.get("error_code", response.status_code)
    if code == 429:
        parameters = reply.get("parameters")
        delay = parameters.get("retry_after") if isinstance(parameters, dict) else None
        raise TelegramError("Telegram ограничил частоту запросов.", min(86400, max(1, delay)) if type(delay) is int else 60, code)
    if code in (401, 404):
        raise TelegramError("Проверьте токен бота Telegram.", 300, code)
    if method == "editMessageText" and code == 400 and "message is not modified" in str(reply.get("description", "")):
        return None
    if code in (400, 403):
        raise TelegramError("Telegram отклонил запрос для этого чата.", 300, code)
    if code == 409:
        raise TelegramError("Обновления бота получает другой сервис или вебхук.", 15, code)
    raise TelegramError("Telegram не подтвердил запрос. Повторим отправку позже.", 5, code)


def bot_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=12, follow_redirects=False, trust_env=False)


def bot_token(encrypted: str) -> str:
    try:
        token = decrypt_secret(encrypted)
    except InvalidToken:
        raise TelegramError("Введите токен бота заново в настройках NetScope.", 300) from None
    if not token:
        raise TelegramError("Токен бота отсутствует.", 300)
    return token


async def send_message(client: httpx.AsyncClient, token: str, chat_id: str, message: str, keyboard=None):
    return await bot_api(client, token, "sendMessage", {
        "chat_id": chat_id,
        "text": message,
        "link_preview_options": {"is_disabled": True},
        **({"reply_markup": keyboard} if keyboard else {}),
    })


@dataclass(frozen=True)
class PendingMessage:
    lease: str
    token_encrypted: str
    chat_id: str
    event_id: int
    text: str


def claim_message(session_factory) -> PendingMessage | None:
    now = datetime.now(timezone.utc)
    eligible = (
        TelegramSettings.id == CONFIG_ID,
        or_(TelegramSettings.next_attempt_at.is_(None), TelegramSettings.next_attempt_at <= now),
        or_(TelegramSettings.lease_until.is_(None), TelegramSettings.lease_until <= now),
    )
    with session_factory() as db:
        settings = db.scalar(select(TelegramSettings).where(*eligible))
        if settings is None:
            return None
        filters = [
            NetworkEvent.id > settings.last_event_id,
            NetworkEvent.event_type.in_(NOTIFICATION_TYPES),
        ]
        device_event = NetworkEvent.event_type.in_(DEVICE_NOTIFICATIONS)
        filters.append(~device_event if settings.device_alerts_after < 0 else
                       or_(~device_event, NetworkEvent.id > settings.device_alerts_after))
        event = db.scalar(select(NetworkEvent).where(*filters).order_by(NetworkEvent.id).limit(1))
        if event is None:
            return None
        stamp = event.created_at
        stamp = stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)
        message = PendingMessage(
            uuid4().hex, settings.bot_token_encrypted, settings.chat_id, event.id,
            f"NetScope · {event.severity}\n{event.message[:1200]}\n{stamp:%Y-%m-%d %H:%M} UTC",
        )
        claimed = db.execute(update(TelegramSettings).where(
            *eligible, TelegramSettings.last_event_id == settings.last_event_id,
            TelegramSettings.bot_token_encrypted == message.token_encrypted, TelegramSettings.chat_id == message.chat_id,
        ).values(lease=message.lease, lease_until=now + timedelta(seconds=90)).execution_options(synchronize_session=False))
        db.commit()
        return message if claimed.rowcount == 1 else None


async def dispatch_next(client: httpx.AsyncClient, session_factory=SessionLocal) -> bool:
    message = claim_message(session_factory)
    if message is None:
        return False
    try:
        await send_message(client, bot_token(message.token_encrypted), message.chat_id, message.text)
    except TelegramError as error:
        values = {"last_error": str(error), "next_attempt_at": datetime.now(timezone.utc) + timedelta(seconds=error.retry_after)}
    else:
        values = {"last_event_id": message.event_id, "last_sent_at": datetime.now(timezone.utc),
                  "last_error": None, "next_attempt_at": None}
    with session_factory() as db:
        db.execute(update(TelegramSettings).where(
            TelegramSettings.id == CONFIG_ID, TelegramSettings.lease == message.lease,
        ).values(**values, lease=None, lease_until=None))
        db.commit()
    return True


async def delivery_loop():
    async with bot_client() as client:
        while True:
            try:
                await dispatch_next(client)
            except Exception as error:
                logger.error("Telegram delivery cycle failed (%s)", type(error).__name__)
            await asyncio.sleep(POLL_SECONDS)


async def telegram_worker():
    from .telegram_bot import command_loop

    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(delivery_loop())
        tasks.create_task(command_loop())
