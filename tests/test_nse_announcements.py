"""Free NSE corporate announcements vendor (``nse``): filing/event headlines for .NS.

Uses NSE's unofficial JSON endpoint (no API key). Must degrade the way the router
expects: non-NSE symbol / blocked / unreachable -> VendorUnavailableError (next
vendor), empty or out-of-window -> NoMarketDataError.
"""

from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import patch

import pytest

from tradingagents.dataflows import router
from tradingagents.dataflows.errors import NoMarketDataError, VendorUnavailableError
from tradingagents.dataflows.vendors import nse


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _row(day: int, subject: str = "Board meeting outcome", symbol: str = "RELIANCE"):
    return {
        "symbol": symbol,
        "sm_name": "Reliance Industries Limited",
        "desc": subject,
        "an_dt": datetime(2026, 10, day, 10, 30).strftime("%d-%b-%Y %H:%M:%S"),
        "attchmntFile": f"/corporate/{symbol.lower()}_{day}.pdf",
    }


@pytest.mark.unit
class TestNseAnnouncementsVendor:
    def test_formats_announcements_inside_window(self):
        payload = json.dumps([_row(15, "Quarterly results"), _row(16, "Dividend")]).encode()
        with patch.object(nse, "_open_url", return_value=_Resp(payload)) as mock_open:
            out = nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")
        assert "Quarterly results" in out
        assert "Dividend" in out
        assert "Reliance Industries Limited" in out
        assert "https://www.nseindia.com/corporate/reliance_16.pdf" in out
        # one API call (session warm-up is inside _open_url seam)
        assert mock_open.call_count == 1

    def test_out_of_window_rows_are_dropped(self):
        payload = json.dumps([_row(1), _row(2)]).encode()
        with patch.object(nse, "_open_url", return_value=_Resp(payload)), pytest.raises(NoMarketDataError, match="none within"):
                nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")

    def test_empty_is_no_market_data(self):
        with patch.object(nse, "_open_url", return_value=_Resp(b"[]")), pytest.raises(NoMarketDataError):
            nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")

    def test_non_nse_symbol_never_hits_network(self):
        with patch.object(nse, "_open_url", side_effect=AssertionError("must not fetch")), pytest.raises(VendorUnavailableError, match="NSE"):
            nse.get_nse_corporate_announcements("AAPL", "2026-10-14", "2026-10-17")

    def test_http_block_is_vendor_unavailable(self):
        from urllib.error import HTTPError

        with patch.object(nse, "_open_url", side_effect=HTTPError("url", 403, "blocked", {}, None)), pytest.raises(VendorUnavailableError, match="HTTP 403"):
            nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")

    def test_network_error_is_vendor_unavailable(self):
        from urllib.error import URLError

        with patch.object(nse, "_open_url", side_effect=URLError("timed out")), pytest.raises(VendorUnavailableError, match="unreachable"):
            nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")

    def test_bad_json_is_vendor_unavailable(self):
        with patch.object(nse, "_open_url", return_value=_Resp(b"<html>blocked</html>")), pytest.raises(VendorUnavailableError, match="unreadable JSON"):
            nse.get_nse_corporate_announcements("RELIANCE.NS", "2026-10-14", "2026-10-17")


@pytest.mark.unit
class TestNseWiring:
    def test_router_registers_the_vendor(self):
        assert "nse" in router.VENDOR_METHODS["get_news"]
        assert router.VENDOR_METHODS["get_news"]["nse"] is nse.get_nse_corporate_announcements

    def test_default_news_chain_includes_nse(self):
        from tradingagents.default_config import DEFAULT_CONFIG

        chain = DEFAULT_CONFIG["data_vendors"]["news_data"]
        assert chain.split(",") == ["yfinance", "stockapi", "nse"]
