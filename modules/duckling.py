"""Minimal local Duckling client with a strict loopback contract."""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from datetime import datetime, tzinfo
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

from modules.time_resolver import TimeResult, resolve


class DucklingError(RuntimeError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@dataclass
class TimeAnalysis:
    result: TimeResult
    seconds: float
    error: str | None = None


class DucklingClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 18739, timeout: float = 3.0):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._client = build_opener(ProxyHandler({}), _NoRedirect())

    def parse(self, text: str, dimension: str, reference: datetime, zone: tzinfo):
        form = urlencode({
            "text": text,
            "locale": "de_DE",
            "tz": getattr(zone, "key", str(zone)),
            "reftime": int(reference.timestamp() * 1000),
            "dims": json.dumps([dimension]),
            "latent": "false",
        }).encode()
        try:
            with self._client.open(
                f"http://{self.host}:{self.port}/parse",
                data=form,
                timeout=self.timeout,
            ) as response:
                payload = json.load(response)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            raise DucklingError(type(exc).__name__) from exc
        if not isinstance(payload, list):
            raise DucklingError("invalid payload")
        return [item for item in payload if isinstance(item, dict)]

    def analyze(self, text: str, reference: datetime, zone: tzinfo) -> TimeAnalysis:
        started = time.perf_counter()
        try:
            raw_time = self.parse(text, "time", reference, zone)
            raw_duration = self.parse(text, "duration", reference, zone)
            result = resolve(raw_time, raw_duration, reference, zone)
            return TimeAnalysis(result, round(time.perf_counter() - started, 4))
        except DucklingError as exc:
            result = TimeResult("error", reason="Zeitdienst nicht erreichbar")
            return TimeAnalysis(
                result,
                round(time.perf_counter() - started, 4),
                error=str(exc.args[0]) if exc.args else "DucklingError",
            )
