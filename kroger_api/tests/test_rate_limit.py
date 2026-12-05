from unittest.mock import patch

import pytest

from kroger_api import KrogerAPI, KrogerClient, RateLimitError, RateLimitTracker
from kroger_api.rate_limit import categorize_endpoint, parse_retry_after


def test_categorize_endpoint() -> None:
    assert categorize_endpoint("/v1/connect/oauth2/token") == "authorization"
    assert categorize_endpoint("/v1/products?filter.term=milk") == "products"
    assert categorize_endpoint("/v1/locations/01400441") == "locations"
    assert categorize_endpoint("/v1/cart/add") == "cart"
    assert categorize_endpoint("/v1/identity/profile") == "identity"
    assert categorize_endpoint("/v1/unknown") == "other"


def test_parse_retry_after() -> None:
    assert parse_retry_after("5") == 5.0
    assert parse_retry_after(" 2.5 ") == 2.5
    assert parse_retry_after("-1") == 0.0
    assert parse_retry_after("invalid") is None
    assert parse_retry_after(None) is None


def test_rate_limit_tracker_counts_and_day_rollover() -> None:
    current_day = ["2026-12-05"]
    tracker = RateLimitTracker(date_provider=lambda: current_day[0])

    tracker.record_request("/v1/products", status_code=200)
    tracker.record_request("/v1/products", status_code=429, retry_after=3.0)
    tracker.record_request("/v1/locations", status_code=200)
    tracker.record_request("/v1/connect/oauth2/token", status_code=200)

    products = tracker.get_usage("products")
    assert products["calls"] == 2
    assert products["limit"] == 10_000
    assert products["remaining"] == 9_998
    assert products["rate_limited_count"] == 1
    assert products["last_retry_after"] == 3.0
    assert products["date"] == "2026-12-05"

    auth = tracker.get_usage("authorization")
    assert auth["calls"] == 1
    assert auth["limit"] is None
    assert auth["remaining"] is None

    all_usage = tracker.get_usage()
    assert all_usage["date"] == "2026-12-05"
    assert all_usage["categories"]["locations"]["calls"] == 1
    assert all_usage["categories"]["locations"]["remaining"] == 1_599

    # Day rollover resets counters
    current_day[0] = "2026-12-06"
    assert tracker.get_usage("products")["calls"] == 0
    assert tracker.get_usage("products")["remaining"] == 10_000

    tracker.record_request("/v1/cart/add", status_code=200)
    assert tracker.get_usage("cart")["calls"] == 1
    tracker.reset()
    assert tracker.get_usage("cart")["calls"] == 0


def test_client_tracks_requests_and_raises_on_429_without_retries(requests_mock) -> None:
    client = KrogerClient(client_id="cid", client_secret="csec", max_retries=0)
    client.token_info = {"access_token": "tok", "token_type": "Bearer"}

    requests_mock.get(
        "https://api.kroger.com/v1/products",
        status_code=429,
        headers={"Retry-After": "2"},
        json={"error": "rate_limited"},
    )

    with pytest.raises(RateLimitError):
        client._make_request("GET", "/v1/products")

    usage = client.get_rate_limit_usage("products")
    assert usage["calls"] == 1
    assert usage["rate_limited_count"] == 1
    assert usage["last_retry_after"] == 2.0


def test_kroger_api_retries_429_with_retry_after_and_backoff(requests_mock) -> None:
    api = KrogerAPI(
        client_id="cid",
        client_secret="csec",
        max_retries=2,
        backoff_factor=0.5,
    )
    api.client.token_info = {"access_token": "tok", "token_type": "Bearer"}

    requests_mock.get(
        "https://api.kroger.com/v1/products",
        [
            {"status_code": 429, "headers": {"Retry-After": "1.5"}, "json": {"error": "limit"}},
            {"status_code": 429, "json": {"error": "limit"}},
            {"status_code": 200, "json": {"data": [{"productId": "1"}]}},
        ],
    )

    with patch("kroger_api.client.time.sleep") as mock_sleep:
        result = api.client._make_request("GET", "/v1/products")

    assert result == {"data": [{"productId": "1"}]}
    assert [call.args[0] for call in mock_sleep.call_args_list] == [1.5, 1.0]

    usage = api.get_rate_limit_usage("products")
    assert usage["calls"] == 3
    assert usage["rate_limited_count"] == 2
    assert usage["remaining"] == 9_997
