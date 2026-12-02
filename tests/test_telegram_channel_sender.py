import json
from datetime import UTC, datetime

import pytest
from aiogram import Bot
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.client.session.base import BaseSession
from aiogram.exceptions import TelegramBadRequest
from aiogram.types import Chat, InlineKeyboardButton, InlineKeyboardMarkup, Message

from app.services.telegram_jobs import BotSender
from app.services.telegram_publisher import AiogramTelegramSender
from app.services.telegram_recipe_photos import ChannelRecipePhoto


class RecordingSession(BaseSession):
    def __init__(self, *, fail=False):
        super().__init__()
        self.fail = fail
        self.requests = []
        self.closed = False
        self.uploads = {}

    async def close(self):
        self.closed = True

    async def make_request(self, bot, method, timeout=None):
        # Exercise aiogram's actual wire serialization without making a network call.
        form = AiohttpSession.build_form_data(self, bot, method)
        fields = {options["name"]: value for options, headers, value in form._fields}
        for options, _headers, value in form._fields:
            if options.get("filename"):
                self.uploads[options["name"]] = b"".join([chunk async for chunk in value])
        self.requests.append((method.__api_method__, fields))
        if self.fail:
            raise TelegramBadRequest(method=method, message="Synthetic rejection")
        return Message(
            message_id=123, date=datetime.now(UTC), chat=Chat(id=-100123, type="channel")
        )

    async def stream_content(self, url, **kwargs):
        raise AssertionError("No files should be downloaded")
        yield  # pragma: no cover


@pytest.mark.asyncio
@pytest.mark.parametrize("edit", [False, True])
@pytest.mark.parametrize("fail", [False, True])
@pytest.mark.parametrize("with_photo", [False, True])
@pytest.mark.parametrize("queued", [False, True])
async def test_channel_sender_serializes_native_rich_payload_and_closes_session(
    monkeypatch,
    edit,
    fail,
    with_photo,
    queued,
):
    session = RecordingSession(fail=fail)
    bot = Bot("123456:synthetic-test-token", session=session)
    monkeypatch.setattr("aiogram.Bot", lambda token: bot)
    sender = BotSender(bot) if queued else AiogramTelegramSender("123456:synthetic-test-token")
    payload = {"html": "<table><tr><td>Energy</td><td>151 kcal</td></tr></table>"}
    markup = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Open", url="https://example.com/login"),
            ]
        ]
    )
    kwargs = dict(chat_id="@test_channel", rich_message=payload, reply_markup=markup)
    if with_photo:
        kwargs["photo"] = ChannelRecipePhoto(content=b"synthetic jpeg bytes", sha256="digest")
        payload["html"] = '<img src="tg://photo?id=recipe_cover"/>' + payload["html"]
    if edit:
        kwargs["message_id"] = "123"
    action = sender.edit_message if edit else sender.send_message
    if fail:
        with pytest.raises(TelegramBadRequest, match="Synthetic rejection"):
            await action(**kwargs)
    else:
        result = await action(**kwargs)
        assert result.message_id == 123
    assert session.closed is (not queued)
    method, fields = session.requests[0]
    assert method == ("editMessageText" if edit else "sendRichMessage")
    serialized = json.loads(fields["rich_message"])
    assert serialized["html"] == payload["html"]
    if with_photo:
        media = serialized["media"][0]
        assert media["id"] == "recipe_cover"
        assert media["media"]["type"] == "photo"
        file_key = media["media"]["media"].removeprefix("attach://")
        assert session.uploads[file_key] == b"synthetic jpeg bytes"
    else:
        assert serialized == payload
        assert not session.uploads
    assert "text" not in fields
    assert "parse_mode" not in fields
    assert json.loads(fields["reply_markup"]) == markup.model_dump(exclude_none=True)
    if edit:
        assert fields["message_id"] == "123"
