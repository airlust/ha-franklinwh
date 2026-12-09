"""Riding out brief FranklinWH cloud outages, login in particular.

FranklinWH's login endpoint (appUserOrInstallerLogin) sometimes answers with
HTTP 502 for hours at a time, failing some requests and not others. The
franklinwh library tries the login exactly once and raises on the first bad
response, so:

- a new install's config flow, which logs in once, showed "Failed to connect"
  for what was a server-side blip;
- a token refresh during normal polling surfaced as an unexpected error, which
  skipped the update cycle's retry and stale-data handling and took every
  entity unavailable at once;
- Home Assistant's own setup retries each got a single login attempt, so setup
  could take dozens of tries to land on a good response.

RetryingTokenFetcher retries the login a few times on transient failures only.
Bad credentials and a locked account are never retried: the library raises its
own exceptions for those, and they pass straight through.
"""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
from franklinwh import TokenFetcher

_LOGGER = logging.getLogger(__name__)

# Seconds to wait between login attempts: three attempts in all. Kept short
# because a login can run inside the update cycle, which has its own retries.
LOGIN_RETRY_DELAYS: tuple[float, ...] = (2, 5)


class LoginUnavailable(Exception):
    """FranklinWH's login service failed transiently on every attempt.

    This says nothing about the credentials: they were never rejected.
    """


def is_cloud_outage(err: BaseException) -> bool:
    """Return True if err means FranklinWH's servers, not the request, failed.

    That is a 5xx answer, a timeout, a dropped or refused connection, or an
    HTML error page or empty body where the API's JSON should be (the library
    reads most responses without checking the status, so a proxy's 502 arrives
    that way). A 4xx answer, and anything the API answered in JSON, is not.
    """
    if isinstance(err, LoginUnavailable):
        return True
    if isinstance(err, httpx.HTTPStatusError):
        return err.response.status_code >= 500
    if isinstance(err, json.JSONDecodeError):
        # Only an HTML error page or an empty body. Malformed JSON from the API
        # itself is a different problem, and retrying won't fix it.
        return err.doc.lstrip()[:1] in ("", "<")
    return isinstance(
        err,
        (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError),
    )


def _describe(err: BaseException) -> str:
    if isinstance(err, httpx.HTTPStatusError):
        return f"HTTP {err.response.status_code}"
    text = str(err)
    return f"{type(err).__name__}: {text}" if text else type(err).__name__


class RetryingTokenFetcher(TokenFetcher):
    """TokenFetcher that retries the login through brief server errors."""

    async def get_token(self):
        """Log in, retrying transient failures. Raises LoginUnavailable if all fail."""
        delays = (*LOGIN_RETRY_DELAYS, None)
        for attempt, delay in enumerate(delays, start=1):
            try:
                return await super().get_token()
            except Exception as err:
                if not is_cloud_outage(err):
                    raise
                if delay is None:
                    _LOGGER.warning(
                        "FranklinWH login failed after %d attempts (%s); "
                        "its servers may be down",
                        attempt,
                        _describe(err),
                    )
                    raise LoginUnavailable(
                        f"FranklinWH login failed after {attempt} attempts: "
                        f"{_describe(err)}"
                    ) from err
                _LOGGER.warning(
                    "FranklinWH login failed (%s), attempt %d/%d. Retrying in %ss",
                    _describe(err),
                    attempt,
                    len(delays),
                    delay,
                )
                await asyncio.sleep(delay)
        raise AssertionError("unreachable")  # pragma: no cover
