"""Shared lightweight parsing helpers used across composn, food, and activities."""
import datetime as dt

from django.utils import timezone


def safe_int(val, default=None):
    """Parse an integer safely, returning `default` on invalid input."""
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def parse_dt_local(val):
    """Parse an HTML datetime-local string into a timezone-aware datetime, or None."""
    if not val:
        return None
    try:
        naive = dt.datetime.fromisoformat(val.strip())
        return timezone.make_aware(naive) if timezone.is_naive(naive) else naive
    except ValueError:
        return None
