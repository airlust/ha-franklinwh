"""Config flow for FranklinWH Energy Storage integration."""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any

from franklinwh import Client
from franklinwh.client import InvalidCredentialsException, AccountLockedException
import voluptuous as vol

from homeassistant import config_entries
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.exceptions import HomeAssistantError

from .cloud import LoginUnavailable, RetryingTokenFetcher, is_cloud_outage
from .const import CONF_GATEWAY_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Required(CONF_GATEWAY_ID): str,
    }
)

# Seconds to wait before trying the whole check again when FranklinWH's servers
# fail on a call other than the login (which retries on its own; see cloud.py).
VALIDATE_RETRY_DELAYS: tuple[float, ...] = (2, 5)


async def _async_resolve(value: Any) -> Any:
    """Resolve nested awaitables returned by franklinwh client methods."""
    depth = 0
    while inspect.isawaitable(value) and depth < 5:
        value = await value
        depth += 1
    return value


async def validate_input(hass: HomeAssistant, data: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect.

    Data has the keys from STEP_USER_DATA_SCHEMA with values provided by the user.

    FranklinWH's servers sometimes fail some requests and not others for hours at
    a time. A server error, timeout or dropped connection is retried a few times
    before giving up with ServiceUnavailable, which the form reports separately
    from a connection problem or bad credentials. Bad credentials and a locked
    account are reported at once, never retried.
    """
    token_fetcher = RetryingTokenFetcher(data[CONF_EMAIL], data[CONF_PASSWORD])

    # Create client and test connection
    # Client expects TokenFetcher object, not token string
    client = Client(token_fetcher, data[CONF_GATEWAY_ID])

    delays = (*VALIDATE_RETRY_DELAYS, None)
    for attempt, delay in enumerate(delays, start=1):
        try:
            if asyncio.iscoroutinefunction(client.get_stats):
                stats = await client.get_stats()
            else:
                stats = await hass.async_add_executor_job(client.get_stats)

            # Some franklinwh versions may return nested awaitables; resolve them.
            stats = await _async_resolve(stats)
            break
        except InvalidCredentialsException as err:
            raise InvalidAuth from err
        except AccountLockedException as err:
            raise AccountLocked from err
        except LoginUnavailable as err:
            # The login already retried; going round again would only make the
            # form wait longer.
            raise ServiceUnavailable from err
        except Exception as err:
            if not is_cloud_outage(err):
                _LOGGER.exception("Failed to fetch stats from gateway")
                raise CannotConnect from err
            if delay is None:
                _LOGGER.warning(
                    "FranklinWH's servers failed %d times in a row (%s); "
                    "they may be down",
                    attempt,
                    type(err).__name__,
                )
                raise ServiceUnavailable from err
            _LOGGER.warning(
                "FranklinWH server error (%s), attempt %d/%d. Retrying in %ss",
                type(err).__name__,
                attempt,
                len(delays),
                delay,
            )
            await asyncio.sleep(delay)

    # Return info that you want to store in the config entry.
    return {
        "title": f"FranklinWH ({data[CONF_GATEWAY_ID]})",
        "gateway_id": data[CONF_GATEWAY_ID],
    }


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for FranklinWH Energy Storage."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            try:
                info = await validate_input(self.hass, user_input)
            except CannotConnect:
                errors["base"] = "cannot_connect"
            except ServiceUnavailable:
                errors["base"] = "service_unavailable"
            except InvalidAuth:
                errors["base"] = "invalid_auth"
            except AccountLocked:
                errors["base"] = "account_locked"
            except Exception:  # pylint: disable=broad-except
                _LOGGER.exception("Unexpected exception")
                errors["base"] = "unknown"
            else:
                # Set unique ID to prevent duplicate entries
                await self.async_set_unique_id(user_input[CONF_GATEWAY_ID])
                self._abort_if_unique_id_configured()

                return self.async_create_entry(title=info["title"], data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )


class CannotConnect(HomeAssistantError):
    """Error to indicate we cannot connect."""


class ServiceUnavailable(HomeAssistantError):
    """Error to indicate FranklinWH's servers are failing, not the request."""


class InvalidAuth(HomeAssistantError):
    """Error to indicate there is invalid auth."""


class AccountLocked(HomeAssistantError):
    """Error to indicate the account is locked."""
