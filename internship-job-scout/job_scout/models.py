from dataclasses import dataclass
from datetime import datetime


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


@dataclass(frozen=True)
class Result:
    score: int
    reasons: tuple[str, ...]
    flags: tuple[str, ...]
