from aiogram.client.session.middlewares.base import BaseRequestMiddleware

from app.observability import timed_stage

_METHODS = {"sendMessage", "editMessageText", "editMessageReplyMarkup", "deleteMessage",
            "sendChatAction", "answerCallbackQuery", "getFile", "sendPhoto"}


class TelegramRequestTimingMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        name = method.__api_method__
        stage = name if name in _METHODS else "other"
        with timed_stage(f"telegram.{stage}", start_trace=False):
            return await make_request(bot, method)
