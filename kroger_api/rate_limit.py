"""Daily rate-limit tracking for Kroger Public API endpoints."""

from datetime import datetime, timezone
import threading
from typing import Any, Callable, Dict, Optional
from urllib.parse import urlsplit

DEFAULT_DAILY_LIMITS: Dict[str, Optional[int]] = {
    "authorization": None,
    "products": 10_000,
    "locations": 1_600,
    "cart": 5_000,
    "identity": 5_000,
}


def categorize_endpoint(endpoint: str) -> str:
    """Map an API endpoint path or URL to its Kroger API category."""
    path = urlsplit(endpoint).path.lower()
    if path.startswith("/v1/connect/oauth2"):
        return "authorization"
    if path.startswith("/v1/products"):
        return "products"
    if path.startswith("/v1/locations"):
        return "locations"
    if path.startswith("/v1/cart"):
        return "cart"
    if path.startswith("/v1/identity"):
        return "identity"
    return "other"


def parse_retry_after(header_value: Optional[str]) -> Optional[float]:
    """Parse a numeric Retry-After header value in seconds, if valid."""
    if not header_value:
        return None
    try:
        seconds = float(header_value.strip())
    except ValueError:
        return None
    return max(0.0, seconds)


class RateLimitTracker:
    """Thread-safe daily call counter per Kroger API category."""

    def __init__(
        self,
        daily_limits: Optional[Dict[str, Optional[int]]] = None,
        date_provider: Optional[Callable[[], str]] = None,
    ) -> None:
        self._daily_limits: Dict[str, Optional[int]] = dict(
            DEFAULT_DAILY_LIMITS if daily_limits is None else daily_limits
        )
        self._date_provider = date_provider or (lambda: datetime.now(timezone.utc).date().isoformat())
        self._lock = threading.Lock()
        self._current_date = self._date_provider()
        self._calls: Dict[str, int] = {}
        self._rate_limited_count: Dict[str, int] = {}
        self._last_retry_after: Dict[str, Optional[float]] = {}

    def _roll_day_if_needed(self) -> None:
        today = self._date_provider()
        if today != self._current_date:
            self._current_date = today
            self._calls.clear()
            self._rate_limited_count.clear()
            self._last_retry_after.clear()

    def record_request(
        self,
        endpoint: str,
        status_code: Optional[int] = None,
        retry_after: Optional[float] = None,
    ) -> None:
        """Record an API request for the category matching ``endpoint``."""
        category = categorize_endpoint(endpoint)
        with self._lock:
            self._roll_day_if_needed()
            self._calls[category] = self._calls.get(category, 0) + 1
            if status_code == 429:
                self._rate_limited_count[category] = self._rate_limited_count.get(category, 0) + 1
                if retry_after is not None:
                    self._last_retry_after[category] = retry_after

    def get_usage(self, category: Optional[str] = None) -> Dict[str, Any]:
        """Return tracked usage for a single category or all known categories."""
        with self._lock:
            self._roll_day_if_needed()
            if category is not None:
                return self._build_entry(category)

            categories = list(dict.fromkeys([*self._daily_limits.keys(), *self._calls.keys()]))
            return {
                "date": self._current_date,
                "categories": {cat: self._build_entry(cat) for cat in categories},
            }

    def _build_entry(self, category: str) -> Dict[str, Any]:
        calls = self._calls.get(category, 0)
        limit = self._daily_limits.get(category)
        remaining = max(0, limit - calls) if limit is not None else None
        return {
            "calls": calls,
            "limit": limit,
            "remaining": remaining,
            "rate_limited_count": self._rate_limited_count.get(category, 0),
            "last_retry_after": self._last_retry_after.get(category),
            "date": self._current_date,
        }

    def reset(self) -> None:
        """Clear all tracked counters."""
        with self._lock:
            self._current_date = self._date_provider()
            self._calls.clear()
            self._rate_limited_count.clear()
            self._last_retry_after.clear()
