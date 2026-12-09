"""Minimal read-only client for Kalshi's public Trade API v2.

Only public market-data endpoints are used. No API key is needed and this
module has no code path that places, amends or cancels orders.
"""
from __future__ import annotations

import time
from typing import Any, Iterator

import requests

def _f(v: Any) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"


class KalshiClient:
    def __init__(self, base_url: str = BASE_URL, max_rps: float = 8.0, timeout: float = 30.0):
        self.base_url = base_url.rstrip("/")
        self.min_interval = 1.0 / max_rps
        self.timeout = timeout
        self._last = 0.0
        self._hold_until = 0.0
        self.calls = 0
        self.throttled = 0
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json", "User-Agent": "kalshi-backtester/1.0"})

    # ------------------------------------------------------------------ core
    def get(self, path: str, params: dict[str, Any] | None = None, retries: int = 12) -> dict:
        """GET with self-pacing. Kalshi uses a token bucket (x-ratelimit-* headers);
        when it runs low we wait for the reset instead of burning retries on 429s."""
        url = f"{self.base_url}/{path.lstrip('/')}"
        params = {k: v for k, v in (params or {}).items() if v is not None and v != ""}
        backoff = 1.0
        for attempt in range(retries):
            wait = max(self.min_interval - (time.monotonic() - self._last), self._hold_until - time.monotonic())
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                r = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException:
                if attempt == retries - 1:
                    raise
                time.sleep(backoff)
                backoff = min(backoff * 2, 30)
                continue
            self._note_limits(r)
            if r.status_code == 429 or r.status_code >= 500:
                self.throttled += 1
                retry_after = _f(r.headers.get("Retry-After")) or _f(r.headers.get("x-ratelimit-reset")) or 0
                time.sleep(max(retry_after, backoff))
                backoff = min(backoff * 2, 30)
                continue
            if r.status_code == 404:
                return {}
            r.raise_for_status()
            self.calls += 1
            return r.json()
        raise RuntimeError(f"GET {url} failed after {retries} attempts")

    def _note_limits(self, r) -> None:
        remaining, cost = _f(r.headers.get("x-ratelimit-remaining")), _f(r.headers.get("x-ratelimit-cost"))
        reset = _f(r.headers.get("x-ratelimit-reset"))
        if remaining is not None and cost and reset and remaining < 2 * cost:
            self._hold_until = time.monotonic() + reset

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
