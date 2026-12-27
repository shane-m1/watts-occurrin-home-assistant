"""Shared fixtures, including a fake Watts Occurrin’ API that enforces the real rules."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from aiohttp import ClientConnectionError
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker, AiohttpClientMockResponse

from custom_components.watts_occurrin.const import DEFAULT_API_URL

OWNER = "a" * 64
TOKEN = "s" * 43
CODE = "K7QM-4XRT"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Load custom_components/watts_occurrin in every test."""
    yield


class FakeWatts:
    """The connector API as https://watts-occurr.in/docs/connector-api.md describes it."""

    def __init__(self) -> None:
        self.profile: dict[str, Any] | None = {"displayName": "Sunny Side"}
        self.connection: dict[str, Any] | None = None
        self.valid_codes = {CODE.replace("-", "")}
        self.token_valid = True
        self.offline = False
        self.server_error = False
        self.last_push_at = None
        self.pushes: list[tuple[Any, list[dict[str, Any]]]] = []
        self.refused: list[Any] = []
        self.energy: list[Any] = []
        self.refuse_energy = False
        self.system: list[Any] = []
        self.refuse_system = False
        self.signed_out = False
        # When the API wants past readings sent again; None never asks.
        self.history: str | None = None

    def reply(self, method, url, status=200, body=None, headers=None):
        return AiohttpClientMockResponse(method, url, status=status, json=body, headers=headers)

    async def handle(self, method, url, data):
        if self.offline:
            return AiohttpClientMockResponse(method, url, exc=ClientConnectionError("offline"))
        path = url.path.split("/api/v1", 1)[1]
        now = dt_util.utcnow()
        if path == "/auth/pair":
            code = (data or {}).get("code", "").upper().replace("-", "").replace(" ", "")
            if code not in self.valid_codes:
                return self.reply(method, url, 400, {"error": "invalid_code"})
            self.valid_codes.discard(code)
            self.token_valid = True
            return self.reply(
                method,
                url,
                200,
                {
                    "sessionToken": TOKEN,
                    "ownerId": OWNER,
                    "scope": "connector",
                    "expiresAt": "2027-12-19T12:00:00.000Z",
                },
            )
        if not self.token_valid:
            return self.reply(method, url, 401, {"error": "authentication_required"})
        if path == "/auth/session":
            self.signed_out = True
            self.token_valid = False
            return self.reply(method, url, 204)
        if path == "/connector/status":
            return self.reply(
                method, url, 200, {"ownerId": OWNER, "profile": self.profile, "connection": self.connection}
            )
        if path == "/connector/link":
            if not self.profile:
                return self.reply(method, url, 409, {"error": "profile_required"})
            if self.connection and self.connection["vendor"] != data["vendor"]:
                return self.reply(method, url, 409, {"error": "already_connected"})
            created = self.connection is None
            self.connection = {"vendor": data["vendor"], "serial": data["serial"], "kind": "push"}
            return self.reply(method, url, 201 if created else 200, {"status": "connected", "serial": data["serial"]})
        if path == "/connector/readings":
            if self.connection is None or data.get("serial") != self.connection["serial"]:
                return self.reply(method, url, 409, {"error": "not_linked"})
            assert 1 <= len(data["samples"]) <= 500
            if self.refuse_energy and "energy" in data:
                return self.reply(method, url, 400, {"error": "invalid_energy"})
            if self.refuse_system and "system" in data:
                return self.reply(method, url, 400, {"error": "invalid_system"})
            if self.last_push_at and now - self.last_push_at < timedelta(minutes=5):
                wait = self.last_push_at + timedelta(minutes=5) - now
                seconds = int(wait.total_seconds() + 0.999)
                self.refused.append(now)
                return self.reply(
                    method,
                    url,
                    429,
                    {
                        "error": "rate_limited",
                        "retryAfterSeconds": seconds,
                        "nextPushAt": (now + wait).isoformat().replace("+00:00", "Z"),
                    },
                    {"Retry-After": str(seconds)},
                )
            self.last_push_at = now
            if self.server_error:
                return self.reply(method, url, 500, {"error": "internal_error"})
            self.pushes.append((now, data["samples"]))
            self.energy.append(data.get("energy"))
            self.system.append(data.get("system"))
            answer = {"accepted": len(data["samples"]), "ignored": 0}
            if self.history:
                answer["history"] = self.history
            return self.reply(method, url, 200, answer)
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def watts(aioclient_mock: AiohttpClientMocker) -> FakeWatts:
    """A fake API behind Home Assistant's HTTP session."""
    fake = FakeWatts()
    for method in ("get", "post", "delete"):
        for path in ("/auth/pair", "/auth/session", "/connector/status", "/connector/link", "/connector/readings"):
            aioclient_mock.request(method, DEFAULT_API_URL + path, side_effect=fake.handle)
    return fake
