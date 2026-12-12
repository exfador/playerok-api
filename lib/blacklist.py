from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

from lib.cfg import AppConf as cfg

NAME = 'blacklist'
MAX_ENTRIES = 1000
MAX_REASON = 200
_lock = threading.RLock()


def _read() -> dict:
    data = cfg.read(NAME)
    return data if isinstance(data, dict) else {'entries': [], 'refund_deals': False, 'notify': True}


def _write(data: dict) -> None:
    cfg.write(NAME, data)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse(value) -> datetime | None:
    if not value:
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _active(entry: dict, now: datetime | None = None) -> bool:
    until = _parse(entry.get('until'))
    return until is None or until > (now or _now())


def _norm(username) -> str:
    return str(username or '').strip().lstrip('@').lower()


def settings() -> dict:
    data = _read()
    return {'refund_deals': bool(data.get('refund_deals')), 'notify': bool(data.get('notify', True))}


def set_option(key: str, value: bool) -> None:
    if key not in ('refund_deals', 'notify'):
        raise KeyError(key)
    with _lock:
        data = _read()
        data[key] = bool(value)
        _write(data)


def entries(include_expired: bool = False) -> list[dict]:
    rows = [row for row in (_read()).get('entries') or [] if isinstance(row, dict)]
    if include_expired:
        return rows
    now = _now()
    return [row for row in rows if _active(row, now)]


def find(user_id: str | None = None, username: str | None = None) -> dict | None:
    wanted = _norm(username)
    for row in entries():
        if user_id and row.get('id'):
            if row['id'] == user_id:
                return row
            continue
        if wanted and _norm(row.get('username')) == wanted:
            return row
    return None


def is_blocked(user) -> dict | None:
    if user is None:
        return None
    return find(getattr(user, 'id', None), getattr(user, 'username', None))


def add(user_id: str | None, username: str | None, reason: str = '', days: int | None = None,
        added_by: int | None = None) -> dict:
    if not user_id and not _norm(username):
        raise ValueError('Нужен id или никнейм покупателя')
    if days is not None and not 1 <= int(days) <= 3650:
        raise ValueError('Срок блокировки: от 1 до 3650 дней')
    now = _now()
    entry = {
        'id': user_id or None,
        'username': str(username or '').strip().lstrip('@') or None,
        'reason': str(reason or '').strip()[:MAX_REASON],
        'added_at': now.isoformat(timespec='seconds'),
        'until': (now + timedelta(days=int(days))).isoformat(timespec='seconds') if days else None,
        'added_by': added_by,
    }
    with _lock:
        data = _read()
        rows = [row for row in data.get('entries') or [] if isinstance(row, dict) and _active(row, now)]
        rows = [row for row in rows if not _same(row, entry)]
        if len(rows) >= MAX_ENTRIES:
            raise ValueError(f'В чёрном списке уже {MAX_ENTRIES} записей')
        rows.append(entry)
        data['entries'] = rows
        _write(data)
    return entry


def _same(row: dict, entry: dict) -> bool:
    if row.get('id') and entry.get('id'):
        return row['id'] == entry['id']
    return bool(_norm(row.get('username'))) and _norm(row.get('username')) == _norm(entry.get('username'))


def remove(key: str) -> bool:
    wanted = _norm(key)
    with _lock:
        data = _read()
        rows = data.get('entries') or []
        kept = [row for row in rows if not (row.get('id') == key or (wanted and _norm(row.get('username')) == wanted))]
        if len(kept) == len(rows):
            return False
        data['entries'] = kept
        _write(data)
        return True


def remember_username(user_id: str, username: str | None) -> None:
    if not user_id or not username:
        return
    with _lock:
        data = _read()
        changed = False
        for row in data.get('entries') or []:
            if row.get('id') == user_id and row.get('username') != username:
                row['username'] = username
                changed = True
        if changed:
            _write(data)


def describe(entry: dict) -> str:
    until = _parse(entry.get('until'))
    term = f'до {until.astimezone().strftime("%d.%m.%Y %H:%M")}' if until else 'бессрочно'
    reason = f' · {entry["reason"]}' if entry.get('reason') else ''
    return f'{term}{reason}'


def parse_request(text: str) -> tuple[str, int | None, str]:
    parts = (text or '').strip().split(maxsplit=2)
    if not parts:
        raise ValueError('Пустой запрос')
    name = parts[0].lstrip('@')
    days = None
    rest = parts[1:]
    if rest:
        token = rest[0].lower().rstrip('.')
        for suffix in ('дней', 'дня', 'день', 'д', 'd'):
            if token.endswith(suffix) and token[:-len(suffix)].isdigit():
                days = int(token[:-len(suffix)])
                rest = rest[1:]
                break
    reason = ' '.join(rest).strip()
    if not name or len(name) > 64:
        raise ValueError('Некорректный никнейм')
    return name, days, reason
