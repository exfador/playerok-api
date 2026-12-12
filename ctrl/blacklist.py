import asyncio
import html
from logging import getLogger

from aiogram import F, Router, types
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup

from lib import blacklist
from . import keys as calls
from . import states
from .cb import CX
from .helpers import emit_overlay

logger = getLogger('cxh.ctrl')
router = Router(name='blacklist')
PAGE_SIZE = 8


def _flag(on: bool) -> str:
    return '🟢 вкл' if on else '🔴 выкл'


def blacklist_text(page: int = 0) -> str:
    rows = blacklist.entries()
    options = blacklist.settings()
    start = page * PAGE_SIZE
    lines = []
    for entry in rows[start:start + PAGE_SIZE]:
        name = html.escape(entry.get('username') or entry.get('id') or '?')
        lines.append(f'• <b>{name}</b> — {html.escape(blacklist.describe(entry))}')
    body = '\n'.join(lines) or '<i>Список пуст</i>'
    return (
        '⛔ <b>Чёрный список покупателей</b>\n\n'
        f'Записей: <b>{len(rows)}</b>\n{body}\n\n'
        '<blockquote>Покупателям из списка бот не пишет: нет приветствия, ответов на команды, автовыдачи, '
        'автоподтверждения и сообщений о статусе заказа. Заказы приходят вам уведомлением с пометкой «⛔ ЧС».</blockquote>\n\n'
        f'<b>↩️ Возвращать деньги автоматически:</b> {_flag(options["refund_deals"])}\n'
        f'<b>🔔 Уведомлять о сообщениях из ЧС:</b> {_flag(options["notify"])}'
    )


def blacklist_kb(page: int = 0) -> InlineKeyboardMarkup:
    rows_data = blacklist.entries()
    options = blacklist.settings()
    pages = max(1, (len(rows_data) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(page, 0), pages - 1)
    kb = [[InlineKeyboardButton(text='➕ Добавить', callback_data=CX.bl_add)]]
    for entry in rows_data[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]:
        key = entry.get('id') or entry.get('username')
        name = entry.get('username') or entry.get('id') or '?'
        kb.append([InlineKeyboardButton(text=f'✕ {name}'[:60], callback_data=calls.PduBanDrop(key=key).pack())])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton(text='◀️', callback_data=calls.PduBanPage(page=page - 1).pack()))
        nav.append(InlineKeyboardButton(text=f'{page + 1}/{pages}', callback_data=calls.PduBanPage(page=page).pack()))
        if page + 1 < pages:
            nav.append(InlineKeyboardButton(text='▶️', callback_data=calls.PduBanPage(page=page + 1).pack()))
        kb.append(nav)
    kb.append([InlineKeyboardButton(text=f'↩️ Автовозврат: {_flag(options["refund_deals"])}', callback_data=CX.bl_refund)])
    kb.append([InlineKeyboardButton(text=f'🔔 Уведомления: {_flag(options["notify"])}', callback_data=CX.bl_notify)])
    kb.append([InlineKeyboardButton(text='⬅️ Назад', callback_data=calls.PduPrefsScope(to='index').pack())])
    return InlineKeyboardMarkup(inline_keyboard=kb)


async def _show(callback: CallbackQuery, state: FSMContext, page: int = 0, note: str = '') -> None:
    text = (note + '\n\n' if note else '') + blacklist_text(page)
    await emit_overlay(state=state, message=callback.message, text=text, reply_markup=blacklist_kb(page),
                       callback=callback)


def _resolve(username: str) -> tuple[str | None, str]:
    from bot.core import live_bridge
    engine = live_bridge()
    account = getattr(engine, 'account', None)
    if account is None:
        return None, username
    try:
        user = account.load_user(username=username)
    except Exception as exc:
        logger.info('ЧС: %s не найден на Playerok (%s), запись по никнейму', username, type(exc).__name__)
        return None, username
    if user is None:
        return None, username
    return user.id, user.username or username


async def ban(username: str, days: int | None, reason: str, admin_id: int | None) -> dict:
    user_id, name = await asyncio.to_thread(_resolve, username)
    entry = await asyncio.to_thread(blacklist.add, user_id, name, reason, days, admin_id)
    logger.info('[tg] %s добавил в ЧС %s (%s)', admin_id, name, blacklist.describe(entry))
    return entry


@router.callback_query(F.data == CX.bl_open)
async def on_open(callback: CallbackQuery, state: FSMContext):
    await state.set_state(None)
    await _show(callback, state)


@router.callback_query(calls.PduBanPage.filter())
async def on_page(callback: CallbackQuery, callback_data: calls.PduBanPage, state: FSMContext):
    await _show(callback, state, callback_data.page)


@router.callback_query(F.data.in_({CX.bl_refund, CX.bl_notify}))
async def on_toggle(callback: CallbackQuery, state: FSMContext):
    key = 'refund_deals' if callback.data == CX.bl_refund else 'notify'
    await asyncio.to_thread(blacklist.set_option, key, not blacklist.settings()[key])
    await _show(callback, state)


@router.callback_query(calls.PduBanDrop.filter())
async def on_drop(callback: CallbackQuery, callback_data: calls.PduBanDrop, state: FSMContext):
    removed = await asyncio.to_thread(blacklist.remove, callback_data.key)
    logger.info('[tg] %s убрал из ЧС %s', callback.from_user.id, callback_data.key)
    await _show(callback, state, note='✅ Убрано из чёрного списка' if removed else '⚠️ Запись уже удалена')


@router.callback_query(F.data == CX.bl_add)
async def on_add_ask(callback: CallbackQuery, state: FSMContext):
    await state.set_state(states.PduBlacklistGrp.pdu_add)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='✕ Отмена', callback_data=CX.bl_open)]])
    await emit_overlay(state=state, message=callback.message, callback=callback, reply_markup=kb, text=(
        '⛔ Отправьте никнейм покупателя. Можно добавить срок и причину:\n'
        '<code>nickname</code> — навсегда\n'
        '<code>nickname 7д спамит в чате</code> — на 7 дней с причиной'
    ))


@router.message(states.PduBlacklistGrp.pdu_add, F.text)
async def on_add(message: types.Message, state: FSMContext):
    await state.set_state(None)
    kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='⬅️ К чёрному списку', callback_data=CX.bl_open)]])
    try:
        username, days, reason = blacklist.parse_request(message.text or '')
        entry = await ban(username, days, reason, message.from_user.id)
    except ValueError as exc:
        return await emit_overlay(state=state, message=message, reply_markup=kb, text=f'❌ {html.escape(str(exc))}')
    found = '' if entry.get('id') else '\n<i>На Playerok не найден — запись по никнейму.</i>'
    await emit_overlay(state=state, message=message, reply_markup=kb, text=(
        f'✅ <b>{html.escape(entry.get("username") or username)}</b> в чёрном списке '
        f'({html.escape(blacklist.describe(entry))}){found}'
    ))


@router.callback_query(calls.PduNickMemo.filter(F.do.in_({'ban', 'unban'})))
async def on_notification_ban(callback: CallbackQuery, callback_data: calls.PduNickMemo, state: FSMContext):
    username = callback_data.name
    if callback_data.do == 'ban':
        if blacklist.find(username=username):
            await callback.answer('Уже в чёрном списке', show_alert=True)
            return
        try:
            entry = await ban(username, None, 'из уведомления', callback.from_user.id)
        except ValueError as exc:
            await callback.answer(str(exc), show_alert=True)
            return
        await callback.answer(f'⛔ {entry.get("username") or username} в чёрном списке', show_alert=True)
        banned = True
    else:
        entry = blacklist.find(username=username)
        removed = await asyncio.to_thread(blacklist.remove, (entry or {}).get('id') or username)
        await callback.answer('✅ Убрано из чёрного списка' if removed else 'Записи уже нет', show_alert=True)
        banned = False
    try:
        await callback.message.edit_reply_markup(reply_markup=_swap_ban_button(callback.message.reply_markup,
                                                                              username, banned))
    except Exception:
        pass


def _swap_ban_button(markup, username: str, banned: bool):
    from .ui.main import ban_button
    if markup is None:
        return None
    rows = []
    for row in markup.inline_keyboard:
        rows.append([ban_button(username, banned) if (button.callback_data or '').endswith((':ban', ':unban'))
                     else button for button in row])
    return InlineKeyboardMarkup(inline_keyboard=rows)
