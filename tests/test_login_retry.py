"""Login retries through FranklinWH cloud outages (intermittent HTTP 502s)."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from franklinwh.client import GatewayOfflineException, InvalidCredentialsException
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.franklinwh.cloud import (
    LoginUnavailable,
    RetryingTokenFetcher,
    is_cloud_outage,
)
from custom_components.franklinwh.const import CONF_GATEWAY_ID, DOMAIN
from custom_components.franklinwh.coordinator import FranklinWHCoordinator

from .conftest import bad_gateway, login_bad_password, login_ok

USER_INPUT = {
    CONF_EMAIL: "ben@example.com",
    CONF_PASSWORD: "hunter2",
    CONF_GATEWAY_ID: "10060005A02X12345678",
}


# --- The login itself ------------------------------------------------------


async def test_login_rides_out_502s(login_server) -> None:
    login_server.answer(bad_gateway(), bad_gateway(), login_ok("fresh"))

    token = await RetryingTokenFetcher("a", "b").get_token()

    assert token == "fresh"
    assert login_server.login_requests == 3


async def test_login_gives_up_after_repeated_502s(login_server) -> None:
    login_server.answer(bad_gateway())

    with pytest.raises(LoginUnavailable):
        await RetryingTokenFetcher("a", "b").get_token()

    assert login_server.login_requests == 3


async def test_login_retries_timeouts_and_refused_connections(login_server) -> None:
    login_server.answer(
        httpx.ConnectTimeout("slow"), httpx.ConnectError("refused"), login_ok()
    )

    assert await RetryingTokenFetcher("a", "b").get_token() == "tok"
    assert login_server.login_requests == 3


async def test_bad_password_is_not_retried(login_server) -> None:
    login_server.answer(login_bad_password())

    with pytest.raises(InvalidCredentialsException):
        await RetryingTokenFetcher("a", "b").get_token()

    assert login_server.login_requests == 1


async def test_client_errors_are_not_retried(login_server) -> None:
    login_server.answer(httpx.Response(403, text="Forbidden"))

    with pytest.raises(httpx.HTTPStatusError):
        await RetryingTokenFetcher("a", "b").get_token()

    assert login_server.login_requests == 1


@pytest.mark.parametrize(
    ("body", "outage"),
    [
        ("<html><h1>502 Bad Gateway</h1></html>", True),
        ("", True),
        ('{"code": 200, "result": ', False),
    ],
)
def test_only_error_pages_count_as_outages(body: str, outage: bool) -> None:
    with pytest.raises(json.JSONDecodeError) as err:
        json.loads(body)
    assert is_cloud_outage(err.value) is outage


# --- Config flow (a new install logs in once) ------------------------------


async def _submit(hass: HomeAssistant) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    with patch(
        "custom_components.franklinwh.async_setup_entry", return_value=True
    ):
        return await hass.config_entries.flow.async_configure(
            result["flow_id"], USER_INPUT
        )


async def test_config_flow_rides_out_502s(
    hass: HomeAssistant, login_server, stats_after_login
) -> None:
    login_server.answer(bad_gateway(), bad_gateway(), login_ok())

    result = await _submit(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == USER_INPUT


async def test_config_flow_reports_outage_separately(
    hass: HomeAssistant, login_server, stats_after_login
) -> None:
    login_server.answer(bad_gateway())

    result = await _submit(hass)

    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "service_unavailable"}
    # The login retried; the flow didn't go round again on top of that.
    assert login_server.login_requests == 3


async def test_config_flow_bad_password(
    hass: HomeAssistant, login_server, stats_after_login
) -> None:
    login_server.answer(login_bad_password())

    result = await _submit(hass)

    assert result["errors"] == {"base": "invalid_auth"}
    assert login_server.login_requests == 1


async def test_config_flow_retries_data_call_outages(
    hass: HomeAssistant, login_server
) -> None:
    get_stats = AsyncMock(side_effect=[httpx.ReadTimeout("slow"), object()])
    with patch("franklinwh.Client.get_stats", get_stats):
        result = await _submit(hass)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert get_stats.await_count == 2


async def test_config_flow_gateway_errors_still_cannot_connect(
    hass: HomeAssistant, login_server
) -> None:
    get_stats = AsyncMock(side_effect=GatewayOfflineException())
    with patch("franklinwh.Client.get_stats", get_stats):
        result = await _submit(hass)

    assert result["errors"] == {"base": "cannot_connect"}
    assert get_stats.await_count == 1


# --- Setup and polling -----------------------------------------------------


@pytest.fixture
def quiet_coordinator():
    """Skip everything in the update cycle except get_stats, and the platforms."""
    with (
        patch.object(FranklinWHCoordinator, "_fetch_current_mode", AsyncMock()),
        patch.object(
            FranklinWHCoordinator, "_fetch_smart_circuits_installed", AsyncMock()
        ),
        patch.object(FranklinWHCoordinator, "_fetch_charging_limited", AsyncMock()),
        patch.object(FranklinWHCoordinator, "_fetch_status", AsyncMock()),
        patch.object(FranklinWHCoordinator, "_fetch_battery_capacity", AsyncMock()),
        patch.object(
            FranklinWHCoordinator, "_fetch_tou_schedule_if_needed", AsyncMock()
        ),
        patch(
            "homeassistant.config_entries.ConfigEntries.async_forward_entry_setups",
            AsyncMock(return_value=True),
        ),
    ):
        yield


def _entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN, data=USER_INPUT, unique_id=USER_INPUT[CONF_GATEWAY_ID]
    )
    entry.add_to_hass(hass)
    return entry


async def test_setup_rides_out_502s(
    hass: HomeAssistant, login_server, stats_after_login, quiet_coordinator
) -> None:
    login_server.answer(bad_gateway(), bad_gateway(), login_ok())
    entry = _entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED


async def test_setup_outage_lets_home_assistant_retry(
    hass: HomeAssistant, login_server, stats_after_login, quiet_coordinator
) -> None:
    login_server.answer(bad_gateway())
    entry = _entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # ConfigEntryNotReady: Home Assistant schedules another setup by itself.
    assert entry.state is ConfigEntryState.SETUP_RETRY
    # Each attempt of the update cycle got a login with its own retries.
    assert login_server.login_requests == 9


async def test_setup_bad_password_is_not_retried(
    hass: HomeAssistant, login_server, stats_after_login, quiet_coordinator
) -> None:
    login_server.answer(login_bad_password())
    entry = _entry(hass)

    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is not ConfigEntryState.LOADED
    assert login_server.login_requests == 1


async def test_token_refresh_outage_keeps_last_values(
    hass: HomeAssistant, login_server, stats_after_login, quiet_coordinator
) -> None:
    """A token refresh that hits an outage while polling keeps entities available."""
    entry = _entry(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    coordinator: FranklinWHCoordinator = hass.data[DOMAIN][entry.entry_id]
    assert coordinator.data is stats_after_login

    # The token expires and FranklinWH's login is down.
    coordinator._client.token = ""
    login_server.answer(bad_gateway())

    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator.data is stats_after_login

    # It comes back: the next poll logs in and carries on.
    login_server.answer(login_ok("new"))
    await coordinator.async_refresh()

    assert coordinator.last_update_success
    assert coordinator._client.token == "new"
