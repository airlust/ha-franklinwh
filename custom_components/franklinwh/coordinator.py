"""DataUpdateCoordinator for FranklinWH Energy Storage."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
import inspect
import random
import time
from typing import Any

import httpx
from franklinwh import Client, Mode, Stats, SwitchState
from franklinwh import client as franklinwh_client
from franklinwh.client import DeviceTimeoutException, GatewayOfflineException, InvalidDataException

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD

from .cloud import LoginUnavailable, RetryingTokenFetcher
from .const import CONF_GATEWAY_ID, DOMAIN, UPDATE_INTERVAL, WORK_MODE_TO_KEY

_LOGGER = logging.getLogger(__name__)

# cmd 201 (entrance info, for chargingPowerLimited) is never answered by some gateways, so
# every poll waited the full HTTP timeout for it. After this many failures in a row, skip it
# and try again once per CHARGING_LIMITED_RETRY_SECONDS.
CHARGING_LIMITED_MAX_FAILURES = 3
CHARGING_LIMITED_RETRY_SECONDS = 3600

# franklinwh builds its httpx clients with no timeout argument, so they get httpx's
# 5 second default. sendMqtt (used by _switch_status for the operating mode, and for
# the charging-limited status) relays the command to the gateway and waits for its
# reply, which often takes longer than 5 seconds. Those fetches then raised
# httpx.ReadTimeout and logged an error with a traceback. Give the clients more time.
REQUEST_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

# verify= passes one SSL context, built here at import time (Home Assistant
# imports integrations in an executor). Without it, every new AsyncClient loads
# certifi's CA bundle, which Home Assistant reports as a blocking call inside the
# event loop. It has to be a private context: httpcore sets ALPN (h2) on the
# context it is given, and on HA's shared get_default_context() that made other
# integrations' aiohttp requests receive HTTP/2 frames ("Bad status line").
try:
    import ssl

    import certifi
    from franklinwh.client import HttpClientFactory

    _SSL_CONTEXT = ssl.create_default_context(cafile=certifi.where())
    HttpClientFactory.set_client_factory(
        lambda: httpx.AsyncClient(
            http2=True, verify=_SSL_CONTEXT, timeout=REQUEST_TIMEOUT
        )
    )
except ImportError:  # franklinwh without the factory keeps its own defaults
    _LOGGER.debug("franklinwh has no HttpClientFactory; using its default timeout")

# Retry configuration for transient errors
MAX_RETRIES = 2
RETRY_DELAY = 3  # seconds

# Backend conditions that are worth retrying rather than failing on. Defined once
# so every fetch that shares the update cycle treats them identically — a fetch
# with its own narrower tuple silently loses the retry/backoff/stale-data
# handling the rest of the cycle gets.
TRANSIENT_ERRORS = (
    DeviceTimeoutException,
    GatewayOfflineException,
    # get_stats() raises this when the backend returns HTTP 200 with
    # runtimeData: null — a transient backend condition, not a real failure.
    InvalidDataException,
    httpx.ReadTimeout,
    httpx.ConnectTimeout,
    # The connection was refused or dropped before an answer came back.
    httpx.ConnectError,
    httpx.RemoteProtocolError,
    # The login (token refresh) failed on every attempt with a server error or
    # timeout; see cloud.py. Bad credentials are a different exception and are
    # not retried.
    LoginUnavailable,
)

# --- Smart Circuits -----------------------------------------------------------
#
# get_stats() always fetches cmdType 353 (smart-circuit usage) alongside the main
# runtime data, so the per-circuit readings arrive with every update at no extra
# cost. The reply has SW1* and SW2* fields plus CarSW*, and nothing named SW3: the
# gateway reports circuit 3 as the car/V2L switch.
#
# Unlike the runtime data (kW / kWh), these values are watts and watt-hours, and
# the energy figures are lifetime counters rather than daily totals.

# Fields get_stats() reads from the 353 reply.
SWITCH_USAGE_FIELDS = (
    "SW1ExpPower",
    "SW2ExpPower",
    "CarSWPower",
    "SW1ExpEnergy",
    "SW2ExpEnergy",
    "CarSWExpEnergy",
    "CarSWImpEnergy",
)

# Placeholder values the gateway reports for unused circuits (e.g. an idle V2L
# port sits at 65534 permanently). Passing them through would put a 65 kWh spike
# into every total_increasing energy sensor.
SWITCH_USAGE_SENTINELS = frozenset({65534, 65535})

# getAccessoryList accessoryType values that denote a Smart Circuits module. The
# library's AccessoryType enum says 4; other installations have been seen to
# report 202/204 (US) and 302 (AU).
SMART_CIRCUIT_ACCESSORY_TYPES = frozenset({4, 202, 204, 302})

# Code 181 ("Operation without permission") comes back from the 353 query when
# the account has no Smart Circuits module, and occasionally even when it does.
# Newer franklinwh releases raise PermissionDeniedException for it; 2026.3.0 and
# earlier fail the assert in _mqtt_send with an AssertionError instead.
PermissionDeniedException = getattr(
    franklinwh_client, "PermissionDeniedException", None
)


def _is_permission_denied(err: BaseException) -> bool:
    """Return True for the gateway's code 181 response, however it was raised."""
    if PermissionDeniedException is not None and isinstance(err, PermissionDeniedException):
        return True
    return isinstance(err, AssertionError) and str(err).startswith("181:")


class FranklinWHClient(Client):
    """franklinwh Client whose smart-circuit query can't fail the whole update.

    get_stats() gathers the runtime data and the 353 smart-circuit usage query
    together, so an error from the latter would otherwise take every sensor
    unavailable, including on gateways that have no Smart Circuits at all.
    Overriding _switch_usage() keeps the library's own Stats parsing while:

    - skipping the 353 query entirely once we know there is no module installed
    - turning a code 181 response into "no reading" for this cycle
    - replacing placeholder values with None

    Transient errors (timeouts, gateway offline) still propagate, so they get
    the update cycle's normal retry and stale-data handling.

    It also keeps the runtime data get_stats() fetched, which Stats doesn't
    expose but which carries the live smart-circuit relay state (pro_load).
    """

    # Set by the coordinator once accessory detection says there is no module.
    skip_switch_usage: bool = False
    # runtimeData from the most recent getDeviceCompositeInfo reply.
    last_runtime_data: dict | None = None

    async def get_composite_info(self):
        info = await _async_resolve(super().get_composite_info())
        runtime = info.get("runtimeData") if isinstance(info, dict) else None
        if isinstance(runtime, dict):
            self.last_runtime_data = runtime
        return info

    async def _switch_usage(self) -> dict:
        if self.skip_switch_usage:
            return dict.fromkeys(SWITCH_USAGE_FIELDS)

        try:
            data = await _async_resolve(super()._switch_usage())
        except Exception as err:
            if not _is_permission_denied(err):
                raise
            _LOGGER.debug("Smart circuit usage query refused (code 181); no readings this cycle")
            return dict.fromkeys(SWITCH_USAGE_FIELDS)

        if not isinstance(data, dict):
            return dict.fromkeys(SWITCH_USAGE_FIELDS)

        cleaned = dict(data)
        for field in SWITCH_USAGE_FIELDS:
            if cleaned.get(field) in SWITCH_USAGE_SENTINELS:
                cleaned[field] = None
            else:
                cleaned.setdefault(field, None)
        return cleaned


# Per-attempt retry delays for the main stats refresh
UPDATE_RETRY_DELAYS = [5, 15]  # seconds between update retries

# Optional safety knob: number of consecutive failed update cycles to tolerate
# while returning cached data (prevents entities flipping to "unavailable").
MAX_STALE_CYCLES = 10

# Adaptive polling/backoff (applies after an update fully fails, i.e. after retries)
MAX_BACKOFF_INTERVAL = timedelta(minutes=5)
BACKOFF_FACTOR = 2.0
BACKOFF_JITTER_PCT = 0.10  # +/- 10%

# Fallback usable capacity, in kWh, for one aPower. Only used until the gateway
# reports the real total, which it does per installed unit.
DEFAULT_BATTERY_CAPACITY = 15.0

# SOC at or above which the battery counts as full for time-to-full purposes.
# Gateways do not necessarily ever report exactly 100: BMS cell balancing holds
# the reported figure just under, so an aHub sitting full reports 99.7 and the
# app shows 100. Without this, time_to_full_charge divides a tiny remainder by a
# tiny trickle rate and produces a large, meaningless number.
BATTERY_FULL_SOC = 99.0

# Charge rates below this (kW) are treated as not charging. A trickle this small
# is cell balancing or standby draw, not a charge worth estimating from: at 0.05 kW
# any remaining capacity divides out to hours that bear no relation to reality.
MIN_MEANINGFUL_CHARGE_RATE = 0.1

# NOTE: there is deliberately no table of runingMode values here.
#
# Earlier versions carried one, growing an entry per bug report (9322/9323/9324
# plus 113349, 117082, 46540, 161804, 130849, 111374, 21312, ...). Those numbers
# are per-account database ids for TOU profile rows, not protocol constants: the
# same account reports different ids for the same mode on two different gateways,
# and ids from separate accounts interleave numerically. A table of them can only
# ever help the handful of users who reported theirs.
#
# It was also actively harmful. Because an unrecognized workMode and a failed
# request both mean "could not resolve", a table consulted on failure will answer
# a *new* mode with whatever that id previously meant — the silent mis-mapping
# issue #6 was filed about. And it only applied during an outage, when every
# other entity is showing cached-or-unavailable anyway.
#
# The mode is resolved from the gateway's own TOU profile list; if that can't be
# reached, the mode goes unavailable along with everything else.


def _describe(err: BaseException) -> str:
    """Render an exception for logging, including ones raised without a message.

    The franklinwh library raises some exceptions bare (`raise InvalidDataException`),
    so str() is empty and a "%s" log line reads as a blank. Always include the type.
    """
    text = str(err)
    return f"{type(err).__name__}: {text}" if text else type(err).__name__


async def _async_resolve(value: Any) -> Any:
    """Resolve nested awaitables returned by franklinwh client methods.

    Some franklinwh versions return coroutine objects even after awaiting client calls.
    This helper awaits repeatedly until a concrete value is returned (or depth limit reached).
    """
    depth = 0
    while inspect.isawaitable(value) and depth < 5:
        value = await value
        depth += 1
    return value


@dataclass(frozen=True)
class SolarPort:
    """One aHub solar input. Units as reported: kW and kWh."""

    power: float | None
    energy_today: float | None
    # apbox20PvStat. Meaning not documented; 1 on both ports of a working system.
    status: int | None


def _number(values: Any, i: int) -> float | None:
    if isinstance(values, list) and i < len(values):
        value = values[i]
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
    return None


def parse_apbox_pv(raw: Any) -> dict[int, SolarPort]:
    """Return per-port solar readings from an apbox20Pv value, keyed by port index.

    An aHub reports one object of parallel lists, one entry per solar input:
    {"apbox20PvIndex": [102, 103], "apbox20PvPower": [kW, ...],
     "apbox20PvWh": [kWh today, ...], "apbox20PvStat": [1, ...]}
    getDeviceCompositeInfo wraps that object in a one-element list. An aGate
    reports a plain number instead, which carries no per-port data, so it and
    anything else unrecognized yields no ports. Despite its name, apbox20PvWh is
    in kWh: it matches the inverters' own daily totals to within 1%.
    """
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if not isinstance(raw, dict):
        return {}
    indexes = raw.get("apbox20PvIndex")
    if not isinstance(indexes, list):
        return {}
    ports: dict[int, SolarPort] = {}
    for i, index in enumerate(indexes):
        if not isinstance(index, int) or isinstance(index, bool) or index in ports:
            continue
        status = _number(raw.get("apbox20PvStat"), i)
        ports[index] = SolarPort(
            power=_number(raw.get("apbox20PvPower"), i),
            energy_today=_number(raw.get("apbox20PvWh"), i),
            status=int(status) if status is not None else None,
        )
    return ports


class FranklinWHCoordinator(DataUpdateCoordinator[Stats]):
    """Class to manage fetching FranklinWH data."""

    def __init__(
        self,
        hass: HomeAssistant,
        email: str,
        password: str,
        gateway_id: str,
    ) -> None:
        """Initialize the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.email = email
        self.password = password
        self.gateway_id = gateway_id
        # Retries the login through brief FranklinWH server errors (cloud.py).
        self._token_fetcher = RetryingTokenFetcher(email, password)
        # Client will be created in first update to avoid blocking I/O in __init__
        self._client: FranklinWHClient | None = None
        # Serialize all franklinwh client network calls to avoid overlapping
        # requests (which can trigger token/auth edge cases).
        self._client_lock = asyncio.Lock()
        self.current_mode: str | None = None
        # Name the gateway gives the active profile, e.g. "EV2A" or "Self-Consumption".
        self.current_mode_name: str | None = None
        self.ambient_temp: float | None = None
        # Per-port solar readings from an aHub, keyed by the gateway's port index.
        # Empty on gateways that don't report them; see parse_apbox_pv().
        self.solar_ports: dict[int, SolarPort] = {}
        self.charging_power_limited: bool | None = None
        self._charging_limited_failures: int = 0
        self._charging_limited_skip_until: float = 0.0
        # kWh. Replaced with the gateway's reported total on the first update; see
        # _fetch_battery_capacity(). The default covers a single aPower so that
        # time_to_full_charge is usable before that first fetch lands.
        self.battery_capacity: float = DEFAULT_BATTERY_CAPACITY
        self._battery_capacity_fetched: bool = False
        self.tou_schedule: dict | None = None  # TOU rate schedule data
        # Smart Circuits. None until accessory detection succeeds; see
        # _fetch_smart_circuits_installed().
        self.smart_circuits_installed: bool | None = None
        # Latest cmdType 311 reply: circuit names (SwNName) and whether circuits
        # 1 and 2 are merged (SwMerge). Fetched every cycle anyway for the
        # operating mode. Its SwNMode fields are NOT the live state: a gateway
        # with every circuit on has been seen reporting Sw1Mode 0, Sw2Mode 1.
        self.smart_circuit_config: dict | None = None
        # Live relay state per circuit, from runtimeData.pro_load (1 = on).
        self.smart_circuit_relays: list | None = None
        self._last_tou_fetch: float = 0  # Timestamp of last TOU fetch

        # Adaptive polling/backoff state
        self._consecutive_update_failures: int = 0
        self._base_update_interval: timedelta = UPDATE_INTERVAL
        self._max_backoff_interval: timedelta = MAX_BACKOFF_INTERVAL

    async def _ensure_client(self) -> None:
        """Ensure client is initialized."""
        if self._client is None:
            # Create client directly - do NOT use executor as Client creates
            # an httpx.AsyncClient that must be bound to the main event loop
            self._client = FranklinWHClient(self._token_fetcher, self.gateway_id)

    def _set_update_interval(self, new_interval: timedelta, reason: str) -> None:
        """Update coordinator polling interval (adaptive backoff)."""
        # Prefer DataUpdateCoordinator's rescheduler if available so the new
        # interval takes effect immediately (not just after a restart).
        if self.update_interval != new_interval:
            if hasattr(self, "async_set_update_interval"):
                try:
                    self.async_set_update_interval(new_interval)
                except Exception:
                    # Fall back to simple assignment if HA's API differs.
                    self.update_interval = new_interval
            else:
                self.update_interval = new_interval

            _LOGGER.info("Polling interval set to %s (%s)", new_interval, reason)

    def _compute_backoff_interval(self) -> timedelta:
        """Compute next polling interval using exponential backoff + jitter."""
        base_seconds = self._base_update_interval.total_seconds()
        max_seconds = self._max_backoff_interval.total_seconds()

        # First failed update => base * 1, second => base * 2, third => base * 4, ...
        exp_seconds = base_seconds * (BACKOFF_FACTOR ** max(0, self._consecutive_update_failures - 1))
        exp_seconds = min(exp_seconds, max_seconds)

        jitter = exp_seconds * BACKOFF_JITTER_PCT
        exp_seconds = exp_seconds + random.uniform(-jitter, jitter)

        # Clamp and ensure we never go below base
        exp_seconds = max(base_seconds, min(exp_seconds, max_seconds))
        return timedelta(seconds=exp_seconds)

    async def _async_update_data(self) -> Stats:
        """Fetch data from FranklinWH with retry logic."""
        # Ensure client is initialized (first time only)
        if self._client is None:
            await self._ensure_client()

        last_error = None

        # Retry logic for transient errors
        for attempt in range(MAX_RETRIES + 1):
            try:
                # Fetch stats - library method is async, await it directly
                async with self._client_lock:
                    stats = await _async_resolve(self._client.get_stats())

                # Smart circuit relay state rides along in the same runtime data.
                relays = (self._client.last_runtime_data or {}).get("pro_load")
                if isinstance(relays, list):
                    self.smart_circuit_relays = list(relays)

                # Fetch current mode. Shares this loop's retry/backoff/stale-data
                # handling rather than having its own.
                await self._fetch_current_mode()

                # Detect a Smart Circuits module (no-op after the first success).
                # After the mode fetch, whose 311 reply is the fallback signal.
                # Once known absent, later cycles skip the 353 query.
                await self._fetch_smart_circuits_installed()

                # Fetch charging power limited status
                await self._fetch_charging_limited()

                # Fetch ambient temperature and per-port solar from _status
                await self._fetch_status()

                # Fetch battery capacity (no-op after the first success)
                await self._fetch_battery_capacity()

                # Fetch TOU schedule once per hour (don't fail if it errors)
                await self._fetch_tou_schedule_if_needed()

                # Success! If we retried, log success
                if attempt > 0:
                    _LOGGER.info("Successfully fetched data after %d retry(ies)", attempt)

                # Reset adaptive backoff on success
                if self._consecutive_update_failures > 0:
                    self._consecutive_update_failures = 0
                    self._set_update_interval(self._base_update_interval, "recovered")

                return stats

            except TRANSIENT_ERRORS as err:
                last_error = err

                # If we have retries left, wait and try again
                if attempt < MAX_RETRIES:
                    idx = min(attempt, len(UPDATE_RETRY_DELAYS) - 1)
                    delay = UPDATE_RETRY_DELAYS[idx]
                    _LOGGER.warning(
                        "Transient error fetching data (attempt %d/%d): %s. Retrying in %d seconds...",
                        attempt + 1,
                        MAX_RETRIES + 1,
                        _describe(err),
                        delay,
                    )
                    await asyncio.sleep(delay)
                    continue

                # Out of retries, apply adaptive backoff and either return cached data or fail the update
                self._consecutive_update_failures += 1
                backoff_interval = self._compute_backoff_interval()
                self._set_update_interval(
                    backoff_interval,
                    f"backoff after {self._consecutive_update_failures} failed update(s)",
                )

                # If we have cached data, keep entities available by returning stale values.
                # After MAX_STALE_CYCLES consecutive failed update cycles, mark unavailable.
                if self.data is not None:
                    if self._consecutive_update_failures <= MAX_STALE_CYCLES:
                        _LOGGER.warning(
                            "Gateway refresh timed out after %d attempts; keeping last known values (failure count=%d)",
                            MAX_RETRIES + 1,
                            self._consecutive_update_failures,
                        )
                        return self.data

                    _LOGGER.error(
                        "Exceeded max stale cycles (%d); marking unavailable",
                        MAX_STALE_CYCLES,
                    )

                _LOGGER.error("Failed to fetch data after %d attempts: %s", MAX_RETRIES + 1, _describe(err))
                raise UpdateFailed(f"Failed after {MAX_RETRIES + 1} attempts: {_describe(err)}") from err

            except Exception as err:
                # Non-retryable error (auth, etc.)
                _LOGGER.exception("Failed to fetch stats from gateway")
                raise UpdateFailed(f"Failed to update data: {err}") from err

        # Should never reach here, but just in case
        raise UpdateFailed(f"Failed to update data: {_describe(last_error)}") from last_error

    async def _fetch_tou_list(self) -> dict[str, Any]:
        """Fetch the gateway's TOU profile list (getGatewayTouListV2).

        Returns the response's "result" object: every profile on the account, each
        with its workMode, id and reserve ("soc"), plus currendId naming the active
        one. Errors propagate; callers decide what a failure means for them.
        """
        url = self._client.url_base + "hes-gateway/terminal/tou/getGatewayTouListV2"
        async with self._client_lock:
            response = await _async_resolve(
                self._client._post(url, None, {"showType": 1})
            )
        return (response or {}).get("result") or {}

    async def async_get_mode_reserve(self, mode_key: str) -> int | None:
        """Return the reserve (backup SOC %) the gateway holds for a mode.

        Each mode keeps its own reserve on the gateway, set in the FranklinWH app.
        updateTouMode always sends a soc, so switching modes must send that mode's
        existing reserve or the switch overwrites it — the library's Mode
        constructors default to 20% (100% for backup), which is issue #18.

        Returns None when the gateway has no profile (or no reserve) for the mode,
        meaning there is nothing to preserve. Raises when the profile list can't be
        read, so the caller can refuse to switch rather than overwrite the reserve
        with a guess.
        """
        work_mode = next(
            (wm for wm, key in WORK_MODE_TO_KEY.items() if key == mode_key), None
        )
        if work_mode is None:
            return None

        last_error: BaseException | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                result = await self._fetch_tou_list()
                break
            except TRANSIENT_ERRORS as err:
                last_error = err
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_DELAY)
        else:
            raise UpdateFailed(
                f"Could not read the TOU profile list: {_describe(last_error)}"
            ) from last_error

        for profile in result.get("list") or []:
            if profile.get("workMode") != work_mode:
                continue
            soc = profile.get("soc")
            if soc is None:
                return None
            # The list reports e.g. 40.0; the app and updateTouMode use whole percents.
            return int(round(float(soc)))
        return None

    async def _resolve_mode_from_tou_list(self, raw_mode: int) -> str | None:
        """Resolve a runingMode value via the gateway's own TOU profile list.

        getGatewayTouListV2 returns every profile on the account with the stable
        workMode enum attached, plus currendId naming the active one. The profile
        ids themselves are per-account database keys and differ even between two
        gateways on the same account, but workMode does not — which is what makes
        this work on any account without per-user constants.

        Fetched fresh on each update cycle, like every other value the cycle
        retrieves.

        Transient errors propagate, so the caller's retry and stale-data handling
        applies to the mode exactly as it does to stats: a blip keeps the last known
        mode, and a sustained outage takes the mode unavailable along with
        everything else. Returns None only when the gateway answered but the
        response could not be resolved to a known mode.
        """
        if self._client is None:
            return None

        try:
            result = await self._fetch_tou_list()
        except TRANSIENT_ERRORS:
            raise
        except Exception as err:
            _LOGGER.debug("Could not fetch TOU profile list: %s", err)
            return None

        profiles = {
            profile["id"]: profile
            for profile in result.get("list") or []
            if profile.get("id") is not None
        }
        if not profiles:
            _LOGGER.debug("TOU profile list contained no usable profiles")
            return None

        # runingMode is the active profile's id on most gateways, but not all: an
        # aHub running Energy Optimizer reports a runingMode that matches none
        # of its profile ids. currendId is the gateway's own statement of what's
        # active, so it settles the cases where runingMode doesn't match.
        active_id = raw_mode if raw_mode in profiles else result.get("currendId")
        profile = profiles.get(active_id)
        if profile is None:
            _LOGGER.debug(
                "Neither runingMode %s nor currendId %s matched a profile in %s",
                raw_mode,
                result.get("currendId"),
                sorted(profiles),
            )
            return None

        work_mode = profile.get("workMode")
        mode_key = WORK_MODE_TO_KEY.get(work_mode)
        if mode_key is None:
            _LOGGER.warning(
                "Gateway profile %r (id %s) has unrecognized workMode %s. "
                "Setting state to unknown. Please report this to "
                "https://github.com/airlust/ha-franklinwh/issues",
                profile.get("name"),
                profile.get("id"),
                work_mode,
            )
            return None

        self.current_mode_name = profile.get("name")
        _LOGGER.debug(
            "Resolved runingMode %s via TOU list: id=%s name=%r workMode=%s -> %s",
            raw_mode,
            profile.get("id"),
            self.current_mode_name,
            work_mode,
            mode_key,
        )
        return mode_key

    async def _fetch_current_mode(self) -> None:
        """Fetch the current operating mode.

        Uses _switch_status() directly instead of get_mode() to avoid KeyError when
        the gateway returns unsupported mode values, then resolves the raw value
        against the gateway's TOU profile list.

        Deliberately has no retry loop of its own. It runs inside
        _async_update_data()'s loop, so transient errors are re-raised for that
        loop to retry, back off, and — if the backend stays down — serve cached
        values for. Retrying here as well would compound the two loops' attempts,
        and clearing current_mode on failure would make the mode go unavailable
        during blips that the sensors ride out.
        """
        try:
            # Call _switch_status() directly to get raw mode value
            # This avoids the KeyError that get_mode() raises for unknown modes
            # Note: _switch_status might be async, await it directly
            async with self._client_lock:
                status = await _async_resolve(self._client._switch_status())

            # The same 311 reply carries the smart circuits' names, state and
            # merge flag; keep it rather than asking the gateway twice.
            if isinstance(status, dict):
                self.smart_circuit_config = status

            if not status or "runingMode" not in status:
                _LOGGER.warning("_switch_status() returned None or missing runingMode")
                self.current_mode = None
                self.current_mode_name = None
                return

            raw_mode = status["runingMode"]
            _LOGGER.debug("Fetched raw mode value: %s", raw_mode)

            # Ask the gateway what this mode is, rather than consulting a table of
            # per-account ids that can never be complete.
            resolved = await self._resolve_mode_from_tou_list(raw_mode)

            if resolved is not None:
                self.current_mode = resolved
            else:
                # Surface as "unknown" rather than guessing. A plausible-but-wrong
                # mode (Time-of-Use is a real operational mode) hides the problem
                # for weeks; see issue #6. Leaving current_mode=None makes an
                # unrecognized mode immediately visible instead.
                _LOGGER.warning(
                    "Could not determine mode for runingMode %s from the "
                    "gateway's TOU profile list. Setting state to unknown. "
                    "Please report this to "
                    "https://github.com/airlust/ha-franklinwh/issues",
                    raw_mode
                )
                self.current_mode = None
                self.current_mode_name = None

        except TRANSIENT_ERRORS:
            # Let the update cycle handle these: it retries, backs off, and serves
            # the previous values while the backend recovers. Swallowing them here
            # would drop the mode to "unknown" on a blip the sensors ride out —
            # keep the last known mode instead of clearing it.
            _LOGGER.debug("Transient error fetching mode; keeping last known value")
            raise

        except Exception as mode_err:
            # Non-retryable error - log but don't fail the entire update
            _LOGGER.error("Failed to fetch current mode: %s. Mode will be unavailable.", mode_err, exc_info=True)
            self.current_mode = None
            self.current_mode_name = None

    async def _fetch_smart_circuits_installed(self) -> None:
        """Detect whether a Smart Circuits module is installed, once.

        Primary source is getAccessoryList. Some accounts (notably AU) don't list
        the module there, so if it isn't found, the last 311 reply is checked for
        a named circuit, which only a configured module has.

        Like battery capacity, this is retried each cycle until it succeeds and
        never fails the update: until it is known, the 353 query still runs and
        its failures are soft (see FranklinWHClient).
        """
        if self.smart_circuits_installed is not None or self._client is None:
            return

        try:
            async with self._client_lock:
                accessories = await _async_resolve(self._client.get_accessories())
        except Exception as err:
            _LOGGER.debug("Could not fetch accessory list: %s", _describe(err))
            return

        installed = any(
            isinstance(item, dict)
            and item.get("accessoryType") in SMART_CIRCUIT_ACCESSORY_TYPES
            for item in accessories or []
        )

        if not installed:
            if self.smart_circuit_config is None:
                # No 311 reply to check yet; decide next cycle.
                return
            installed = self.smart_circuit_name(1) is not None

        self.smart_circuits_installed = installed
        self._client.skip_switch_usage = not installed
        _LOGGER.info(
            "Smart Circuits module %s", "detected" if installed else "not installed"
        )

    @property
    def smart_circuits_merged(self) -> bool:
        """Whether circuits 1 and 2 are merged into a single 240 V circuit."""
        return bool(self.smart_circuit_config and self.smart_circuit_config.get("SwMerge") == 1)

    def smart_circuit_name(self, circuit: int) -> str | None:
        """Name the FranklinWH app gives a circuit (1-3), or None if unnamed."""
        if not self.smart_circuit_config:
            return None
        name = self.smart_circuit_config.get(f"Sw{circuit}Name")
        if not isinstance(name, str):
            return None
        return name.strip() or None

    @property
    def smart_circuit_3_present(self) -> bool:
        """Whether circuit 3 (the car/V2L switch) appears to be in use.

        Two-circuit modules still report a circuit 3 slot, so it only counts when
        the app has named it or the 353 reply carries a real V2L reading (unused
        slots report placeholders, which FranklinWHClient turns into None).
        """
        if self.smart_circuit_name(3) is not None:
            return True
        stats = self.data
        if stats is None:
            return False
        current, totals = stats.current, stats.totals
        readings = (
            getattr(current, "v2l_use", None),
            getattr(totals, "v2l_export", None),
            getattr(totals, "v2l_import", None),
        )
        return any(value is not None for value in readings)

    def smart_circuit_is_on(self, circuit: int) -> bool | None:
        """Live on/off state of a circuit (1-3) from pro_load, or None if unknown."""
        relays = self.smart_circuit_relays
        if not relays or len(relays) < circuit:
            return None
        relay = relays[circuit - 1]
        if relay == 1:
            return True
        if relay == 0:
            return False
        return None

    async def _fetch_battery_capacity(self) -> None:
        """Fetch total usable battery capacity from the gateway, once.

        obtainApowersInfo returns one entry per installed aPower, each with its own
        ratedCapacity, so the total is their sum. Summing rather than multiplying a
        unit count by a constant means a mixed installation still adds up correctly.

        Only attempted until it succeeds: capacity changes when hardware is added,
        not while Home Assistant is running. Failure leaves the previous value in
        place and is retried on the next update, so a backend blip during startup
        doesn't leave the wrong number in place permanently.
        """
        if self._battery_capacity_fetched or self._client is None:
            return

        try:
            url = self._client.url_base + "hes-gateway/terminal/obtainApowersInfo"
            async with self._client_lock:
                response = await _async_resolve(self._client._get(url, {}))

            units = (response or {}).get("result") or []
            capacities = [
                unit.get("ratedCapacity")
                for unit in units
                if isinstance(unit, dict) and unit.get("ratedCapacity")
            ]
            if not capacities:
                _LOGGER.debug(
                    "No ratedCapacity in obtainApowersInfo; keeping %s kWh",
                    self.battery_capacity,
                )
                return

            total = float(sum(capacities))
            self._battery_capacity_fetched = True
            if total != self.battery_capacity:
                _LOGGER.info(
                    "Battery capacity: %s kWh across %d aPower unit(s)",
                    total,
                    len(capacities),
                )
            self.battery_capacity = total

        except Exception as err:
            # Not fatal: time_to_full_charge stays on the previous value and this
            # is retried next cycle.
            _LOGGER.debug("Could not fetch battery capacity: %s", err)

    async def _fetch_status(self) -> None:
        """Fetch ambient temperature and per-port solar from the _status endpoint."""
        try:
            if self._client is None:
                self.ambient_temp = None
                self.solar_ports = {}
                return

            async with self._client_lock:
                status = await _async_resolve(self._client._status())

            if status and "t_amb" in status:
                self.ambient_temp = status["t_amb"]
                _LOGGER.debug("Fetched ambient temperature: %s°C", self.ambient_temp)
            else:
                self.ambient_temp = None
                _LOGGER.debug("No ambient temperature in _status response")

            self.solar_ports = parse_apbox_pv(status.get("apbox20Pv") if status else None)

        except Exception as err:
            _LOGGER.debug("Failed to fetch _status: %s", _describe(err))
            self.ambient_temp = None
            self.solar_ports = {}

    async def _fetch_charging_limited(self) -> None:
        """Fetch charging power limited status from entrance info."""
        now = time.monotonic()
        if now < self._charging_limited_skip_until:
            return
        try:
            if self._client is None:
                self.charging_power_limited = None
                return
            # Build the payload to fetch entrance info
            # This contains the chargingPowerLimited flag
            payload = self._client._build_payload(
                201,
                {"gatewayId": self.gateway_id}
            )
            async with self._client_lock:
                response = await _async_resolve(self._client._mqtt_send(payload))

            if response and "result" in response:
                result = response["result"]
                if "chargingPowerLimited" in result:
                    self.charging_power_limited = result["chargingPowerLimited"]
                else:
                    self.charging_power_limited = None
            else:
                self.charging_power_limited = None
            self._charging_limited_failures = 0

        except Exception as err:
            _LOGGER.debug("Failed to fetch charging limited status: %s", err)
            self.charging_power_limited = None
            self._charging_limited_failures += 1
            if self._charging_limited_failures >= CHARGING_LIMITED_MAX_FAILURES:
                self._charging_limited_skip_until = now + CHARGING_LIMITED_RETRY_SECONDS
                _LOGGER.debug(
                    "Charging limited status failed %d times in a row; next try in %d s",
                    self._charging_limited_failures, CHARGING_LIMITED_RETRY_SECONDS,
                )

    async def _fetch_tou_schedule_if_needed(self) -> None:
        """Fetch TOU schedule only if it's been more than an hour since last fetch."""
        import time
        current_time = time.time()
        time_since_last_fetch = current_time - self._last_tou_fetch

        # Fetch if never fetched (0) or if more than 1 hour has passed
        if self._last_tou_fetch == 0 or time_since_last_fetch >= 3600:
            await self._fetch_tou_schedule()
            self._last_tou_fetch = current_time

    async def _fetch_tou_schedule(self) -> None:
        """Fetch TOU rate schedule from gateway."""
        try:
            if self._client is None:
                self.tou_schedule = None
                return

            # Use _get() method for hes-gateway endpoints (not _mqtt_send)
            # This endpoint doesn't require gatewayId in the payload
            url = self._client.url_base + "hes-gateway/terminal/tou/getTouDispatchDetail"
            _LOGGER.info("Fetching TOU schedule from API...")
            async with self._client_lock:
                response = await _async_resolve(self._client._get(url, None))

            if response and "result" in response:
                self.tou_schedule = response["result"]
                _LOGGER.info("Fetched TOU schedule successfully")

                # Log schedule structure for debugging
                if "strategyList" in self.tou_schedule:
                    _LOGGER.info("TOU schedule has %d season(s)", len(self.tou_schedule["strategyList"]))
                    for season in self.tou_schedule["strategyList"]:
                        _LOGGER.info("  Season months: %s", season.get("month"))
                        if "dayTypeVoList" in season and season["dayTypeVoList"]:
                            day_type = season["dayTypeVoList"][0]
                            if "detailVoList" in day_type:
                                _LOGGER.info("  Periods in this season:")
                                for period in day_type["detailVoList"]:
                                    _LOGGER.info("    %s: %s-%s (waveType=%s, rate_peak=%s, rate_valley=%s)",
                                                 period.get("name"),
                                                 period.get("startHourTime"),
                                                 period.get("endHourTime"),
                                                 period.get("waveType"),
                                                 period.get("eleticRatePeak"),
                                                 period.get("eleticRateValley"))
            else:
                self.tou_schedule = None
                _LOGGER.warning("No TOU schedule data in response")

        except Exception as err:
            _LOGGER.error("Failed to fetch TOU schedule: %s", err)
            self.tou_schedule = None

    async def async_refresh_tou_schedule(self) -> None:
        """Manually refresh TOU schedule (called by button entity)."""
        _LOGGER.info("Manual TOU schedule refresh requested")
        await self._fetch_tou_schedule()
        import time
        self._last_tou_fetch = time.time()
        # Request coordinator refresh to update all entities
        await self.async_request_refresh()

    @property
    def current_charge_rate(self) -> float | None:
        """Calculate current charge rate in kW (positive value when charging)."""
        if not self.data or not self.data.current:
            return None

        battery_power = self.data.current.battery_use
        # Negative battery_use means charging, return as positive charge rate
        if battery_power is not None and battery_power < 0:
            return abs(battery_power)
        return 0.0

    @property
    def time_to_full_charge(self) -> float | None:
        """Calculate time to full charge in hours.

        Returns 0.0 when the battery is full, None when it isn't meaningfully
        charging, and otherwise the estimate. See BATTERY_FULL_SOC and
        MIN_MEANINGFUL_CHARGE_RATE for why both thresholds exist rather than
        comparing against exactly 100 and exactly 0.
        """
        if not self.data or not self.data.current:
            return None

        current_soc = self.data.current.battery_soc
        charge_rate = self.current_charge_rate

        if current_soc is None or charge_rate is None:
            return None

        # Full, or as full as this gateway will admit to being.
        if current_soc >= BATTERY_FULL_SOC:
            return 0.0

        # Not charging, or trickling so slowly that an estimate would mislead.
        if charge_rate < MIN_MEANINGFUL_CHARGE_RATE:
            return None

        # Calculate remaining capacity and time
        remaining_capacity = (100 - current_soc) / 100 * self.battery_capacity
        time_hours = remaining_capacity / charge_rate

        return time_hours

    def _get_current_season(self) -> dict | None:
        """Get the current season's TOU schedule based on current month."""
        if not self.tou_schedule or "strategyList" not in self.tou_schedule:
            return None

        from homeassistant.util import dt as dt_util
        current_month = dt_util.now().month

        for season in self.tou_schedule["strategyList"]:
            months_str = season.get("month", "")
            if months_str:
                months = [int(m) for m in months_str.split(",")]
                if current_month in months:
                    return season

        return None

    def _get_current_rate_period(self) -> dict | None:
        """Get the current rate period details."""
        season = self._get_current_season()
        if not season or "dayTypeVoList" not in season:
            return None

        from datetime import datetime
        from homeassistant.util import dt as dt_util
        current_time = dt_util.now().time()
        _LOGGER.info("Looking for TOU period at current time: %s", current_time)

        # Get the first day type (usually "Every day")
        day_type = season["dayTypeVoList"][0]
        if "detailVoList" not in day_type:
            return None

        # Log all periods for debugging
        _LOGGER.info("Available TOU periods:")
        for p in day_type["detailVoList"]:
            _LOGGER.info("  %s: %s - %s (waveType=%s)",
                         p.get("name"),
                         p.get("startHourTime"),
                         p.get("endHourTime"),
                         p.get("waveType"))

        # Find the current time period
        for period in day_type["detailVoList"]:
            start_str = period.get("startHourTime", "")
            end_str = period.get("endHourTime", "")

            if not start_str or not end_str:
                continue

            # Handle 24:00 (end of day) by converting to 23:59:59
            if end_str == "24:00":
                end_str = "23:59"

            # Parse time strings (format: "HH:MM")
            start_parts = start_str.split(":")
            end_parts = end_str.split(":")

            if len(start_parts) == 2 and len(end_parts) == 2:
                start_time = datetime.strptime(start_str, "%H:%M").time()
                end_time = datetime.strptime(end_str, "%H:%M").time()

                _LOGGER.info("Checking period %s: %s <= %s <= %s?",
                             period.get("name"), start_time, current_time, end_time)

                # Handle periods that cross midnight
                if end_time < start_time:
                    if current_time >= start_time or current_time < end_time:
                        _LOGGER.info("Matched period (crosses midnight): %s", period.get("name"))
                        return {**period, **day_type}
                else:
                    # Use <= for end time to include the exact end minute
                    if start_time <= current_time <= end_time:
                        _LOGGER.info("Matched period: %s", period.get("name"))
                        return {**period, **day_type}

        _LOGGER.warning("No matching TOU period found for time %s", current_time)
        return None

    @property
    def tou_current_period(self) -> str | None:
        """Get the current TOU period name (e.g., 'on-peak', 'off-peak')."""
        period = self._get_current_rate_period()
        return period.get("name") if period else None

    @property
    def tou_current_rate(self) -> float | None:
        """Get the current electricity rate in $/kWh."""
        period = self._get_current_rate_period()
        if not period:
            return None

        wave_type = period.get("waveType")
        if wave_type == 2:  # Peak
            return period.get("eleticRatePeak")
        elif wave_type == 0:  # Off-peak/Valley
            return period.get("eleticRateValley")
        elif wave_type == 1:  # Shoulder
            return period.get("eleticRateShoulder")

        return None

    def _get_next_rate_period(self) -> dict | None:
        """Get the next rate period details."""
        season = self._get_current_season()
        if not season or "dayTypeVoList" not in season:
            return None

        from homeassistant.util import dt as dt_util
        from datetime import datetime
        current_time = dt_util.now().time()

        day_type = season["dayTypeVoList"][0]
        if "detailVoList" not in day_type:
            return None

        periods = day_type["detailVoList"]

        # Find next period
        for i, period in enumerate(periods):
            start_str = period.get("startHourTime", "")
            if not start_str:
                continue

            start_time = datetime.strptime(start_str, "%H:%M").time()

            if current_time < start_time:
                # Merge day_type to include rate fields
                return {**period, **day_type}

        # If no future period today, return first period of tomorrow
        if periods:
            return {**periods[0], **day_type}

        return None

    @property
    def tou_next_period_start(self) -> str | None:
        """Get the start time of the next rate period."""
        period = self._get_next_rate_period()
        return period.get("startHourTime") if period else None

    @property
    def tou_next_period_name(self) -> str | None:
        """Get the name of the next rate period (e.g., 'on-peak', 'off-peak')."""
        period = self._get_next_rate_period()
        return period.get("name") if period else None

    @property
    def tou_next_period_rate(self) -> float | None:
        """Get the electricity rate for the next period in $/kWh."""
        period = self._get_next_rate_period()
        if not period:
            return None

        wave_type = period.get("waveType")
        if wave_type == 2:  # Peak
            return period.get("eleticRatePeak")
        elif wave_type == 0:  # Off-peak/Valley
            return period.get("eleticRateValley")
        elif wave_type == 1:  # Shoulder
            return period.get("eleticRateShoulder")

        return None

    @property
    def tou_utility_company(self) -> str | None:
        """Get the utility company name."""
        if not self.tou_schedule or "template" not in self.tou_schedule:
            return None
        return self.tou_schedule["template"].get("electricCompany")

    @property
    def tou_rate_plan(self) -> str | None:
        """Get the rate plan name."""
        if not self.tou_schedule or "template" not in self.tou_schedule:
            return None
        return self.tou_schedule["template"].get("gridType")

    async def _mode_change_applied(self, mode: Mode) -> bool:
        """Report whether the gateway is now in the mode a failed set_mode asked for.

        Never raises: this runs while handling a set_mode failure, and an error
        here only means the change could not be confirmed.
        """
        target = WORK_MODE_TO_KEY.get(getattr(mode, "workMode", None))
        if target is None:
            return False
        try:
            await self._fetch_current_mode()
        except Exception as err:  # noqa: BLE001 - unconfirmed, not fatal
            _LOGGER.debug("Could not confirm mode change: %s", _describe(err))
            return False
        return self.current_mode == target

    async def async_set_mode(self, mode: Mode) -> None:
        """Set the operating mode, retrying on transient errors.

        A transient error from updateTouMode does not mean the change was lost.
        The backend can take longer to answer than the client waits (switching to
        Time of Use has timed out the read while the gateway changed mode anyway),
        so before retrying or failing, ask the gateway which mode it is in. Without
        that check the user is told the change failed when it succeeded.

        Retrying is safe: the request carries the full target state (mode and
        reserve), so sending it twice leaves the gateway where one send would.
        """
        last_error: BaseException | None = None

        for attempt in range(MAX_RETRIES + 1):
            try:
                # set_mode is async, await it directly (not via executor)
                async with self._client_lock:
                    await _async_resolve(self._client.set_mode(mode))
                # Success! Request immediate refresh to get updated data
                await self.async_request_refresh()

                if attempt > 0:
                    _LOGGER.info("Successfully set mode after %d retry(ies)", attempt)
                return

            except TRANSIENT_ERRORS as err:
                last_error = err
                _LOGGER.warning(
                    "Transient error setting mode (attempt %d/%d): %s. "
                    "Checking whether the gateway applied it anyway...",
                    attempt + 1,
                    MAX_RETRIES + 1,
                    _describe(err),
                )
                # Give the gateway a moment to finish before asking.
                await asyncio.sleep(RETRY_DELAY)

                if await self._mode_change_applied(mode):
                    _LOGGER.info(
                        "Mode change was applied despite the error (%s)", _describe(err)
                    )
                    self.async_update_listeners()
                    await self.async_request_refresh()
                    return

                if attempt < MAX_RETRIES:
                    continue

                _LOGGER.error(
                    "Failed to set mode after %d attempts: %s",
                    MAX_RETRIES + 1,
                    _describe(err),
                )
                raise UpdateFailed(
                    f"Failed to set mode after {MAX_RETRIES + 1} attempts: {_describe(err)}"
                ) from err

            except Exception as err:
                _LOGGER.exception("Failed to set mode")
                raise UpdateFailed(f"Failed to set mode: {_describe(err)}") from err

        raise UpdateFailed(f"Failed to set mode: {last_error}") from last_error

    async def async_set_smart_switch_state(self, circuits: tuple[int, ...], state: bool) -> None:
        """Turn one or more smart circuits (numbered 1-3) on or off, with retry logic.

        Circuits not listed are left unchanged. Merged circuits 1 and 2 must be
        passed together; the library refuses to set them to different values.
        """
        desired: list[bool | None] = [None, None, None]
        for circuit in circuits:
            desired[circuit - 1] = state
        switch_state = SwitchState(desired)
        last_error = None

        for attempt in range(MAX_RETRIES + 1):
            try:
                # set_smart_switch_state is async, await it directly (not via executor)
                async with self._client_lock:
                    await _async_resolve(self._client.set_smart_switch_state(switch_state))

                # Reflect the new state right away; the gateway's own report
                # follows on the refresh.
                if self.smart_circuit_relays is not None:
                    for circuit in circuits:
                        if circuit <= len(self.smart_circuit_relays):
                            self.smart_circuit_relays[circuit - 1] = int(state)
                    self.async_update_listeners()

                # Success! Request immediate refresh
                await self.async_request_refresh()

                if attempt > 0:
                    _LOGGER.info("Successfully set smart switch state after %d retry(ies)", attempt)
                return

            except (DeviceTimeoutException, GatewayOfflineException) as err:
                last_error = err

                if attempt < MAX_RETRIES:
                    _LOGGER.warning(
                        "Timeout setting smart switch (attempt %d/%d): %s. Retrying in %d seconds...",
                        attempt + 1,
                        MAX_RETRIES + 1,
                        _describe(err),
                        RETRY_DELAY,
                    )
                    await asyncio.sleep(RETRY_DELAY)
                    continue

                _LOGGER.error("Failed to set smart switch after %d attempts: %s", MAX_RETRIES + 1, err)
                raise UpdateFailed(f"Failed to set smart switch after {MAX_RETRIES + 1} attempts: {err}") from err

            except Exception as err:
                _LOGGER.exception("Failed to set smart switch state")
                raise UpdateFailed(f"Failed to set smart switch state: {err}") from err

        raise UpdateFailed(f"Failed to set smart switch state: {last_error}") from last_error
