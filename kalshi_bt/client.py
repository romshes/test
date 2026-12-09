"""Minimal read-only client for Kalshi's public Trade API v2.

Only public market-data endpoints are used. No API key is needed and this
module has no code path that places, amends or cancels orders.
"""
from __future__ import annotations

import time
from typing import Any, Iterator

import requests

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"


class KalshiClient:
    def __init__(self, base_url: str = BASE_URL, max_rps: float = 8.0, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.min_interval = 1.0 / max_rps
        self.timeout = timeout
        self._last = 0.0
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "kalshi-backtester/1.0"})

    # ------------------------------------------------------------------ core
    def get(self, path: str, params: dict[str, Any] | None = None, retries: int = 5) -> dict:
        url = f"{self.base_url}/{path.lstrip('/')}"
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        backoff = 1.0
        for attempt in range(retries):
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException:
                if attempt == retries - 1:
                    raise
                time.sleep(backoff)
                backoff *= 2
                continue
            if r.status_code == 429 or r.status_code >= 500:
                retry_after = float(r.headers.get("Retry-After", backoff))
                time.sleep(max(retry_after, backoff))
                backoff *= 2
                continue
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"GET {url} failed after {retries} attempts")

    def paginate(self, path: str, key: str, params: dict[str, Any] | None = None,
                 max_pages: int | None = None) -> Iterator[dict]:
        params = dict(params or {})
        pages = 0
        while True:
            data = self.get(path, params)
            for item in data.get(key, []) or []:
                yield item
            pages += 1
            cursor = data.get("cursor")
            if not cursor or (max_pages and pages >= max_pages):
                break
            params["cursor"] = cursor

    # ------------------------------------------------------------- endpoints
    def historical_cutoff(self) -> dict:
        return self.get("historical/cutoff")

    def settled_markets(self, max_pages: int = 20, **filters) -> Iterator[dict]:
        """Recently settled markets (after the historical cutoff)."""
        params = {"status": "settled", "limit": 1000, "mve_filter": "exclude", **filters}
        if any(k in filters for k in ("series_ticker", "event_ticker", "tickers")):
            params.pop("mve_filter")  # the API rejects mve_filter combined with these
        yield from self.paginate("markets", "markets", params, max_pages)

    def historical_markets(self, max_pages: int = 20, **filters) -> Iterator[dict]:
        """Markets archived to the historical database (settled before the cutoff)."""
        params = {"limit": 1000, "mve_filter": "exclude", **filters}
        if any(k in filters for k in ("series_ticker", "event_ticker", "tickers")):
            params.pop("mve_filter")  # the API rejects mve_filter combined with these
        yield from self.paginate("historical/markets", "markets", params, max_pages)

    def series_list(self) -> list[dict]:
        """Every series with its category, frequency, fee type and lifetime volume."""
        return self.get("series", {"include_volume": "true"}).get("series", []) or []

    def series(self, series_ticker: str) -> dict:
        return self.get(f"series/{series_ticker}").get("series", {}) or {}

    def candlesticks(self, series_ticker: str, ticker: str, start_ts: int, end_ts: int,
                     period: int = 60, historical: bool = False) -> list[dict]:
        """Fetch candles, chunking so each request stays under 5,000 periods."""
        out: list[dict] = []
        span = period * 60 * 4900
        s = start_ts
        while s < end_ts:
            e = min(end_ts, s + span)
            params = {"start_ts": s, "end_ts": e, "period_interval": period}
            path = (f"historical/markets/{ticker}/candlesticks" if historical
                    else f"series/{series_ticker}/markets/{ticker}/candlesticks")
            out.extend(self.get(path, params).get("candlesticks", []) or [])
            s = e + 1
        return out
