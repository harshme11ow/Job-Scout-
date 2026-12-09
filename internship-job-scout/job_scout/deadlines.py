"""Conservative application-deadline evidence from employer postings."""
import re
from datetime import date, datetime

_MONTHS = {name: i for i, name in enumerate((
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
), 1)}
_MONTHS.update({name[:3]: i for name, i in _MONTHS.items()})
_MONTHS["sept"] = 9
_TEXT_DEADLINE = re.compile(
    r"\b(?:application(?:s)? (?:submission )?(?:deadline|clos(?:e|es|ing date)|will close)"
    r"|applications (?:are |remain )?open (?:until|through)"
    r"|applications must be submitted by|submit (?:an |your )?application by"
    r"|deadline to (?:apply|submit (?:an |your )?application)"
    r"|last day to apply|apply (?:by|no later than))"
    r"\s*(?:(?:is|on|by)\b\s*)?(?:[:\u2013\u2014-]\s*)?"
    r"(?:(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)[, ]+)?"
    r"(?P<date>\d{4}-\d{2}-\d{2}|\d{1,2}/\d{1,2}/\d{4}"
    r"|[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4})(?![\w/-])",
    re.I,
)
_SOFT = re.compile(
    r"\b(?:priority (?:application(?:s)?(?: submission)?(?: deadline)?|review|consideration|deadline)|"
    r"early (?:review|consideration)|for preferred|first (?:review|consideration|round)|"
    r"preferred deadline|recommended|tentative|subject to change|(?:until|once) (?:the role is )?filled|"
    r"rolling basis|rolling applications|final deadline (?:to be announced|tbd))\b", re.I,
)


def posted_day(value):
    """Use the advertised calendar date, including when the feed supplies a time."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip()).date()
    except ValueError:
        return None


def _text_day(value):
    iso = posted_day(value)
    if iso:
        return iso
    try:
        if "/" in value:
            month, day, year = (int(part) for part in value.split("/"))
        else:
            name, day, year = re.fullmatch(r"([a-z]{3,9})\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})", value.lower()).groups()
            month, day, year = _MONTHS[name], int(day), int(year)
        return date(year, month, day)
    except (AttributeError, KeyError, ValueError):
        return None


def application_deadline(description, published="", structured=""):
    """Trust a feed's explicit close date, otherwise require one unambiguous explicit date."""
    value = posted_day(structured)
    if value:
        return value.isoformat()
    description = ' '.join(description.split())
    if _SOFT.search(description):
        return None
    matches = [_text_day(match["date"]) for match in _TEXT_DEADLINE.finditer(description)]
    if not matches or None in matches or len(set(matches)) != 1:
        return None
    value = matches[0]
    first_seen = posted_day(published)
    return value.isoformat() if not first_seen or value >= first_seen else None
