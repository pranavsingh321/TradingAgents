"""Local NSE analyzer news vendor (``stockapi``): Indian RSS for .NS/.BO symbols.

Yahoo carries no tagged news for most NSE/BSE symbols. The vendor asks the
local analyzer (../stock Go server) for Economic Times / Mint / Moneycontrol /
NDTV Profit headlines, and must degrade in the ways the router expects:
server down → VendorUnavailableError (next vendor), symbol outside its NIFTY
500 watchlist or nothing in the window → NoMarketDataError (next vendor,
never "the company has no news").
"""

from __future__ import annotations

import json
from datetime import datetime
from email.utils import format_datetime
from unittest.mock import patch

import pytest

from tradingagents.dataflows import router
from tradingagents.dataflows.config import set_config
from tradingagents.dataflows.errors import (
    NoMarketDataError,
    VendorNotConfiguredError,
    VendorUnavailableError,
)
from tradingagents.dataflows.vendors import stockapi


def _article(day: int, title: str = "KECL beats estimates", source: str = "Economic Times"):
    return {
        "title": title,
        "source": source,
        "url": f"https://example.com/{title.split()[0].lower()}-{day}",
        "published": format_datetime(datetime(2026, 10, day, 9, 30)),
        "sentiment_score": 0.4,
    }


def _payload(*articles):
    return {"articles": list(articles), "total_articles": len(articles)}


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


@pytest.mark.unit
class TestStockapiNewsVendor:
    def test_formats_articles_inside_the_window(self):
        payload = json.dumps(_payload(_article(15), _article(16, "Order win"))).encode()
        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", return_value=_Resp(payload)):
            out = stockapi.get_news_stockapi("KECL.NS", "2026-10-14", "2026-10-16")
        assert "KECL beats estimates" in out
        assert "Order win" in out
        assert "Economic Times" in out
        assert "+0.40" in out

    def test_articles_outside_the_window_are_dropped(self):
        payload = json.dumps(_payload(_article(1), _article(2))).encode()
        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", return_value=_Resp(payload)), pytest.raises(NoMarketDataError, match="none dated"):
                stockapi.get_news_stockapi("KECL.NS", "2026-10-14", "2026-10-16")

    def test_no_articles_is_no_market_data(self):
        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", return_value=_Resp(json.dumps(_payload()).encode())), pytest.raises(NoMarketDataError, match="no articles"):
                stockapi.get_news_stockapi("KECL.NS", "2026-10-14", "2026-10-16")

    def test_unknown_symbol_is_no_market_data(self):
        from urllib.error import HTTPError

        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", side_effect=HTTPError("url", 400, "unknown", {}, None)), pytest.raises(NoMarketDataError, match="does not know"):
                stockapi.get_news_stockapi("TINY.NS", "2026-10-14", "2026-10-16")

    def test_server_down_is_vendor_unavailable(self):
        from urllib.error import URLError

        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", side_effect=URLError("connection refused")), pytest.raises(VendorUnavailableError, match="unreachable"):
                stockapi.get_news_stockapi("KECL.NS", "2026-10-14", "2026-10-16")

    def test_non_indian_symbol_never_reaches_the_network(self):
        set_config({"stockapi_base_url": "http://nse-analyzer.test:8083"})
        with patch.object(stockapi, "urlopen", side_effect=AssertionError("must not fetch")), pytest.raises(VendorUnavailableError, match="NSE/BSE"):
                stockapi.get_news_stockapi("NVDA", "2026-10-14", "2026-10-16")

    def test_empty_base_url_is_not_configured(self):
        set_config({"stockapi_base_url": ""})
        with pytest.raises(VendorNotConfiguredError, match="TRADINGAGENTS_STOCKAPI_URL"):
            stockapi.get_news_stockapi("KECL.NS", "2026-10-14", "2026-10-16")


@pytest.mark.unit
class TestStockapiWiring:
    def test_router_registers_the_vendor(self):
        assert "stockapi" in router.VENDOR_METHODS["get_news"]

    def test_default_news_chain_falls_through_to_stockapi(self):
        from tradingagents.default_config import DEFAULT_CONFIG

        chain = DEFAULT_CONFIG["data_vendors"]["news_data"]
        # stockapi is the local Indian RSS fallback; nse adds free exchange announcements.
        assert chain.split(",")[:2] == ["yfinance", "stockapi"]
        assert "nse" in chain.split(",")

    def test_env_override_is_declared(self):
        from tradingagents.default_config import _ENV_OVERRIDES

        assert _ENV_OVERRIDES["TRADINGAGENTS_STOCKAPI_URL"] == "stockapi_base_url"
