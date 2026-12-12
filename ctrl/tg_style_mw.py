from __future__ import annotations

from logging import getLogger
from typing import Any, Awaitable, Callable

from aiogram import BaseMiddleware
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import (
    EditMessageCaption, EditMessageReplyMarkup, EditMessageText, SendDocument, SendMessage, SendPhoto,
)
from aiogram.types import InlineKeyboardMarkup, TelegramObject, Update

from lib.db import AppDb as db
from lib.tg_style import PremiumBook, decorate_html, style_markup

logger = getLogger('cxh.ctrl')

BOOK = PremiumBook(load=lambda: db.get('tg_users'), save=lambda value: db.set('tg_users', value))

_TEXT_FIELD = {SendMessage: 'text', EditMessageText: 'text', SendPhoto: 'caption', SendDocument: 'caption',
               EditMessageCaption: 'caption'}
_STYLED = tuple(_TEXT_FIELD) + (EditMessageReplyMarkup,)
_EMOJI_ERRORS = ('emoji', 'document_invalid', 'entity', 'premium')


def _is_html(method) -> bool:
    mode = getattr(method, 'parse_mode', None)
    return isinstance(mode, str) and mode.lower() == 'html'


def styled(method, premium: bool):
    update: dict[str, Any] = {}
    field = _TEXT_FIELD.get(type(method))
    if premium and field and _is_html(method):
        text = getattr(method, field, None)
        decorated = decorate_html(text)
        if decorated != text:
            update[field] = decorated
    markup = getattr(method, 'reply_markup', None)
    if isinstance(markup, InlineKeyboardMarkup):
        new_markup = style_markup(markup, premium)
        if new_markup is not markup:
            update['reply_markup'] = new_markup
    return method.model_copy(update=update) if update else method


class StyleRequestMiddleware(BaseRequestMiddleware):
    async def __call__(self, make_request, bot, method):
        if not isinstance(method, _STYLED):
            return await make_request(bot, method)
        premium = BOOK.is_premium(getattr(method, 'chat_id', None))
        try:
            fancy = styled(method, premium)
        except Exception:
            logger.debug('Оформление сообщения не применено', exc_info=True)
            return await make_request(bot, method)
        if fancy is method:
            return await make_request(bot, method)
        try:
            return await make_request(bot, fancy)
        except TelegramBadRequest as exc:
            text = str(exc).lower()
            if 'not modified' in text or not any(word in text for word in _EMOJI_ERRORS):
                raise
            if premium:
                BOOK.disable()
                logger.warning('Telegram не принял премиум-эмодзи (у владельца бота нет Premium?): %s. '
                               'Отключено на час, сообщения уходят с обычными эмодзи.', exc)
            return await make_request(bot, styled(method, False) if premium else method)


class PremiumNoteMiddleware(BaseMiddleware):
    async def __call__(self, handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
                       event: TelegramObject, data: dict[str, Any]) -> Any:
        if isinstance(event, Update):
            source = event.message or event.callback_query or event.edited_message
            user = getattr(source, 'from_user', None)
            if user is not None and not user.is_bot:
                BOOK.note(user.id, bool(user.is_premium))
        return await handler(event, data)
