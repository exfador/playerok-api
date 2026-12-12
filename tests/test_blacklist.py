import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import bot.core as core
from lib import blacklist
from pok.defs import DealStage
import tests.test_order_pipeline as pipeline
from tests.test_event_handlers import FakePanel, deal_with, fire, frame
from tests.test_order_pipeline import BUYER, CHAT_ID, DEAL_ID, chat_updated_frame, dispatch, run_feed_frame

engine = pipeline.engine


class Store(dict):
    def read(self):
        import copy
        return copy.deepcopy(self.setdefault("blacklist", {"entries": [], "refund_deals": False, "notify": True}))

    def write(self, value):
        import copy
        self["blacklist"] = copy.deepcopy(value)


@pytest.fixture
def store(monkeypatch):
    data = Store()
    monkeypatch.setattr(blacklist, "_read", data.read)
    monkeypatch.setattr(blacklist, "_write", data.write)
    return data


def test_add_find_by_id_and_username(store):
    blacklist.add("id-1", "Spammer", "спам")
    assert blacklist.find("id-1")["reason"] == "спам"
    assert blacklist.find(None, "@spammer")
    assert blacklist.find("id-2", "spammer") is None
    blacklist.add(None, "nick_only")
    assert blacklist.find("any-id", "NICK_ONLY")


def test_readding_replaces_entry(store):
    blacklist.add("id-1", "a", "old")
    blacklist.add("id-1", "a", "new", days=3)
    rows = blacklist.entries()
    assert len(rows) == 1 and rows[0]["reason"] == "new" and rows[0]["until"]


def test_temporary_ban_expires(store, monkeypatch):
    from datetime import datetime, timedelta, timezone
    blacklist.add("id-1", "a", days=1)
    assert blacklist.find("id-1")
    later = datetime.now(timezone.utc) + timedelta(days=2)
    monkeypatch.setattr(blacklist, "_now", lambda: later)
    assert blacklist.find("id-1") is None
    blacklist.add("id-2", "b")
    assert [row["id"] for row in blacklist.entries(include_expired=True)] == ["id-2"]


def test_remove_by_id_or_username(store):
    blacklist.add("id-1", "a")
    blacklist.add(None, "b")
    assert blacklist.remove("id-1")
    assert blacklist.remove("@B")
    assert not blacklist.remove("missing")
    assert blacklist.entries() == []


def test_username_follows_rename(store):
    blacklist.add("id-1", "old")
    blacklist.remember_username("id-1", "new")
    assert blacklist.find(None, "new")["id"] == "id-1"


@pytest.mark.parametrize("text, expected", [
    ("nick", ("nick", None, "")),
    ("@nick 7д спам в чате", ("nick", 7, "спам в чате")),
    ("nick 30d", ("nick", 30, "")),
    ("nick мошенник", ("nick", None, "мошенник")),
])
def test_parse_request(text, expected):
    assert blacklist.parse_request(text) == expected


@pytest.mark.parametrize("text", ["", "   ", "x" * 65])
def test_parse_request_rejects(text):
    with pytest.raises(ValueError):
        blacklist.parse_request(text)


def test_add_validates(store):
    with pytest.raises(ValueError):
        blacklist.add(None, "")
    with pytest.raises(ValueError):
        blacklist.add("id", "a", days=0)


def test_options_toggle(store):
    blacklist.set_option("refund_deals", True)
    assert blacklist.settings() == {"refund_deals": True, "notify": True}
    with pytest.raises(KeyError):
        blacklist.set_option("other", True)


@pytest.fixture
def bridge(engine, monkeypatch, store):
    panel = FakePanel()
    monkeypatch.setattr(core, "_get_panel", lambda: panel)
    monkeypatch.setattr(core, "_get_panel_loop", lambda: "loop")
    monkeypatch.setattr(core.asyncio, "run_coroutine_threadsafe", lambda coro, loop: None)
    instance = engine.engine
    instance.config["alerts"] = {"enabled": True, "on": {}}
    instance.custom_commands = {"items": [{"id": "c1", "trigger": "!инфо", "events": [], "reply_lines": ["24/7"]}]}
    instance._seller_calls = {}
    instance._thread_chat_handles = {}
    instance.stats = SimpleNamespace(deals_completed=0, deals_refunded=0, earned_money=0)
    engine.store.files["messages"].update({
        "deal_sent": {"enabled": True, "text": ["Заказ отправлен"]},
        "deal_confirmed": {"enabled": True, "text": ["Спасибо"]},
        "new_review": {"enabled": True, "text": ["Спасибо за отзыв"]},
    })
    return SimpleNamespace(engine=instance, account=engine.account, sent=engine.sent, panel=panel, store=engine.store,
                           pipeline=engine)


def test_banned_buyer_messages_skip_commands_but_are_marked(bridge):
    blacklist.add(BUYER, "buyer")
    fire(bridge.engine, run_feed_frame(frame("!инфо")))
    assert bridge.sent == []
    assert len(bridge.panel.events) == 1 and "⛔ ЧС" in bridge.panel.events[0]
    assert BUYER not in bridge.engine.initialized_users


def test_banned_buyer_messages_can_be_silenced(bridge):
    blacklist.add(BUYER, "buyer")
    blacklist.set_option("notify", False)
    fire(bridge.engine, run_feed_frame(frame("привет")))
    assert bridge.panel.events == []


def test_unbanned_buyer_still_served(bridge):
    blacklist.add("someone-else", "other")
    fire(bridge.engine, run_feed_frame(frame("!инфо")))
    assert bridge.sent == [(CHAT_ID, "24/7")]


def test_banned_order_gets_no_automation(bridge):
    blacklist.add(BUYER, "buyer")
    dispatch(bridge.engine, run_feed_frame(chat_updated_frame()))
    assert bridge.sent == []
    assert bridge.store.files["auto_deliveries"][0]["goods"] == ["KEY-AAA", "KEY-BBB"]
    bridge.account.patch_deal.assert_not_called()


def test_banned_order_refunded_when_enabled(bridge):
    blacklist.add(BUYER, "buyer")
    blacklist.set_option("refund_deals", True)
    dispatch(bridge.engine, run_feed_frame(chat_updated_frame()))
    bridge.account.patch_deal.assert_called_once_with(DEAL_ID, DealStage.ROLLED_BACK)
    assert bridge.sent == []


def test_refund_failure_is_reported(bridge, monkeypatch):
    blacklist.add(BUYER, "buyer")
    blacklist.set_option("refund_deals", True)
    bridge.account.patch_deal = Mock(side_effect=RuntimeError("boom"))
    emitted = []
    monkeypatch.setattr(core.MarketBridge, "_emit", staticmethod(lambda text, kb=None, url=None: emitted.append(text)))
    bridge.engine._refund_banned(deal_with(status="PAID"))
    assert any("Возврат не выполнен" in text for text in emitted)


def test_banned_buyer_gets_no_stage_or_review_messages(bridge):
    blacklist.add(BUYER, "buyer")
    sent = deal_with(status="SENT")
    event = SimpleNamespace(deal=sent, chat=SimpleNamespace(id=CHAT_ID), type=None)
    asyncio.run(core.MarketBridge._on_stage(bridge.engine, event))
    review = deal_with(testimonial={"id": "r", "rating": 5, "text": "ok", "createdAt": "2026-10-05T10:00:00.000Z",
                                    "creator": {"id": BUYER, "username": "buyer"}})
    asyncio.run(core.MarketBridge._on_review_new(bridge.engine, SimpleNamespace(deal=review, chat=SimpleNamespace(id=CHAT_ID))))
    assert bridge.sent == []


def test_blacklist_read_error_does_not_break_handlers(bridge, monkeypatch):
    monkeypatch.setattr(blacklist, "is_blocked", Mock(side_effect=OSError("disk")))
    fire(bridge.engine, run_feed_frame(frame("!инфо")))
    assert bridge.sent == [(CHAT_ID, "24/7")]


def test_ban_button_swaps_in_notification_keyboard():
    from ctrl.blacklist import _swap_ban_button
    from ctrl.ui.main import fac_029
    markup = fac_029("buyer", CHAT_ID)
    texts = [b.text for row in markup.inline_keyboard for b in row]
    assert "⛔  В ЧС" in texts
    swapped = _swap_ban_button(markup, "buyer", True)
    texts = [b.text for row in swapped.inline_keyboard for b in row]
    assert "✅  Убрать из ЧС" in texts and "⛔  В ЧС" not in texts


def test_panel_ban_resolves_user_id(store, monkeypatch):
    from ctrl import blacklist as panel_blacklist
    account = SimpleNamespace(load_user=Mock(return_value=SimpleNamespace(id="real-id", username="Buyer")))
    monkeypatch.setattr(core, "active_engine", lambda: SimpleNamespace(account=account))
    monkeypatch.setattr(core, "live_bridge", lambda: SimpleNamespace(account=account))
    entry = asyncio.run(panel_blacklist.ban("buyer", 7, "спам", 1))
    assert entry["id"] == "real-id" and entry["username"] == "Buyer"
    assert blacklist.find("real-id")


def test_panel_ban_falls_back_to_username(store, monkeypatch):
    from ctrl import blacklist as panel_blacklist
    account = SimpleNamespace(load_user=Mock(side_effect=RuntimeError("net")))
    monkeypatch.setattr(core, "live_bridge", lambda: SimpleNamespace(account=account))
    entry = asyncio.run(panel_blacklist.ban("ghost", None, "", 1))
    assert entry["id"] is None and blacklist.find(None, "ghost")
