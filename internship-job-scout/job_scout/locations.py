"""Classify locations advertised by the employer for the configured search."""
import re


STATE_NAMES = dict(part.split(":", 1) for part in (
    "AL:Alabama|AK:Alaska|AZ:Arizona|AR:Arkansas|CA:California|CO:Colorado|"
    "CT:Connecticut|DE:Delaware|DC:District of Columbia|FL:Florida|GA:Georgia|"
    "HI:Hawaii|ID:Idaho|IL:Illinois|IN:Indiana|IA:Iowa|KS:Kansas|KY:Kentucky|"
    "LA:Louisiana|ME:Maine|MD:Maryland|MA:Massachusetts|MI:Michigan|"
    "MN:Minnesota|MS:Mississippi|MO:Missouri|MT:Montana|NE:Nebraska|NV:Nevada|"
    "NH:New Hampshire|NJ:New Jersey|NM:New Mexico|NY:New York|NC:North Carolina|"
    "ND:North Dakota|OH:Ohio|OK:Oklahoma|OR:Oregon|PA:Pennsylvania|RI:Rhode Island|"
    "SC:South Carolina|SD:South Dakota|TN:Tennessee|TX:Texas|UT:Utah|VT:Vermont|"
    "VA:Virginia|WA:Washington|WV:West Virginia|WI:Wisconsin|WY:Wyoming"
).split("|"))
STATE_CODES = {name.casefold(): code for code, name in STATE_NAMES.items()}
US_NAMES = {"us", "usa", "united states", "united states of america"}
FOREIGN_MARKERS = {
    "canada", "british columbia", "alberta", "saskatchewan", "manitoba",
    "quebec", "new brunswick", "nova scotia", "united kingdom", "uk",
    "england", "germany", "india", "australia", "mexico", "georgia (country)", "france", "japan",
    "china", "netherlands", "switzerland", "spain", "italy", "israel", "brazil", "singapore",
    "poland", "denmark", "sweden", "finland", "turkey", "türkiye", "ireland", "south korea",
}
CITY_STATES = {
    "atlanta": "GA", "greater atlanta": "GA", "atlanta metropolitan area": "GA",
    "atlanta metro": "GA",
    "new york city": "NY", "nyc": "NY",
    "san francisco": "CA", "san francisco bay area": "CA", "los angeles": "CA",
    "greater los angeles": "CA", "silicon valley": "CA", "san diego": "CA",
    "kennedy space center": "FL",
}
CANADIAN_CITIES = {"vancouver", "toronto", "montreal", "montréal", "ottawa", "calgary", "edmonton", "winnipeg"}


def _country_name(value):
    return value.strip().replace(".", "").casefold()


def us_locations(location, country=""):
    """Return (state code, city/site) pairs with evidence of a U.S. work location."""
    if country and _country_name(country) not in US_NAMES:
        return []
    found = []
    for place in re.split(r"[;|/\n]|\s+or\s+|\s+[–—-]\s+", location, flags=re.I):
        place = re.sub(r"\s*\((?:hybrid|on[- ]?site|remote|in[- ]person)\)\s*$", "", place, flags=re.I)
        parts = [part.strip() for part in place.split(",") if part.strip()]
        if not parts or any(part.casefold() in FOREIGN_MARKERS for part in parts):
            continue
        # A city can share a name with a foreign region (e.g. Ontario, CA).
        if parts[-1].casefold() in {"ontario", "bc", "qc", "ab", "on"}:
            continue
        explicitly_us = bool(country) or any(_country_name(part) in US_NAMES for part in parts)
        parts = [part for part in parts if _country_name(part) not in US_NAMES]
        if not parts:
            if explicitly_us:
                found.append(("", ""))
            continue
        last = re.sub(r"\s+\d{5}(?:-\d{4})?$", "", parts[-1])
        state = STATE_CODES.get(last.casefold())
        city = ", ".join(parts[:-1])
        if last in STATE_NAMES and (city or explicitly_us):
            state = last
        if not state:
            # Some boards use "City ST" without a comma.
            short = re.fullmatch(r"(.+?)\s+([A-Z]{2})", last)
            if short and short[2] in STATE_NAMES:
                city, state = short.groups()
        if not state and len(parts) == 1:
            city = last
            state = CITY_STATES.get(last.casefold())
        if state == "GA" and not city and not explicitly_us:
            continue  # "Georgia" alone can also refer to the country.
        if state == "CA" and not explicitly_us and city.casefold() in CANADIAN_CITIES:
            continue  # In this context CA can be the country code for Canada.
        if state or explicitly_us:
            found.append((state or "", city.casefold()))
    return found


def _location_exception(job, locations, profile):
    for rule in profile.get("location_exceptions", ()):
        state = rule.get("state")
        if state and not any(code == state for code, _ in locations):
            continue
        employer = rule.get("employers", ())
        title = rule.get("title_phrase")
        site = rule.get("site")
        if employer and job.company.casefold() not in {name.casefold() for name in employer}:
            continue
        if title and not re.search(rf"\b{re.escape(title)}\b", job.title, re.I):
            continue
        if site and not any(
            re.search(rf"\b{re.escape(site)}\b", city, re.I) for code, city in locations if code == state
        ):
            continue
        return rule["name"]
    return None


def workplace(job):
    value = " ".join((job.work_mode or "", job.location))
    if re.search(r"\bhybrid\b", value, re.I):
        return "hybrid"
    if re.search(r"\b(?:remote|telecommute|virtual)\b", value, re.I):
        return "remote"
    return ""


def location_match(job, profile):
    settings = profile.get("geography")
    if settings is not None:
        locations = us_locations(job.location, job.country)
        mode = workplace(job)
        foreign = bool(job.country and _country_name(job.country) not in US_NAMES) or (
            not locations and any(re.search(rf"\b{re.escape(marker)}\b", job.location, re.I) for marker in FOREIGN_MARKERS)
        )
        if foreign:
            return ("international", "International location") if settings.get("include_international") else None
        if mode == "remote" and not settings.get("include_remote", True):
            return None
        if any(state == "GA" for state, _ in locations):
            return "georgia", "Georgia"
        if any(state in settings.get("southeast_states", ()) for state, _ in locations):
            return "southeast", "Southeastern U.S."
        exception = _location_exception(job, locations, profile)
        if exception:
            return "exception", exception
        if mode == "remote":
            return "remote", "Remote work location"
        if locations:
            return ("nationwide", "Nationwide U.S.") if settings.get("include_nationwide", True) else None
        if settings.get("include_unknown", True):
            return "unknown", "Work location unconfirmed"
        return None
    return _legacy_location(job, profile)


def _legacy_location(job, profile):
    locations = us_locations(job.location, job.country)
    if not locations:
        return None
    preferred = profile.get("preferred_states", ())
    metros = profile.get("preferred_metros", {})
    for state, city in locations:
        if state in preferred or city in {name.casefold() for name in metros.get(state, ())}:
            return "preferred", "Preferred location"
    exception = _location_exception(job, locations, profile)
    if exception:
        return "exception", exception
    if any(state in profile.get("major_hub_states", ()) for state, _ in locations):
        return "hub", "Other major engineering market"
    return None
