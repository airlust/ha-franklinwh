"""Shared fixtures for the FranklinWH tests."""
from __future__ import annotations

from collections.abc import Callable, Iterator

import httpx
import pytest
from franklinwh.client import HttpClientFactory

from custom_components.franklinwh import cloud, config_flow, coordinator

LOGIN_PATH = "hes-gateway/terminal/initialize/appUserOrInstallerLogin"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Let Home Assistant load custom_components/franklinwh."""
    yield


@pytest.fixture(autouse=True)
def no_retry_delays(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the retry counts but skip the waits between attempts."""
    monkeypatch.setattr(cloud, "LOGIN_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(config_flow, "VALIDATE_RETRY_DELAYS", (0, 0))
    monkeypatch.setattr(coordinator, "UPDATE_RETRY_DELAYS", [0, 0])


def login_ok(token: str = "tok") -> httpx.Response:
    return httpx.Response(200, json={"code": 200, "result": {"token": token}})


def login_bad_password() -> httpx.Response:
    return httpx.Response(
        200, json={"code": 401, "message": "Incorrect account or password"}
    )


def bad_gateway() -> httpx.Response:
    return httpx.Response(
        502, text="<html><body><h1>502 Bad Gateway</h1></body></html>"
    )


class FakeLoginServer:
    """Answers FranklinWH login requests from a script, one response per request.

    Each entry is an httpx.Response or an exception to raise. Once the script
    runs out, the last entry repeats.
    """

    def __init__(self) -> None:
        self.script: list[httpx.Response | Exception] = [login_ok()]
        self.login_requests = 0

    def answer(self, *responses: httpx.Response | Exception) -> None:
        self.script = list(responses)
        self.login_requests = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith(LOGIN_PATH):
            raise AssertionError(f"unexpected request to {request.url}")
        index = min(self.login_requests, len(self.script) - 1)
        self.login_requests += 1
        item = self.script[index]
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def login_server(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeLoginServer]:
    """Route every franklinwh HTTP client to a scripted fake login server."""
    server = FakeLoginServer()
    original: Callable[..., httpx.AsyncClient] = HttpClientFactory.factory
    HttpClientFactory.set_client_factory(
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(server.handle))
    )
    yield server
    HttpClientFactory.set_client_factory(original)


@pytest.fixture
def stats_after_login(monkeypatch: pytest.MonkeyPatch) -> object:
    """Make Client.get_stats log in for real, then return canned stats.

    The login goes through the fake login server, so the integration's login
    retry is exercised end to end. The data calls themselves are not under test.
    """
    from franklinwh import Client

    stats = object()

    async def fake_get_stats(self: Client) -> object:
        if not self.token:
            await self.refresh_token()
        return stats

    monkeypatch.setattr(Client, "get_stats", fake_get_stats)
    return stats
