import pytest


@pytest.fixture(autouse=True)
def _instant_listing_confirm(monkeypatch):
    import bot.core as core
    monkeypatch.setattr(core.MarketBridge, "_CONFIRM_DELAYS", (0,))


@pytest.fixture(autouse=True)
def _isolated_premium_book(monkeypatch):
    from ctrl import tg_style_mw
    from lib.tg_style import PremiumBook
    monkeypatch.setattr(tg_style_mw, "BOOK", PremiumBook())
