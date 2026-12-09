import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import telegram as api
from backend.database import Base
from backend.models.entities import NetworkEvent, TelegramSettings
from backend.services.telegram import CONFIG_ID, claim_message, dispatch_next


TOKEN = "123456789:abcdefghijklmnopqrstuvwx"


def event(message, event_type="outage_started"):
    return NetworkEvent(event_type=event_type, severity="WARNING", message=message)


def test_telegram_delivers_new_events_and_retries_after_rate_limit():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        db.add(event("Старое событие"))
        db.commit()
        result = api.save_telegram(api.TelegramConfiguration(token=SecretStr(TOKEN), chat_id="12345"), db)
        assert result["configured"] and TOKEN not in str(result)
        assert TOKEN != db.get(TelegramSettings, CONFIG_ID).bot_token_encrypted
        db.add_all([event("Интернет недоступен"), event("Не пересылается", "other"), event("Связь восстановлена", "outage_recovered")])
        db.commit()

    requests = []

    def respond(request):
        assert request.url.host == "api.telegram.org" and request.url.path == f"/bot{TOKEN}/sendMessage"
        body = json.loads(request.content)
        assert body["chat_id"] == "12345" and body["link_preview_options"]["is_disabled"]
        requests.append(body["text"])
        if len(requests) == 1:
            return httpx.Response(429, json={"ok": False, "error_code": 429, "parameters": {"retry_after": 45}})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            assert await dispatch_next(client, sessions)
            assert not await dispatch_next(client, sessions)
            with sessions() as db:
                row = db.get(TelegramSettings, CONFIG_ID)
                assert row.last_event_id == 1 and row.last_error
                row.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
                db.commit()
            assert await dispatch_next(client, sessions)
            assert await dispatch_next(client, sessions)
            assert not await dispatch_next(client, sessions)

    asyncio.run(run())
    assert len(requests) == 3 and requests[0] == requests[1]
    assert "Интернет недоступен" in requests[1] and "Связь восстановлена" in requests[2]
    with sessions() as db:
        row = db.get(TelegramSettings, CONFIG_ID)
        assert row.last_event_id == 4 and row.last_error is None and row.last_sent_at is not None
    engine.dispose()


def test_telegram_claim_prevents_another_worker_from_sending_same_event():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        api.save_telegram(api.TelegramConfiguration(token=SecretStr(TOKEN), chat_id="12345"), db)
        db.add(event("Новое событие"))
        db.commit()
    assert claim_message(sessions) is not None
    assert claim_message(sessions) is None
    engine.dispose()


def test_telegram_pairs_only_the_private_chat_with_the_requested_code(monkeypatch):
    code = "0123456789ab"

    def respond(request):
        payload = json.loads(request.content)
        assert request.url.path.endswith("/getUpdates") and "offset" not in payload
        return httpx.Response(200, json={"ok": True, "result": [
            {"message": {"chat": {"id": 42, "type": "private"}, "text": f"/start {code}"}},
            {"message": {"chat": {"id": 99, "type": "private"}, "text": "/start"}},
            {"message": {"chat": {"id": -123, "type": "group"}, "text": f"/start {code}"}},
        ]})

    monkeypatch.setattr(api, "bot_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    assert asyncio.run(api.lookup_chat(api.ChatLookup(token=SecretStr(TOKEN), code=code))) == {"chat_id": "42"}
