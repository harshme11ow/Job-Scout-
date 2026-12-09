from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlsplit


def valid_posting_url(value):
    if not isinstance(value, str) or '\\' in value or any(char.isspace() or ord(char) < 32 for char in value):
        return False
    try:
        url = urlsplit(value)
        return (url.scheme == "https" and bool(url.hostname) and url.username is None
                and url.password is None and (url.port is None or 0 < url.port <= 65535))
    except ValueError:
        return False


def posting_date_label(provider, value):
    try:
        day = datetime.fromisoformat(value).date().isoformat()
    except ValueError:
        return "Posting date unavailable"
    label = {"ashby": "Last published", "lever": "Listing created"}.get(provider, "Posted")
    return f"{label} {day}"


@dataclass(frozen=True)
class Job:
    key: str
    provider: str
    company: str
    title: str
    location: str
    url: str
    description: str
    published: str = ""
    is_demo: bool = False
    country: str = ""
    requisition_id: str = ""
    work_mode: str = ""
    employment_type: str = ""
    application_close: str = ""


@dataclass(frozen=True)
class Result:
    score: int
    reasons: tuple[str, ...]
    flags: tuple[str, ...]
