from __future__ import annotations

import re
import threading
import time

from lib.tg_emoji_ids import EMOJI_IDS

VS16 = '️'
_EMOJI_KEYS = sorted(EMOJI_IDS, key=len, reverse=True)
_EMOJI_RE = re.compile('(' + '|'.join(re.escape(key) + VS16 + '?' for key in _EMOJI_KEYS) + ')')
_TAG_RE = re.compile(r'(<[^>]+>)')
_SKIP_TAGS = {'code', 'pre', 'tg-emoji'}

SUCCESS, DANGER, PRIMARY = 'success', 'danger', 'primary'

_LEAD_RE = re.compile(r'^[^\wА-Яа-яЁё]+')
_DANGER_WORDS = re.compile(r'^(удалить|в чс|отмена|отменить|вернуть деньги|отозвать|сбросить|выйти|убрать из)', re.I)
_SUCCESS_WORDS = re.compile(r'^(далее|подтвердить|выставить|сохранить|применить|включить|добавить|импортировать|'
                            r'установить|оплатить|да\b)', re.I)


def _key(emoji: str) -> str:
    return emoji.replace(VS16, '')


def emoji_id(emoji: str) -> str | None:
    return EMOJI_IDS.get(_key(emoji))


def decorate_html(text: str) -> str:
    if not text or not isinstance(text, str):
        return text
    out: list[str] = []
    depth = 0
    for part in _TAG_RE.split(text):
        if not part:
            continue
        if part.startswith('<') and part.endswith('>'):
            name = part.strip('</>').split()[0].lower() if part.strip('</>').split() else ''
            if name in _SKIP_TAGS:
                if part.startswith('</'):
                    depth = max(0, depth - 1)
                elif not part.endswith('/>'):
                    depth += 1
            out.append(part)
            continue
        if depth:
            out.append(part)
            continue
        out.append(_EMOJI_RE.sub(lambda m: f'<tg-emoji emoji-id="{EMOJI_IDS[_key(m.group(1))]}">{m.group(1)}</tg-emoji>', part))
    return ''.join(out)


def split_leading_emoji(text: str) -> tuple[str | None, str]:
    stripped = (text or '').lstrip()
    match = _EMOJI_RE.match(stripped)
    if not match:
        return None, text
    rest = stripped[match.end():].strip()
    if not rest:
        return None, text
    return EMOJI_IDS[_key(match.group(1))], rest


def button_style(text: str) -> str | None:
    label = (text or '').strip()
    if label.startswith(('🗑', '✕')):
        return DANGER
    if label.startswith(('✅', '➕')):
        return SUCCESS
    words = _LEAD_RE.sub('', label)
    if _DANGER_WORDS.match(words):
        return DANGER
    if _SUCCESS_WORDS.match(words):
        return SUCCESS
    return None


def style_markup(markup, premium: bool):
    rows = getattr(markup, 'inline_keyboard', None)
    if not rows:
        return markup
    changed = False
    new_rows = []
    for row in rows:
        new_row = []
        for button in row:
            update = {}
            if getattr(button, 'style', None) is None:
                style = button_style(button.text)
                if style:
                    update['style'] = style
            if premium and not getattr(button, 'icon_custom_emoji_id', None):
                icon, rest = split_leading_emoji(button.text)
                if icon:
                    update['icon_custom_emoji_id'] = icon
                    update['text'] = rest
            if update:
                changed = True
                button = button.model_copy(update=update)
            new_row.append(button)
        new_rows.append(new_row)
    return markup.model_copy(update={'inline_keyboard': new_rows}) if changed else markup


class PremiumBook:

    DISABLE_FOR = 3600

    def __init__(self, load=None, save=None):
        self._lock = threading.Lock()
        self._load, self._save = load, save
        self._known: dict[str, bool] | None = None
        self._disabled_until = 0.0

    def _map(self) -> dict[str, bool]:
        if self._known is None:
            data = {}
            if self._load is not None:
                try:
                    raw = self._load() or {}
                    data = {str(k): bool(v) for k, v in (raw.get('premium') or {}).items()}
                except Exception:
                    data = {}
            self._known = data
        return self._known

    def note(self, user_id, is_premium) -> None:
        if user_id is None or is_premium is None:
            return
        key, value = str(user_id), bool(is_premium)
        with self._lock:
            known = self._map()
            if known.get(key) == value:
                return
            known[key] = value
            snapshot = dict(known)
        if self._save is not None:
            try:
                self._save({'premium': snapshot})
            except Exception:
                pass

    def is_premium(self, chat_id) -> bool:
        if chat_id is None or time.monotonic() < self._disabled_until:
            return False
        with self._lock:
            return self._map().get(str(chat_id), False)

    def disable(self) -> None:
        self._disabled_until = time.monotonic() + self.DISABLE_FOR

    @property
    def disabled(self) -> bool:
        return time.monotonic() < self._disabled_until
