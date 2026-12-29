"""Loopback Duckling client; no content logging or cloud fallback."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

log = logging.getLogger("g4c_ctx.duckling")

TIME_GRAINS = {"hour", "minute", "second", "day", "week", "month", "year"}


class DucklingError(RuntimeError):
    pass


@dataclass(frozen=True)
class TimeMatch:
    body: str
    value: datetime
    values: tuple[datetime, ...]
    grain: str
    wall: datetime
    wall_values: tuple[datetime, ...]


@dataclass(frozen=True)
class DurationMatch:
    body: str
    seconds: int


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class DucklingClient:
    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 18739,
        timeout: float = 3.0,
    ):
        self.host = host
        self.port = int(port)
        self.timeout = float(timeout)
        self._client = build_opener(ProxyHandler({}), _NoRedirect())

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}/parse"

    def _parse(self, text: str, timezone, reftime: datetime, dimension: str) -> list[dict]:
        form = urlencode(
            {
                "text": text,
                "locale": "de_DE",
                "tz": getattr(timezone, "key", str(timezone)),
                "reftime": int(reftime.timestamp() * 1000),
                "dims": json.dumps([dimension]),
                "latent": "false",
            }
        ).encode()
        try:
            with self._client.open(self.url, data=form, timeout=self.timeout) as response:
                payload = json.load(response)
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            log.error("Duckling nicht erreichbar: %s", type(exc).__name__)
            raise DucklingError("Zeitdienst nicht erreichbar.") from exc
        if not isinstance(payload, list):
            raise DucklingError("Zeitdienst lieferte ein ungültiges Ergebnis.")
        return [item for item in payload if isinstance(item, dict)]

    def time(self, text: str, timezone, reftime: datetime) -> list[TimeMatch]:
        matches: list[TimeMatch] = []
        for item in self._parse(text, timezone, reftime, "time"):
            value = item.get("value")
            body = item.get("body")
            if not isinstance(value, dict) or not isinstance(body, str):
                continue
            if value.get("type") != "value":
                continue
            grain = value.get("grain")
            if grain not in TIME_GRAINS:
                continue
            raw = value.get("value")
            if not isinstance(raw, str):
                continue
            try:
                primary_raw = datetime.fromisoformat(raw)
                primary = primary_raw.astimezone(timezone)
                alternatives = []
                wall_alternatives = []
                for candidate in value.get("values") or []:
                    if not isinstance(candidate, dict):
                        continue
                    candidate_raw = candidate.get("value")
                    if not isinstance(candidate_raw, str):
                        continue
                    candidate_dt = datetime.fromisoformat(candidate_raw)
                    alternatives.append(candidate_dt.astimezone(timezone))
                    wall_alternatives.append(candidate_dt.replace(tzinfo=None))
            except ValueError:
                continue
            if not alternatives:
                alternatives = [primary]
                wall_alternatives = [primary_raw.replace(tzinfo=None)]
            matches.append(
                TimeMatch(
                    body=body,
                    value=primary,
                    values=tuple(alternatives),
                    grain=grain,
                    wall=primary_raw.replace(tzinfo=None),
                    wall_values=tuple(wall_alternatives),
                )
            )
        return matches

    def duration(self, text: str, timezone, reftime: datetime) -> list[DurationMatch]:
        matches: list[DurationMatch] = []
        for item in self._parse(text, timezone, reftime, "duration"):
            value = item.get("value")
            body = item.get("body")
            if not isinstance(value, dict) or not isinstance(body, str):
                continue
            normalized = value.get("normalized")
            if not isinstance(normalized, dict):
                continue
            if normalized.get("unit") != "second":
                continue
            seconds = normalized.get("value")
            if type(seconds) is not int or seconds <= 0:
                continue
            matches.append(DurationMatch(body=body, seconds=seconds))
        return matches
