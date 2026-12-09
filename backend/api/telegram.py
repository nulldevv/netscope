import re
from datetime import timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.entities import NetworkEvent, TelegramSettings
from ..security.auth import require_token
from ..security.crypto import encrypt_secret
from ..services.telegram import CONFIG_ID, TelegramError, bot_api, bot_client, bot_token, send_message
from ..services.telegram_bot import UPDATE_TYPES, UPDATES_LOCK, pairing_chats


router = APIRouter(prefix="/api/telegram", dependencies=[Depends(require_token)])
TOKEN = re.compile(r"[0-9]{5,20}:[A-Za-z0-9_-]{20,120}")


class TelegramConfiguration(BaseModel):
    token: SecretStr | None = None
    chat_id: str = Field(pattern=r"^-?[1-9][0-9]{0,18}$")


class ChatLookup(BaseModel):
    token: SecretStr
    code: str = Field(pattern=r"^[a-f0-9]{12}$")


def checked_token(secret: SecretStr) -> str:
    token = secret.get_secret_value().strip()
    if not TOKEN.fullmatch(token):
        raise HTTPException(422, "Проверьте токен из BotFather.")
    return token


def status_payload(settings: TelegramSettings | None) -> dict:
    sent = settings.last_sent_at if settings else None
    return {
        "configured": settings is not None,
        "chat_id": settings.chat_id if settings else None,
        "last_sent_at": sent.replace(tzinfo=timezone.utc) if sent and not sent.tzinfo else sent,
        "last_error": settings.last_error if settings else None,
    }


@router.get("")
def get_telegram_status(db: Session = Depends(get_db)):
    return status_payload(db.get(TelegramSettings, CONFIG_ID))


@router.put("")
def save_telegram(payload: TelegramConfiguration, db: Session = Depends(get_db)):
    settings = db.get(TelegramSettings, CONFIG_ID)
    if settings is None and payload.token is None:
        raise HTTPException(422, "Введите токен бота из BotFather.")
    old_token = None
    if settings is not None:
        try:
            old_token = bot_token(settings.bot_token_encrypted)
        except TelegramError:
            if payload.token is None:
                raise HTTPException(422, "Введите токен бота заново.") from None
    token = checked_token(payload.token) if payload.token is not None else old_token
    if settings is None:
        settings = TelegramSettings(id=CONFIG_ID)
        db.add(settings)
    if token != old_token or payload.chat_id != settings.chat_id:
        settings.bot_token_encrypted = encrypt_secret(token)
        settings.chat_id = payload.chat_id
        settings.last_event_id = db.scalar(select(func.coalesce(func.max(NetworkEvent.id), 0)))
        settings.last_sent_at = settings.lease = settings.lease_until = None
        settings.last_update_id = settings.last_update_at = None
        settings.device_alerts_after = 0
    settings.last_error = settings.next_attempt_at = None
    db.commit()
    return status_payload(settings)


@router.delete("", status_code=204)
def disable_telegram(db: Session = Depends(get_db)):
    settings = db.get(TelegramSettings, CONFIG_ID)
    if settings:
        db.delete(settings)
        db.commit()
    return Response(status_code=204)


@router.post("/chat")
async def lookup_chat(payload: ChatLookup):
    token = checked_token(payload.token)
    chats = pairing_chats(token, payload.code)
    if len(chats) == 1:
        return {"chat_id": chats.pop()}
    try:
        async with UPDATES_LOCK, bot_client() as client:
            updates = await bot_api(client, token, "getUpdates", {
                "limit": 100, "timeout": 0, "allowed_updates": UPDATE_TYPES,
            })
    except TelegramError as error:
        raise HTTPException(502, str(error)) from None
    chats.update(pairing_chats(token, payload.code))
    for item in updates if isinstance(updates, list) else []:
        message = item.get("message") if isinstance(item, dict) else None
        if not isinstance(message, dict) or message.get("text") != f"/start {payload.code}":
            continue
        chat = message.get("chat")
        if isinstance(chat, dict) and chat.get("type") == "private" and type(chat.get("id")) is int:
            chats.add(str(chat["id"]))
    if len(chats) != 1:
        raise HTTPException(404, "Отправьте показанную команду /start боту в личном чате и повторите поиск.")
    return {"chat_id": chats.pop()}


@router.post("/test")
async def test_telegram(db: Session = Depends(get_db)):
    settings = db.get(TelegramSettings, CONFIG_ID)
    if settings is None:
        raise HTTPException(409, "Сначала сохраните настройки Telegram.")
    encrypted, chat_id = settings.bot_token_encrypted, settings.chat_id
    db.rollback()
    try:
        async with bot_client() as client:
            await send_message(client, bot_token(encrypted), chat_id, "NetScope · Тестовое уведомление")
    except TelegramError as error:
        raise HTTPException(502, str(error)) from None
    return {"sent": True}
