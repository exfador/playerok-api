from __future__ import annotations

import threading
from datetime import datetime, timezone

from lib.db import AppDb as db

NAME = 'welcome_state'
CHAT_URL = 'https://t.me/coxerhub_ch'
CHANNEL_URL = 'https://t.me/coxerhub'

_LOCK = threading.Lock()


def _accepted_map() -> dict:
    data = db.get(NAME)
    accepted = data.get('accepted') if isinstance(data, dict) else None
    return accepted if isinstance(accepted, dict) else {}


def is_accepted(user_id: int | str | None) -> bool:
    if user_id is None:
        return True
    try:
        return str(int(user_id)) in _accepted_map()
    except (TypeError, ValueError, OSError):
        return True


def accept(user_id: int | str) -> None:
    key = str(int(user_id))
    with _LOCK:
        accepted = _accepted_map()
        if key in accepted:
            return
        accepted[key] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        db.set(NAME, {'accepted': accepted})
