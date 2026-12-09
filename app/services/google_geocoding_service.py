from __future__ import annotations

from typing import Optional

import httpx

from app.core.config import settings

GOOGLE_GEOCODING_URL = "https://maps.googleapis.com/maps/api/geocode/json"


class GoogleGeocodingError(Exception):
    """A permanent Google Geocoding API or configuration error."""


class RetryableGoogleGeocodingError(GoogleGeocodingError):
    """A temporary Google Geocoding API error that Celery should retry."""


def geocode_postal_code(
    postal_code: str,
    country: Optional[str] = None,
    *,
    api_key: Optional[str] = None,
    client: Optional[httpx.Client] = None,
) -> Optional[dict]:
    """Resolve a postal code to the address fields Google can determine."""
    key = api_key or settings.google_geocoding_api_key
    if not key:
        raise GoogleGeocodingError("Google Geocoding API key is not configured")

    components = [f"postal_code:{postal_code.strip()}"]
    if country:
        components.append(f"country:{country.strip()}")

    own_client = client is None
    http_client = client or httpx.Client(timeout=settings.google_geocoding_timeout_seconds)
    try:
        try:
            response = http_client.get(
                GOOGLE_GEOCODING_URL,
                params={"components": "|".join(components), "key": key},
            )
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 429 or exc.response.status_code >= 500:
                raise RetryableGoogleGeocodingError(
                    f"Google Geocoding HTTP {exc.response.status_code}"
                ) from exc
            raise GoogleGeocodingError(f"Google Geocoding HTTP {exc.response.status_code}") from exc
        except httpx.TransportError as exc:
            raise RetryableGoogleGeocodingError("Could not reach Google Geocoding API") from exc
    finally:
        if own_client:
            http_client.close()

    try:
        payload = response.json()
    except ValueError as exc:
        raise RetryableGoogleGeocodingError("Google Geocoding returned invalid JSON") from exc

    status = payload.get("status")
    if status == "ZERO_RESULTS":
        return None
    if status in {"OVER_QUERY_LIMIT", "UNKNOWN_ERROR"}:
        raise RetryableGoogleGeocodingError(
            payload.get("error_message") or f"Google Geocoding status: {status}"
        )
    if status != "OK":
        raise GoogleGeocodingError(
            payload.get("error_message") or f"Google Geocoding status: {status}"
        )

    results = payload.get("results") or []
    if not results:
        return None
    return _address_from_components(results[0].get("address_components") or [], postal_code)


def _address_from_components(components: list[dict], fallback_postal_code: str) -> dict:
    by_type: dict[str, dict] = {}
    for component in components:
        for component_type in component.get("types") or []:
            by_type.setdefault(component_type, component)

    street_parts = [
        _component_name(by_type, "street_number"),
        _component_name(by_type, "route"),
    ]
    city = (
        _component_name(by_type, "locality")
        or _component_name(by_type, "postal_town")
        or _component_name(by_type, "administrative_area_level_2")
    )
    postal_code = _component_name(by_type, "postal_code") or fallback_postal_code
    postal_suffix = _component_name(by_type, "postal_code_suffix")
    if postal_suffix and "-" not in postal_code:
        postal_code = f"{postal_code}-{postal_suffix}"

    address = {
        "street": " ".join(part for part in street_parts if part) or None,
        "city": city,
        "state": _component_name(by_type, "administrative_area_level_1", short=True),
        "zip_code": postal_code,
        "country": _component_name(by_type, "country"),
        "additional_info": None,
    }
    return address


def _component_name(
    components: dict[str, dict], component_type: str, *, short: bool = False
) -> Optional[str]:
    component = components.get(component_type)
    if not component:
        return None
    key = "short_name" if short else "long_name"
    return component.get(key) or component.get("long_name")
