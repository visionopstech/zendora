import os

import httpx
import pytest

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://user:pass@localhost/test_db")
os.environ.setdefault("JWT_SECRET", "test-secret")
os.environ.setdefault("STRIPE_SECRET_KEY", "test")
os.environ.setdefault("STRIPE_PUBLISHABLE_KEY", "test")
os.environ.setdefault("STRIPE_WEBHOOK_SECRET", "test")
os.environ.setdefault("AWS_REGION", "us-east-1")
os.environ.setdefault("SES_FROM_EMAIL", "test@example.com")

from app.services.google_geocoding_service import (  # noqa: E402
    RetryableGoogleGeocodingError,
    geocode_postal_code,
)
from app.tasks.geocoding_tasks import _merge_address, _same_postal_code  # noqa: E402


def test_geocode_postal_code_maps_google_address_components():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.params["components"] == "postal_code:78701|country:US"
        assert request.url.params["key"] == "google-key"
        return httpx.Response(
            200,
            json={
                "status": "OK",
                "results": [
                    {
                        "address_components": [
                            {
                                "long_name": "Austin",
                                "short_name": "Austin",
                                "types": ["locality"],
                            },
                            {
                                "long_name": "Texas",
                                "short_name": "TX",
                                "types": ["administrative_area_level_1"],
                            },
                            {
                                "long_name": "United States",
                                "short_name": "US",
                                "types": ["country"],
                            },
                            {
                                "long_name": "78701",
                                "short_name": "78701",
                                "types": ["postal_code"],
                            },
                        ]
                    }
                ],
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        address = geocode_postal_code("78701", "US", api_key="google-key", client=client)

    assert address == {
        "street": None,
        "city": "Austin",
        "state": "TX",
        "zip_code": "78701",
        "country": "United States",
        "additional_info": None,
    }


def test_geocode_postal_code_returns_none_for_zero_results():
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"status": "ZERO_RESULTS", "results": []})
    )
    with httpx.Client(transport=transport) as client:
        assert geocode_postal_code("missing", api_key="google-key", client=client) is None


def test_geocode_postal_code_marks_rate_limit_as_retryable():
    transport = httpx.MockTransport(
        lambda _request: httpx.Response(200, json={"status": "OVER_QUERY_LIMIT", "results": []})
    )
    with httpx.Client(transport=transport) as client:
        with pytest.raises(RetryableGoogleGeocodingError):
            geocode_postal_code("78701", api_key="google-key", client=client)


def test_merge_address_preserves_explicit_foveo_fields():
    current = {
        "street": "Known street",
        "city": None,
        "state": None,
        "zip_code": "78701",
        "country": "",
        "additional_info": "Suite 2",
    }
    google = {
        "street": None,
        "city": "Austin",
        "state": "TX",
        "zip_code": "78701",
        "country": "United States",
        "additional_info": None,
    }

    assert _merge_address(current, google) == {
        "street": "Known street",
        "city": "Austin",
        "state": "TX",
        "zip_code": "78701",
        "country": "United States",
        "additional_info": "Suite 2",
    }


def test_postal_code_comparison_handles_common_formatting():
    assert _same_postal_code("K1A 0B1", "k1a0b1")
    assert _same_postal_code("12345-6789", "123456789")
    assert not _same_postal_code("78701", "78702")
