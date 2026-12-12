import asyncio
import json

import pytest

from ctrl.cb import CX
from lib import welcome
from lib.db import AppDb
from tests.test_panel_smoke import ADMIN, callback_update, run_all, smoke_panel, text_update  # noqa: F401


def buttons(markup):
    return [(b.text, b.url, b.callback_data) for row in markup.inline_keyboard for b in row]


@pytest.fixture
def panel(smoke_panel, monkeypatch):  # noqa: F811
    instance, session = smoke_panel
    session.markups = []
    original = session.make_request

    async def record(bot, method, timeout=None):
        markup = getattr(method, "reply_markup", None)
        if markup is not None and type(method).__name__ in {"SendMessage", "EditMessageText"}:
            session.markups.append((getattr(method, "text", ""), markup))
        return await original(bot, method, timeout)

    session.make_request = record
    return instance, session


def last_screen(session):
    return session.markups[-1]


def test_first_start_shows_welcome_with_links(panel):
    instance, session = panel
    assert not run_all(instance, [("/start", text_update("/start"), None)])
    text, markup = last_screen(session)
    assert "спасибо за установку" in text
    assert buttons(markup) == [
        ("💬 Вступить в чат", "https://t.me/coxerhub_ch", None),
        ("📢 Подписаться на канал", "https://t.me/coxerhub", None),
        ("Далее ➜", None, CX.welcome_next),
    ]
    assert not welcome.is_accepted(ADMIN)


def test_next_saves_flag_and_opens_main_menu(panel, tmp_path):
    instance, session = panel
    assert not run_all(instance, [("next", callback_update(CX.welcome_next), None)])
    text, _ = last_screen(session)
    assert "Главное меню" in text
    assert welcome.is_accepted(ADMIN)
    stored = json.loads((tmp_path / "db" / "welcome_state.json").read_text())
    assert list(stored["accepted"]) == [str(ADMIN)]
    assert not run_all(instance, [("/start", text_update("/start"), None)])
    assert "Главное меню" in last_screen(session)[0]


def test_welcome_repeats_until_next_is_pressed(panel):
    instance, session = panel
    run_all(instance, [("/start", text_update("/start"), None), ("/start", text_update("/start"), None)])
    assert all("спасибо за установку" in text for text, _ in session.markups)


def test_flag_is_per_admin(panel):
    welcome.accept(111)
    assert welcome.is_accepted(111)
    assert not welcome.is_accepted(ADMIN)
    welcome.accept(111)
    assert len(AppDb.get("welcome_state")["accepted"]) == 1


def test_password_login_shows_welcome(panel, monkeypatch):
    instance, session = panel
    import ctrl.cmd
    monkeypatch.setattr(ctrl.cmd, "_GATE_FAILURES", {})
    from lib import cfg as cfgmod
    config = cfgmod.AppConf.read("config")
    config["bot"]["admins"] = []
    config["bot"]["password_hash"] = cfgmod.hash_password("secret-pass")
    cfgmod.AppConf.write("config", config)
    assert not run_all(instance, [("pass", text_update("secret-pass"), "PduGateGrp:pdu_gate_secret")])
    assert "спасибо за установку" in last_screen(session)[0]


def test_startup_message_respects_flag(panel):
    instance, session = panel
    asyncio.run(instance._send_startup_message())
    assert "спасибо за установку" in last_screen(session)[0]
    welcome.accept(ADMIN)
    asyncio.run(instance._send_startup_message())
    assert "Главное меню" in last_screen(session)[0]


@pytest.mark.parametrize("content", ["{broken", "[]", '{"accepted": []}'])
def test_broken_state_file_never_locks_admin_out(panel, tmp_path, content):
    path = tmp_path / "db" / "welcome_state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    welcome.accept(ADMIN)
    assert welcome.is_accepted(ADMIN)
