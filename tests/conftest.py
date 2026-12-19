"""Shared fixtures for the FranklinWH tests.

The Smart Circuits tests exercise the integration's own logic against stubbed
franklinwh responses; they need no running Home Assistant instance.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import httpx
import pytest
from franklinwh.client import HttpClientFactory

from custom_components.franklinwh import cloud, config_flow
from custom_components.franklinwh import coordinator as coordinator_module
from custom_components.franklinwh.const import CONF_GATEWAY_ID
from custom_components.franklinwh.coordinator import (
    FranklinWHClient,
    FranklinWHCoordinator,
)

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
    monkeypatch.setattr(coordinator_module, "UPDATE_RETRY_DELAYS", [0, 0])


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


# --- Smart Circuits ------------------------------------------------------------

GATEWAY_ID = "10060005A02X00000001"

# Shape of a real cmdType 353 reply, trimmed to the fields the library reads.
SWITCH_USAGE = {
    "SW1ExpPower": 410,
    "SW2ExpPower": 395,
    "CarSWPower": 85,
    "SW1ExpEnergy": 12000,
    "SW2ExpEnergy": 11500,
    "CarSWExpEnergy": 71053,
    "CarSWImpEnergy": 0,
}

# Minimal getDeviceCompositeInfo result for get_stats().
COMPOSITE_INFO = {
    "runtimeData": {
        "p_sun": 1.5,
        "p_gen": 0,
        "genStat": 0,
        "p_fhp": -2.0,
        "p_uti": 0.3,
        "p_load": 1.2,
        "soc": 80,
        "kwh_fhp_chg": 1,
        "kwh_fhp_di": 2,
        "kwh_uti_in": 3,
        "kwh_uti_out": 4,
        "kwh_sun": 5,
        "kwh_gen": 0,
        "kwh_load": 6,
    }
}


def switch_config(merged: bool = False, **overrides) -> dict:
    """A cmdType 311 reply, as stored in coordinator.smart_circuit_config."""
    config = {
        "runingMode": 9322,
        "SwMerge": int(merged),
        "Sw1Name": "Water Heater",
        "Sw2Name": "Dryer" if not merged else "",
        "Sw3Name": "EV Charger",
        # SwNMode is not the live state (see coordinator.smart_circuit_relays).
        # These are the values a real gateway reported with every circuit on.
        "Sw1Mode": 0,
        "Sw2Mode": 1,
        "Sw3Mode": 0,
    }
    config.update(overrides)
    return config


@pytest.fixture
def client() -> FranklinWHClient:
    """A FranklinWHClient without a network session."""
    client = FranklinWHClient.__new__(FranklinWHClient)
    client.gateway = GATEWAY_ID
    client.skip_switch_usage = False
    return client


@pytest.fixture
def coordinator() -> FranklinWHCoordinator:
    """A coordinator with a mocked client and no running Home Assistant."""
    coordinator = FranklinWHCoordinator(MagicMock(), "user@example.com", "secret", GATEWAY_ID)
    coordinator._client = MagicMock(spec=FranklinWHClient)
    return coordinator


@pytest.fixture
def entry() -> MagicMock:
    """A config entry for the test gateway."""
    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.data = {CONF_GATEWAY_ID: GATEWAY_ID}
    return entry
