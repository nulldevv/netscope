import asyncio
import json
from datetime import datetime, timedelta, timezone

import httpx
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.api import telegram as api
from backend.database import Base
from backend.collectors.miwifi import store_devices
from backend.models.entities import NetworkEvent, Router, TelegramSettings
from backend.services.telegram import CONFIG_ID, claim_message, dispatch_next
from backend.services import telegram_bot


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


def test_device_reconnect_and_disconnect_are_emitted_only_on_transitions():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    now = datetime.now(timezone.utc)
    device = {"name": "Test phone", "mac": "12:34:56:78:90:ab", "online": 1}
    with sessions() as db:
        router = Router(name="Test router", host="192.168.31.1")
        db.add(router)
        db.flush()
        for index, sample in enumerate(([device], [{"invalid": True}], [], [], [device], [device],
                                        [{**device, "online": 0}], [{**device, "online": 0}])):
            store_devices(db, router, sample, now + timedelta(seconds=index), complete=True)
            db.commit()
        assert [row.event_type for row in db.query(NetworkEvent).order_by(NetworkEvent.id)] == [
            "device_disconnected", "device_connected", "device_disconnected",
        ]
    engine.dispose()


def test_bot_guards_private_commands_and_mutes_only_device_alerts(monkeypatch):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine)
    with sessions() as db:
        api.save_telegram(api.TelegramConfiguration(token=SecretStr(TOKEN), chat_id="42"), db)
        db.add(Router(name="Test router", host="192.168.31.1", status="online"))
        db.add_all([event("Device connected", "device_connected"), event("Router outage")])
        db.commit()
    sent = []
    selected = []
    monkeypatch.setattr(telegram_bot, "list_regions", lambda: [("fi", "Finland", False)])
    monkeypatch.setattr(telegram_bot, "switch_region", lambda code: selected.append(code) or "Region switched")

    def message(number, chat, text, kind="private", sender=None):
        return {"update_id": number, "message": {
            "from": {"id": chat if sender is None else sender}, "chat": {"id": chat, "type": kind},
            "date": int(datetime.now(timezone.utc).timestamp()), "text": text,
        }}

    def respond(request):
        body = json.loads(request.content)
        if request.url.path.endswith("/getUpdates"):
            updates = [message(10, 99, "/vpn fi"), message(11, 42, "/vpn fi", "group"),
                       message(12, 42, "/vpn fi", sender=99), message(13, 42, "/start"),
                       message(14, 42, "/stats"), message(15, 42, "/vpn"), message(16, 42, "/vpn fi"),
                       message(17, 42, "/mute")]
            result = [item for item in updates if item["update_id"] >= body.get("offset", 0)]
        else:
            assert body["chat_id"] == "42"
            sent.append(body)
            result = {}
        return httpx.Response(200, json={"ok": True, "result": result})

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await telegram_bot.poll_commands(client, sessions)
            await telegram_bot.poll_commands(client, sessions)

    asyncio.run(run())
    assert selected == ["fi"]
    assert len(sent) == 6
    assert any("Test router" in item["text"] for item in sent)
    assert any("/vpn fi" in item["text"] for item in sent)
    assert "Router outage" in claim_message(sessions).text
    engine.dispose()
