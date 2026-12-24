"""Client for the Watts Occurrin’ connector API (https://watts-occurr.in/docs/connector-api.md)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import aiohttp

from .const import PUSH_INTERVAL, SERIAL, VENDOR

TIMEOUT = aiohttp.ClientTimeout(total=30)


class WattsError(Exception):
    """The API answered with an error, or couldn't be reached."""

    def __init__(self, code: str, status: int | None = None) -> None:
        """Keep the API's error code and HTTP status."""
        super().__init__(code if status is None else f"{status} {code}")
        self.code = code
        self.status = status


class WattsAuthError(WattsError):
    """The session is missing, expired or revoked: pair again."""


class WattsConnectionError(WattsError):
    """No answer: network down, timeout, or a 5xx. The push may or may not have been stored."""


class WattsRateLimited(WattsError):
    """A push came less than five minutes after the last one. Nothing was stored."""

    def __init__(self, next_push_at: datetime) -> None:
        """Keep when the API will accept the next push."""
        super().__init__("rate_limited", 429)
        self.next_push_at = next_push_at


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def next_push_from_429(body: Any, retry_after: str | None, now: datetime) -> datetime:
    """When to push again after a 429: nextPushAt, else Retry-After, else five minutes."""
    if isinstance(body, dict) and (when := _parse_time(body.get("nextPushAt"))):
        return when
    try:
        seconds = int(retry_after) if retry_after is not None else None
    except ValueError:
        seconds = None
    if seconds is not None and 0 <= seconds <= 3600:
        return now + timedelta(seconds=seconds)
    return now + PUSH_INTERVAL


class WattsClient:
    """Calls the API with a connector session."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str, token: str | None = None) -> None:
        """Use Home Assistant's shared HTTP session."""
        self._session = session
        self._base = base_url.rstrip("/")
        self.token = token

    async def _call(self, method: str, path: str, body: Any = None, *, auth: bool = True) -> Any:
        headers = {"Accept": "application/json"}
        if auth:
            if not self.token:
                raise WattsAuthError("authentication_required", 401)
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            async with self._session.request(
                method, self._base + path, json=body, headers=headers, timeout=TIMEOUT
            ) as response:
                try:
                    data = await response.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = None
                status = response.status
                retry_after = response.headers.get("Retry-After")
        except (aiohttp.ClientError, TimeoutError) as error:
            raise WattsConnectionError(type(error).__name__) from error

        if status < 300:
            return data
        code = data.get("error", "") if isinstance(data, dict) else ""
        if status == 401:
            raise WattsAuthError(code or "authentication_required", status)
        if status == 429 and code == "rate_limited":
            raise WattsRateLimited(next_push_from_429(data, retry_after, datetime.now(UTC)))
        if status >= 500:
            raise WattsConnectionError(code or "server_error", status)
        raise WattsError(code or "error", status)

    async def pair(self, code: str) -> dict[str, Any]:
        """Swap a connection code from the app for a connector session."""
        result = await self._call("POST", "/auth/pair", {"code": code}, auth=False)
        self.token = result["sessionToken"]
        return result

    async def status(self) -> dict[str, Any]:
        """The account's profile and connection."""
        return await self._call("GET", "/connector/status")

    async def link(self) -> dict[str, Any]:
        """Link this account to Home Assistant. Linking again is harmless."""
        return await self._call(
            "POST", "/connector/link", {"vendor": VENDOR, "serial": SERIAL, "model": "Home Assistant"}
        )

    async def push(
        self,
        samples: list[dict[str, Any]],
        energy: list[dict[str, Any]] | None = None,
        system: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Send one batch of readings, each day's kWh where the meters are known, and the system's details."""
        body: dict[str, Any] = {"serial": SERIAL, "samples": samples}
        if energy:
            body["energy"] = energy
        if system is not None:
            body["system"] = system
        return await self._call("POST", "/connector/readings", body)

    async def sign_out(self) -> None:
        """Revoke the session."""
        await self._call("DELETE", "/auth/session")
