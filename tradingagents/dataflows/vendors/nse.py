"""NSE (India) corporate announcements / filings-events via free NSE endpoints.

There is no free official stable EDGAR-like API for Indian equities. NSE
publishes corporate announcements (results, board meetings, investor
presentations, corporate actions, etc.) through JSON endpoints on
``nseindia.com``. These endpoints are public but unofficial and may change or
block requests, so callers must treat failures as ``VendorUnavailableError``
and let the router fall through.

The endpoint requires a browser-like session: we warm up cookies by hitting the
NSE home page before requesting the JSON API. No API key is required.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from http.cookiejar import CookieJar
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, Request, build_opener

from tradingagents.dataflows.date_window import in_window
from tradingagents.dataflows.errors import NoMarketDataError, VendorUnavailableError

logger = logging.getLogger(__name__)

_BASE = "https://www.nseindia.com"
_TIMEOUT_S = 15
_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
_HEADERS = {
    "User-Agent": _UA,
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": _BASE + "/companies-listing/corporate-filings-announcements",
    "Connection": "keep-alive",
}


def _nse_symbol(ticker: str) -> str | None:
    """Map a Yahoo-style Indian ticker to an NSE symbol, else None."""
    t = str(ticker).upper().strip()
    if t.endswith(".NS"):
        return t[:-3]
    if t.endswith(".BO"):
        # BSE tickers are not served by this NSE endpoint.
        return None
    return None


def _parse_dt(value: str | None) -> datetime | None:
    """Parse NSE date/time fields (several formats observed)."""
    if not value:
        return None
    raw = str(value).strip()
    for fmt in (
        "%d-%b-%Y %H:%M:%S",
        "%d-%b-%Y %H:%M",
        "%d-%b-%Y",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(raw, fmt)
        except ValueError:
            continue
    return None


def _open_url(url: str, timeout: int = _TIMEOUT_S):
    """Open a URL with an NSE-friendly session (cookie warm-up + headers).

    A fresh opener (cookie jar) is used per call so tests can patch this single
    seam and so state does not leak across runs.
    """
    jar = CookieJar()
    opener = build_opener(HTTPCookieProcessor(jar))
    # Warm up cookies. Failure here is non-fatal; the API request will surface it.
    try:
        warm = Request(_BASE, headers={**_HEADERS, "Accept": "text/html,*/*"})
        with opener.open(warm, timeout=timeout):
            pass
    except Exception as e:
        logger.debug("NSE warm-up failed (continuing): %s", e)

    req = Request(url, headers=_HEADERS)
    return opener.open(req, timeout=timeout)


def _fetch_announcements(symbol: str, start_date: str, end_date: str) -> list[dict]:
    """Fetch raw announcement rows from NSE for a symbol and date range."""
    # NSE expects dd-mm-yyyy
    start = datetime.fromisoformat(str(start_date)).strftime("%d-%m-%Y")
    end = datetime.fromisoformat(str(end_date)).strftime("%d-%m-%Y")
    qs = urlencode(
        {
            "index": "equities",
            "symbol": symbol,
            "from_date": start,
            "to_date": end,
        }
    )
    url = f"{_BASE}/api/corporate-announcements?{qs}"
    try:
        with _open_url(url) as resp:
            body = resp.read()
    except HTTPError as e:
        # 404/400 for unknown symbol; 401/403 for blocked session.
        if e.code in (400, 404):
            raise NoMarketDataError(f"NSE has no corporate announcements for {symbol!r}") from e
        raise VendorUnavailableError(f"NSE announcements endpoint answered HTTP {e.code} for {symbol}") from e
    except (URLError, TimeoutError, OSError) as e:
        raise VendorUnavailableError(f"NSE announcements unreachable for {symbol}: {e}") from e

    try:
        payload = json.loads(body)
    except ValueError as e:
        # Block pages / HTML come back as non-JSON.
        raise VendorUnavailableError(f"NSE returned unreadable JSON for {symbol}: {e}") from e

    # The endpoint returns a list of rows (or occasionally a dict wrapper).
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = payload.get("rows") or payload.get("data") or []
    else:
        rows = []
    if not isinstance(rows, list):
        rows = []
    return [r for r in rows if isinstance(r, dict)]


def _attachment_url(row: dict) -> str | None:
    # NSE uses different keys across responses.
    for key in ("attchmntFile", "attchmntText", "attachment", "pdfFile", "fileName"):
        val = row.get(key)
        if not val:
            continue
        s = str(val).strip()
        if s.startswith("http://") or s.startswith("https://"):
            return s
        # Relative paths like "/corporate/..." or "https://..." variants handled above.
        if s.startswith("/"):
            return _BASE + s
        # Some rows give just a filename under the common content path.
        if s.lower().endswith(".pdf") or s.lower().endswith(".xml") or s.lower().endswith(".xbrl"):
            return _BASE + "/" + s.lstrip("/")
        # Fall back: treat as text/relative.
        return _BASE + "/" + s.lstrip("/")
    return None


def get_nse_corporate_announcements(ticker: str, start_date: str, end_date: str) -> str:
    """Corporate announcements / filing events for an NSE symbol in a date window.

    Free, unofficial NSE endpoint. Returns a readable list of announcement
    subjects with timestamps and attachment links so the analyst can cite the
    exchange filing.
    """
    symbol = _nse_symbol(ticker)
    if symbol is None:
        raise VendorUnavailableError(f"NSE announcements vendor serves NSE (.NS) symbols only, not {ticker!r}")

    rows = _fetch_announcements(symbol, start_date, end_date)
    if not rows:
        raise NoMarketDataError(f"NSE returned no corporate announcements for {symbol} in {start_date}..{end_date}")

    start_dt = datetime.fromisoformat(str(start_date))
    end_dt = datetime.fromisoformat(str(end_date))

    items = []
    for row in rows:
        dt = _parse_dt(row.get("an_dt") or row.get("sort_date") or row.get("BroadcastDateTime") or row.get("dissemDT"))
        # If NSE already date-filtered, keep rows even when dt is unparseable;
        # but when we can parse, enforce the window (look-ahead safe).
        if dt is not None and not in_window(dt, start_dt, end_dt):
            continue
        items.append((dt, row))

    if not items:
        raise NoMarketDataError(
            f"NSE returned {len(rows)} announcements for {symbol}, none within {start_date}..{end_date}"
        )

    items.sort(key=lambda p: p[0] or datetime.min, reverse=True)

    lines = [
        f"NSE corporate announcements for {symbol} ({ticker}) — {len(items)} item(s) in {start_date}..{end_date}:",
        "",
    ]
    for dt, row in items[:60]:
        subject = (row.get("desc") or row.get("attchmntText") or row.get("subject") or row.get("sm_name") or "(no subject)")
        subject = " ".join(str(subject).split())
        company = row.get("sm_name") or row.get("comp") or symbol
        when = (row.get("an_dt") or row.get("BroadcastDateTime") or row.get("dissemDT") or (dt.isoformat(sep=" ") if dt else "undated"))
        category = row.get("attchmntText") or row.get("HEADLINE") or ""
        url = _attachment_url(row)
        head = f"- [{when}] {company}: {subject}"
        if category and str(category).strip() and str(category).strip() not in str(subject):
            # avoid repeating the same text; keep as note when different
            cat = " ".join(str(category).split())
            if cat.lower() != str(subject).lower():
                head += f" | Note: {cat}"
        if url:
            head += f" | Attachment: {url}"
        lines.append(head)

    if len(items) > 60:
        lines.append("")
        lines.append(f"({len(items) - 60} more announcements omitted.)")
    return "\n".join(lines)
