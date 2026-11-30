"""Small HTTP retry helpers shared by feed and notification providers."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime


def retry_after(headers):
    value = headers.get("Retry-After") if headers else None
    if not value:
        return 0
    try:
        return max(0, min(86400, int(value)))
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            return max(0, min(86400, (when - datetime.now(timezone.utc)).total_seconds()))
        except (TypeError, ValueError, OverflowError):
            return 0
