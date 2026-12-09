"""Client for the public NPPES NPI Registry API (CMS).

https://npiregistry.cms.hhs.gov/api-page — free, no API key. Only provider
names and NPIs are sent; never patient data.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import httpx

NPPES_API_URL = "https://npiregistry.cms.hhs.gov/api/"
NPPES_API_VERSION = "2.1"
NPPES_TIMEOUT_SECONDS = 8.0
NPPES_MAX_LIMIT = 200

# Registry data changes slowly; a day of caching keeps repeated searches for
# the same name (preview, edit, search again) off the public API.
_CACHE_TTL_SECONDS = 24 * 60 * 60
_CACHE_MAX_ENTRIES = 512
_cache: dict[tuple[tuple[str, str], ...], tuple[float, list[dict[str, Any]]]] = {}
_cache_lock = threading.Lock()


class NppesApiError(Exception):
    """The registry could not be reached or answered with an HTTP error."""


class NppesQueryError(Exception):
    """The registry rejected the search criteria (its "Errors" payload)."""


def _cache_get(key: tuple[tuple[str, str], ...]) -> list[dict[str, Any]] | None:
    with _cache_lock:
        entry = _cache.get(key)

        if entry is None:
            return None

        stored_at, results = entry

        if time.monotonic() - stored_at > _CACHE_TTL_SECONDS:
            del _cache[key]
            return None

        return results


def _cache_put(key: tuple[tuple[str, str], ...], results: list[dict[str, Any]]) -> None:
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX_ENTRIES:
            # Drop the oldest entry; dicts keep insertion order.
            del _cache[next(iter(_cache))]

        _cache[key] = (time.monotonic(), results)


def search_npi_registry(**criteria: str | int) -> list[dict[str, Any]]:
    """Run one registry search and return its raw "results" list.

    criteria are registry parameters (number, first_name, last_name,
    organization_name, enumeration_type, city, state, limit, ...). Empty
    values are left out.
    """
    params = {key: str(value) for key, value in criteria.items() if value not in (None, "")}
    params["version"] = NPPES_API_VERSION
    key = tuple(sorted(params.items()))

    cached = _cache_get(key)
    if cached is not None:
        return cached

    try:
        response = httpx.get(NPPES_API_URL, params=params, timeout=NPPES_TIMEOUT_SECONDS)
    except httpx.HTTPError as exc:
        raise NppesApiError(f"NPI Registry request failed: {exc.__class__.__name__}") from exc

    if response.status_code >= 400:
        raise NppesApiError(f"NPI Registry returned HTTP {response.status_code}.")

    try:
        payload = response.json()
    except ValueError as exc:
        raise NppesApiError("NPI Registry returned a response that is not JSON.") from exc

    if not isinstance(payload, dict):
        raise NppesApiError("NPI Registry returned an unexpected response.")

    # Invalid criteria come back as HTTP 200 with an "Errors" list.
    errors = payload.get("Errors")
    if errors:
        first = errors[0] if isinstance(errors, list) and errors else {}
        description = first.get("description") if isinstance(first, dict) else None
        raise NppesQueryError(str(description or "The NPI Registry rejected the search."))

    results = payload.get("results") or []
    if not isinstance(results, list):
        raise NppesApiError("NPI Registry returned an unexpected response.")

    _cache_put(key, results)
    return results
