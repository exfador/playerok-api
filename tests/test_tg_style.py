import asyncio
from types import SimpleNamespace

import pytest
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import AnswerCallbackQuery, EditMessageText, SendMessage
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from lib import tg_style
from lib.tg_emoji_ids import EMOJI_IDS
from lib.tg_style import PremiumBook, button_style, decorate_html, split_leading_emoji, style_markup
from tests.test_panel_smoke import ADMIN, callback_update, run_all, sample_callbacks, smoke_panel, telegram_html_problem, text_update, populate, FSM_DATA  # noqa: F401

BOX = EMOJI_IDS["📦"]


def test_decorate_wraps_known_emoji_outside_code():
    text = '📦 <b>Лоты</b> <code>📦 raw</code> <a href="https://x/📦">ok</a> ⚙️'
    out = decorate_html(text)
    assert out.startswith(f'<tg-emoji emoji-id="{BOX}">📦</tg-emoji> <b>Лоты</b> <code>📦 raw</code>')
    assert 'href="https://x/📦"' in out
    assert f'<tg-emoji emoji-id="{EMOJI_IDS["⚙"]}">⚙️</tg-emoji>' in out
    assert telegram_html_problem(out) is None


def test_decorate_is_idempotent_and_ignores_unknown():
    once = decorate_html("📦 и 🫠")
    assert decorate_html(once) == once
    assert "🫠" in once and "tg-emoji" in once


def test_split_leading_emoji():
    assert split_leading_emoji("📦 Мои лоты") == (BOX, "Мои лоты")
    assert split_leading_emoji("Мои лоты 📦") == (None, "Мои лоты 📦")
    assert split_leading_emoji("📦") == (None, "📦")


@pytest.mark.parametrize("text, expected", [
    ("Далее ➜", "success"), ("✅ Авто-выдача", "success"), ("➕ Добавить", "success"),
    ("🗑 Удалить лот", "danger"), ("✕ Отмена", "danger"), ("⛔  В ЧС", "danger"),
    ("⛔ Чёрный список", None), ("🤝 Авто-подтверждение", None), ("↩️ Автовозврат: 🔴 выкл", None),
    ("❌ Авто-поднятие", None), ("⬅️ Назад", None), ("📦 Мои лоты", None),
])
def test_button_colors_follow_meaning(text, expected):
    assert button_style(text) == expected


def test_style_markup_premium_and_plain():
    markup = InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(text="📦 Мои лоты", callback_data="a", style="primary"),
        InlineKeyboardButton(text="🗑 Удалить", callback_data="b"),
    ]])
    plain = style_markup(markup, premium=False)
    assert [(b.text, b.style, b.icon_custom_emoji_id) for b in plain.inline_keyboard[0]] == [
        ("📦 Мои лоты", "primary", None), ("🗑 Удалить", "danger", None)]
    fancy = style_markup(markup, premium=True)
    assert [(b.text, b.icon_custom_emoji_id) for b in fancy.inline_keyboard[0]] == [
        ("Мои лоты", BOX), ("Удалить", EMOJI_IDS["🗑"])]
    assert markup.inline_keyboard[0][0].text == "📦 Мои лоты"


def test_premium_book_persists_and_disables(monkeypatch):
    saved = {}
    book = PremiumBook(load=lambda: {"premium": {"1": True}}, save=saved.update)
    assert book.is_premium(1) and not book.is_premium(2)
    book.note(2, True)
    assert saved["premium"] == {"1": True, "2": True}
    clock = [100.0]
    monkeypatch.setattr(tg_style.time, "monotonic", lambda: clock[0])
    book.disable()
    assert not book.is_premium(1)
    clock[0] += PremiumBook.DISABLE_FOR + 1
    assert book.is_premium(1)


def _run_mw(method, premium, fail_first=None):
    from ctrl import tg_style_mw
    sent = []

    async def make_request(bot, m):
        sent.append(m)
        if fail_first and len(sent) == 1:
            raise TelegramBadRequest(method=m, message=fail_first)
        return True

    book = PremiumBook()
    if premium:
        book.note(ADMIN, True)
    original = tg_style_mw.BOOK
    tg_style_mw.BOOK = book
    try:
        result = asyncio.run(tg_style_mw.StyleRequestMiddleware()(make_request, None, method))
    finally:
        tg_style_mw.BOOK = original
    return result, sent, book


def _msg(**kw):
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text="🗑 Удалить", callback_data="x")]])
    return SendMessage(chat_id=ADMIN, text="📦 <b>Лоты</b>", parse_mode="HTML", reply_markup=kb, **kw)


def test_middleware_premium_user_gets_custom_emoji():
    _, sent, _ = _run_mw(_msg(), premium=True)
    assert "tg-emoji" in sent[0].text
    button = sent[0].reply_markup.inline_keyboard[0][0]
    assert (button.text, button.style, button.icon_custom_emoji_id) == ("Удалить", "danger", EMOJI_IDS["🗑"])


def test_middleware_regular_user_gets_plain_emoji_but_colors():
    _, sent, _ = _run_mw(_msg(), premium=False)
    assert sent[0].text == "📦 <b>Лоты</b>"
    button = sent[0].reply_markup.inline_keyboard[0][0]
    assert (button.text, button.style, button.icon_custom_emoji_id) == ("🗑 Удалить", "danger", None)


def test_middleware_skips_text_without_html():
    method = SendMessage(chat_id=ADMIN, text="📦 plain")
    _, sent, _ = _run_mw(method, premium=True)
    assert sent[0].text == "📦 plain"


def test_middleware_falls_back_when_owner_has_no_premium():
    _, sent, book = _run_mw(_msg(), premium=True, fail_first="Bad Request: DOCUMENT_INVALID custom emoji")
    assert len(sent) == 2 and "tg-emoji" not in sent[1].text
    assert sent[1].reply_markup.inline_keyboard[0][0].style == "danger"
    assert book.disabled


def test_middleware_reraises_other_errors_and_not_modified():
    for message in ("Bad Request: message is not modified", "Bad Request: chat not found"):
        with pytest.raises(TelegramBadRequest):
            _run_mw(_msg(), premium=True, fail_first=message)


def test_middleware_leaves_other_methods_alone():
    method = AnswerCallbackQuery(callback_query_id="1", text="📦")
    _, sent, _ = _run_mw(method, premium=True)
    assert sent[0] is method


def test_edit_message_is_styled_too():
    method = EditMessageText(chat_id=ADMIN, message_id=1, text="⚙️ <b>x</b>", parse_mode="HTML")
    _, sent, _ = _run_mw(method, premium=True)
    assert "tg-emoji" in sent[0].text


def test_every_screen_is_valid_for_premium_admin(smoke_panel, monkeypatch):  # noqa: F811
    from aiogram.types import User
    import tests.test_panel_smoke as smoke
    from ctrl import tg_style_mw
    instance, session = smoke_panel
    monkeypatch.setattr(smoke, "user", lambda: User(id=ADMIN, is_bot=False, first_name="Admin", is_premium=True))
    monkeypatch.setattr(tg_style_mw, "BOOK", PremiumBook())
    session.middleware(tg_style_mw.StyleRequestMiddleware())
    updates = [("/start", text_update("/start"), None)] + [(label, callback_update(data), None) for label, data in sample_callbacks()]
    failures = run_all(instance, updates, data=FSM_DATA, before=populate)
    assert not failures, "\n".join(failures)
    assert not session.violations, "\n".join(session.violations[:20])
    assert any("tg-emoji" in text for text in session.texts)
    assert tg_style_mw.BOOK.is_premium(ADMIN)


def test_regular_admin_gets_plain_screens(smoke_panel, monkeypatch):  # noqa: F811
    from ctrl import tg_style_mw
    instance, session = smoke_panel
    monkeypatch.setattr(tg_style_mw, "BOOK", PremiumBook())
    session.middleware(tg_style_mw.StyleRequestMiddleware())
    assert not run_all(instance, [("/start", text_update("/start"), None)])
    assert session.texts and not any("tg-emoji" in text for text in session.texts)
