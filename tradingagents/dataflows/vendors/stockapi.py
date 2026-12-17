"""Indian ticker news from the local NSE analyzer (the ``../stock`` Go server).

Yahoo Finance carries no news tagged with most NSE/BSE symbols, so an Indian
run's News Analyst otherwise sees nothing. The local analyzer serves Indian
financial RSS headlines (Economic Times, Mint, Moneycontrol, NDTV Profit)
matched against the company, each with a sentiment score:

    GET {stockapi_base_url}/api/news?symbol=RELIANCE.NS

The server's deploy script runs it as ``bin/server -addr :8083 -base-path /stock``,
so the default base URL is ``http://127.0.0.1:8083/stock``.

The server accepts the Yahoo exchange-suffixed symbol or the bare NSE code,
and only knows its NIFTY 500 watchlist — anything else is "no data here"
(try the next vendor), never "this company has no news". A server that is
not running makes the vendor unavailable, which the router also treats as
try-the-next-vendor.

The base URL is ``stockapi_base_url`` in config (env override
``TRADINGAGENTS_STOCKAPI_URL``); an empty value disables the vendor.
"""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import datetime
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

from tradingagents.dataflows.config import get_config
from tradingagents.dataflows.date_window import in_window
from tradingagents.dataflows.errors import (
    NoMarketDataError,
    VendorNotConfiguredError,
    VendorUnavailableError,
)

logger = logging.getLogger(__name__)

_TIMEOUT_S = 10
_UA = "tradingagents/0.7 (+https://github.com/TauricResearch/TradingAgents)"


def _base_url() -> str | None:
    base = (get_config().get("stockapi_base_url") or "").strip().rstrip("/")
    return base or None


def _published_dt(raw: str | None) -> datetime | None:
    """Parse the RSS PubDate (RFC 822); None when missing or malformed."""
    if not raw:
        return None
    with contextlib.suppress(ValueError, TypeError):
        dt = parsedate_to_datetime(str(raw))
        return dt
    with contextlib.suppress(ValueError, TypeError):
        return datetime.fromisoformat(str(raw))
    return None


def _fetch_news_json(ticker: str, base: str) -> dict:
    """One GET to the analyzer; raises the typed vendor errors."""
    url = f"{base}/api/news?symbol={quote(str(ticker))}"
    req = Request(url, headers={"User-Agent": _UA})
    try:
        with urlopen(req, timeout=_TIMEOUT_S) as resp:
            return json.loads(resp.read())
    except HTTPError as e:
        if e.code == 400:
            # Outside the analyzer's NIFTY 500 watchlist: no data for this symbol.
            raise NoMarketDataError(f"stockapi does not know symbol {ticker!r}") from e
        raise VendorUnavailableError(f"stockapi answered HTTP {e.code} for {ticker}") from e
    except (URLError, TimeoutError, OSError) as e:
        raise VendorUnavailableError(f"stockapi unreachable for {ticker}: {e}") from e
    except ValueError as e:
        raise VendorUnavailableError(f"stockapi returned unreadable JSON for {ticker}: {e}") from e


def get_news_stockapi(ticker: str, start_date: str, end_date: str) -> str:
    """Indian RSS headlines for ``ticker`` inside the window, from the local analyzer."""
    base = _base_url()
    if base is None:
        raise VendorNotConfiguredError(
            "stockapi_base_url is empty; set TRADINGAGENTS_STOCKAPI_URL to the "
            "NSE analyzer base URL (e.g. http://127.0.0.1:8083/stock) to enable it."
        )
    if not str(ticker).upper().endswith((".NS", ".BO")):
        raise VendorUnavailableError(f"stockapi serves NSE/BSE symbols only, not {ticker!r}")

    payload = _fetch_news_json(ticker, base)
    articles = payload.get("articles") or []
    if not articles:
        raise NoMarketDataError(f"stockapi holds no articles for {ticker}")

    start_dt = datetime.fromisoformat(str(start_date))
    end_dt = datetime.fromisoformat(str(end_date))
    dated = [(_published_dt(a.get("published")), a) for a in articles]
    kept = [(dt, a) for dt, a in dated if in_window(dt, start_dt, end_dt)]
    kept.sort(key=lambda pair: pair[0] or datetime.min, reverse=True)
    limit = int(get_config().get("news_article_limit", 20))
    kept = kept[:limit]

    if not kept:
        raise NoMarketDataError(
            f"stockapi holds {len(articles)} articles for {ticker}, "
            f"none dated {start_date}..{end_date}"
        )

    lines = [
        f"Indian financial press for {ticker} — {len(kept)} of {len(articles)} matched "
        f"articles dated {start_date}..{end_date}, from Economic Times, Mint, "
        "Moneycontrol and NDTV Profit via the local NSE analyzer:",
        "",
    ]
    for _pub, a in kept:
        title = a.get("title") or "(untitled)"
        source = a.get("source") or "unknown source"
        url = a.get("url") or ""
        when = a.get("published") or "undated"
        head = f"- [{title}]({url}) — {source}, {when}" if url else f"- {title} — {source}, {when}"
        sentiment = a.get("sentiment_score")
        if isinstance(sentiment, (int, float)):
            head += f" (sentiment {sentiment:+.2f})"
        lines.append(head)

    omitted = len(articles) - len(kept)
    if omitted > 0:
        lines += ["", f"{omitted} further articles fell outside the window and were omitted."]
    return "\n".join(lines)
