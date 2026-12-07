"""Deterministic explainable heuristic; scores are NOT hiring probabilities."""
import re
from .locations import location_match, workplace
from .models import Result

TECHNICAL = re.compile(
    r"\b(?:electrical|electronics|avionics|embedded|firmware|hardware|power electronics|power systems|"
    r"power distribution|controls?|electromechanical|fpga|asic|rf|radio frequency|pcb|semiconductor|"
    r"microelectronics|analog|digital design|mechatronics|validation|test engineering|systems? engineering|"
    r"battery management|signal integrity|silicon|circuit design|instrumentation|telemetry|plc)\b", re.I)
EXPLICIT_SOFTWARE_TITLE = re.compile(
    r"\b(?:software|swe|sde|sdet|sw[- ]+(?:engineering|engineers?|developers?|development|interns?|internship))\b",
    re.I,
)
SOFTWARE_TITLE = re.compile(
    r"\b(?:software|swe|developers?|(?:front|back)[- ]?end|full[- ]?stack|devops|site reliability|"
    r"web development|mobile apps?|cloud|platform engineer(?:s|ing)?|machine learning|computer vision|"
    r"data (?:science|scientists?|engineering|engineers?)|artificial intelligence|ai)\b", re.I)
HARDWARE_SOFTWARE_TITLE = re.compile(
    r"\b(?:embedded|firmware|electrical|electronics|hardware|avionics|fpga|asic|flight[- ]software|"
    r"flight controls?|gnc|guidance[ ,]+navigation[ ,]+and control|vehicle controls?|motor controls?|"
    r"powertrain|battery management|hil)\b", re.I)
DUTY_START = (r"(?:^|[.!?\n])[^\S\n]*(?:[-*\u2022][^\S\n]*)?"
              r"(?:[a-z][a-z /&-]{0,35}:[^\S\n]*)?(?:you (?:will|would) )?")
HARDWARE_SOFTWARE_DUTY = re.compile(
    DUTY_START + r"(?:assist|automat\w*|build|create|contribute|design|develop|debug|implement|integrate|"
    r"maintain|participate|support|test|validate|work|write)\b[^.!?;\n]{0,140}\b"
    r"(?:firmware|embedded (?:c|software)|device drivers?|bare[- ]metal|"
    r"microcontrollers?|(?:flight|avionics) software|hardware[- ]in[- ]the[- ]loop|"
    r"vehicle control (?:systems?|modules?)|electronic control units?|ecus?|can[- ]bus|motor controllers?|"
    r"test benches?|test equipment|hardware[- ]level tests?|real[- ]world flight data)\b", re.I)
GENERAL_SOFTWARE_DUTY = re.compile(
    DUTY_START + r"(?:build|design|develop|implement|maintain|test)\b[^.!?;\n]{0,65}\b"
    r"(?:web (?:apps?|applications?)|mobile (?:apps?|applications?)|"
    r"backend (?:services|apis)|cloud microservices|full[- ]stack (?:apps?|applications?))\b", re.I)
ROLE_PATTERN = re.compile(r"power|systems? engineer|test engineer|engineering intern|engineer intern", re.I)
ALTERNATE_ENTRY = re.compile(r"\b(?:co[- ]?op|cooperative education|student (?:engineer|trainee)|undergraduate research)\b", re.I)
NON_ENGINEERING = re.compile(r"\b(?:sales|marketing|business|finance|accounting|recruiting|human resources|product marketing|graphic design)\b", re.I)
GRADUATE_TITLE = re.compile(r"^\s*graduate (?:intern|research)|\b(?:ph\.?d\.?|graduate[- ]only)[- ]+(?:intern|research)", re.I)
SUMMER_START = re.compile(r"\b(?:start(?:s|ing)?|begin(?:s|ning)?|commenc(?:e|es|ing)|duration)\b[^.;!?\n]{0,55}\b(?:may|june|july)\s*(?:\d{1,2},?\s+)?(20\d{2})\b", re.I)
INTERNSHIP_PATTERN = re.compile(r"\bintern(?:ship)?\b", re.I)
TERM_PATTERN = re.compile(r"\b(spring|summer|fall|autumn|winter)\s*[-–/]?\s*(20\d{2})\b|\b(20\d{2})\s*[-–/]?\s*(spring|summer|fall|autumn|winter)\b", re.I)
UNDERGRADUATE = re.compile(r"\b(?:bachelor(?:['’]s|s)?|b\.?s\.?(?:e\.?)?|b\.?eng\.?|undergrad(?:uate)?s?|four[- ]year degree)\b", re.I)
ENROLLMENT = re.compile(r"\b(?:pursu(?:e|ing)|enrolled|students?|degree candidates?|majoring)\b", re.I)
FIELD_INTRO = re.compile(
    r"\b(?:degree|program|major|students?|bachelor(?:['’]s|s)?|b\.?s\.?|b\.?eng\.?|majoring)"
    r"(?:\s*(?:,\s*(?:or\s+)?|\bor\b\s*)(?:m\.?s\.?|ph\.?d\.?))*\s+in\s+", re.I
)
GRADUATE_LEVEL = re.compile(r"\b(?:master['’]s|m\.?s\.?|ph\.?d\.?|graduate (?:degree|program|student))\b", re.I)
CLASS_YEARS = ("freshman", "sophomore", "junior", "senior")
CLASS_YEAR = re.compile(r"\b(freshm[ae]n|sophomores?|juniors?|seniors?)\b", re.I)
ACADEMIC_CLASS = re.compile(
    r"\b(?:rising|entering|going into|only|must be|must have|at least|"
    r"standing|year|students?|pursuing|required)\b|\b(?:freshmen|sophomores|juniors|seniors)\b", re.I
)
GRADUATE_ONLY = re.compile(
    r"\b(?:graduate students? only|only graduate students?|"
    r"must be (?:a )?(?:graduate|master['’]s|ph\.?d\.?) student|"
    r"(?:a )?(?:master['’]s|ph\.?d\.?) (?:degree |students? )?required|"
    r"must be (?:currently )?(?:enrolled in|pursuing) (?:a )?(?:graduate|master['’]s|ph\.?d\.?)\b)", re.I
)
DEGREE_COMPLETION_REQUIRED = re.compile(
    r"\b(?:must have|and(?: have)?) (?:already )?(?:graduated|completed (?:a|your) degree)\b", re.I
)
GRADUATION_WINDOW = re.compile(
    r"\b(?:graduat\w*|return(?:ing)? to school)\b[^.!?\n]{0,100}\b20\d{2}\b", re.I
)
OTHER_DATE = re.compile(r"\b(?:graduat\w*|return(?:ing)? to school|application deadline|applications (?:open|close))\b", re.I)

# Normalize common technical terms without claiming every variant is on a resume.
ALIASES = {
    "pcb": [r"\bpcbs?\b", r"printed circuit boards?", r"\bpcbas?\b"],
    "circuit design": [r"circuit design", r"schematic", r"circuit board"],
    "embedded": [r"embedded", r"firmware"],
    "microcontroller": [r"microcontrollers?", r"\bmcu\b", r"\besp32\b", r"\bstm32\b"],
    "satellite": [r"satellites", r"satellite", r"spacecraft", r"cubesat"],
    "avionics": [r"avionics"],
    "electronics": [r"electronic(s)?", r"electrical systems"],
    "powertrain": [r"powertrain", r"electric vehicle", r"motor control"],
    "can bus": [r"\bcan[- ]?bus\b", r"\bcan protocol\b", r"\bcan network\b"],
    "i2c": [r"\bi2c\b", r"\bi²c\b"],
    "python": [r"\bpython\b"],
    "c programming": [r"\bc programming\b", r"embedded c\b", r"\bc/c\+\+\b"],
    "hardware testing": [r"hardware test", r"test bench", r"prototyp", r"validation", r"oscilloscope"],
    "electrical engineering": [r"electrical engineer", r"electrical design", r"electrical systems"],
    "multidisciplinary": [r"cross.functional", r"multidisciplinary", r"interdisciplinary"],
}
LOCATION_POINTS = {"georgia": 20, "southeast": 13, "nationwide": 5, "remote": 5, "unknown": 0,
                   "international": 0, "preferred": 18, "exception": 7, "hub": 4}


def has_phrase(text, phrase):
    patterns = ALIASES.get(phrase, [rf"\b{re.escape(phrase)}\b"])
    return any(re.search(p, text, flags=re.I) for p in patterns)


def posting_terms(text):
    return {((season or reverse_season).lower(), year or reverse_year)
            for season, year, reverse_year, reverse_season in TERM_PATTERN.findall(text)}


def degree_fit(clauses, profile):
    majors = [profile["degree"], *profile.get("related_degrees", [])]
    if any(DEGREE_COMPLETION_REQUIRED.search(clause) for clause in clauses):
        return False
    has_undergraduate_level = any(
        UNDERGRADUATE.search(clause) and ENROLLMENT.search(clause) for clause in clauses
    )
    stated_fields = False
    for clause in clauses:
        field_intro = FIELD_INTRO.search(clause)
        if field_intro and ENROLLMENT.search(clause) and (
            UNDERGRADUATE.search(clause) or not GRADUATE_LEVEL.search(clause)
        ):
            fields = clause[field_intro.end():]
            stated_fields = True
            if any(re.search(rf"\b{re.escape(major)}\b", fields, re.I) for major in majors):
                if has_undergraduate_level:
                    return True
                return None
    if stated_fields or any(GRADUATE_LEVEL.search(clause) and ENROLLMENT.search(clause) for clause in clauses):
        return False
    return None


def compatible_class(clauses, class_year):
    """Return whether the class is accepted and whether the posting says so explicitly."""
    class_index = CLASS_YEARS.index(class_year)
    explicitly_accepted = False
    for clause in clauses:
        if not ACADEMIC_CLASS.search(clause):
            continue
        if re.search(rf"\b(?:excluding|excludes|no|not open to) {class_year}s?\b", clause, re.I):
            return False, False
        # Job titles such as "junior engineer" describe the role, not a class year.
        clause = re.sub(r"\b(?:junior|senior)\s+(?:(?:\w+ )?engineers?|staff|team|leadership)\b",
                        "", clause, flags=re.I)
        years = {match.lower().rstrip("s").replace("freshmen", "freshman")
                 for match in CLASS_YEAR.findall(clause)}
        if not years:
            continue
        if re.search(r"\b(?:at least|or (?:later|higher|above)|and (?:up|above)|minimum)\b", clause, re.I):
            years.update(CLASS_YEARS[min(CLASS_YEARS.index(year) for year in years):])
        if class_year not in years:
            # A rising senior is usually in junior year when applying.
            if class_year == "junior" and re.search(r"\brising seniors?\b", clause, re.I):
                continue
            if not re.search(r"\b(?:preferred|preference|ideally)\b", clause, re.I):
                return False, False
        else:
            explicitly_accepted = True
    return True, explicitly_accepted


def qualification_clauses(description):
    return re.split(r"\n+|(?<=\w{3}\.)\s+|(?<=[!?])\s+", description)


def _term_evidence(clauses):
    described = set().union(*(posting_terms(clause) for clause in clauses if not OTHER_DATE.search(clause)))
    for clause in clauses:
        if not OTHER_DATE.search(clause):
            described.update(("summer", match) for match in SUMMER_START.findall(clause))
    return described


def is_general_software_role(title, description):
    # Explicit software titles are excluded across specialties, including embedded and flight software.
    if EXPLICIT_SOFTWARE_TITLE.search(title):
        return True
    if HARDWARE_SOFTWARE_TITLE.search(title):
        return False
    software_role = SOFTWARE_TITLE.search(title) or (
        not TECHNICAL.search(title) and GENERAL_SOFTWARE_DUTY.search(description)
    )
    return bool(software_role and not HARDWARE_SOFTWARE_DUTY.search(description))


def eligible(job, profile):
    title = job.title
    filter_software = profile.get("exclude_general_software", False)
    if filter_software and is_general_software_role(title, job.description):
        return False
    alternate = profile.get("allow_alternate_student_titles", False)
    if NON_ENGINEERING.search(title) or GRADUATE_TITLE.search(title):
        return False
    student = INTERNSHIP_PATTERN.search(title) or alternate and (
        ALTERNATE_ENTRY.search(title) or INTERNSHIP_PATTERN.search(job.employment_type)
        or re.search(r"\bearly careers?\b", title, re.I) and INTERNSHIP_PATTERN.search(job.description)
    )
    if not student:
        return False
    target = (profile["target_season"].lower(), str(profile["target_year"]))
    title_terms = posting_terms(title)
    if title_terms and target not in title_terms:
        return False
    title_seasons = re.findall(r"\b(?:fall|autumn|winter|spring|summer)\b", title.lower())
    if title_seasons and target[0] not in title_seasons:
        return False
    clauses = qualification_clauses(job.description)
    if target not in title_terms:
        title_years = re.findall(r"\b20\d{2}\b", title)
        if title_years and target[1] not in title_years:
            return False
        described = _term_evidence(clauses)
        if target not in described and (described or not profile.get("allow_uncertain_term", False)):
            return False
    location = location_match(job, profile)
    if not location:
        return False
    class_ok, _ = compatible_class(clauses, profile["class_year"])
    degree = degree_fit(clauses, profile)
    specific = (filter_software and SOFTWARE_TITLE.search(title) or TECHNICAL.search(title)
                or any(has_phrase(title, term) for term in profile.get("search_keywords", ())))
    technical_body = TECHNICAL.search(job.description)
    if alternate and re.search(r"\bsoftware(?: engineering| engineer| development)?\b", title, re.I) and not specific and not technical_body:
        return False
    role_match = specific or ROLE_PATTERN.search(title) or alternate and technical_body
    if not role_match and not (degree is True and (location[0] == "exception" or profile.get("allow_relevant_description", False))):
        return False
    return (class_ok and not any(GRADUATE_ONLY.search(clause) and not UNDERGRADUATE.search(clause)
                                 for clause in clauses)
            and (degree is True or degree is None and profile.get("allow_uncertain_degree", False)))


def score(job, profile):
    title = job.title.lower()
    text = (job.title + "\n" + job.description).lower()
    total = 31   # matching role, term, and degree already checked by eligible()
    target = f'{profile["target_season"].title()} {profile["target_year"]}'
    clauses = qualification_clauses(job.description)
    term_key = (profile["target_season"].lower(), str(profile["target_year"]))
    reasons = []
    flags = []
    if term_key in posting_terms(job.title) or term_key in _term_evidence(clauses):
        reasons.append(f"{target} internship")
    else:
        total -= 8
        flags.append(f"Confirm the posting is for {target}")
    if degree_fit(clauses, profile) is True:
        reasons.append("Accepts an undergraduate degree in a matching field")
    else:
        total -= 8
        flags.append("Confirm the degree level and eligible majors")
    _, explicit_class = compatible_class(clauses, profile["class_year"])
    if explicit_class:
        total += 5
        reasons.append(f'Posting accepts {profile["class_year"]}-year students')
    else:
        flags.append(f'Confirm {profile["class_year"]}-year eligibility')
    if GRADUATION_WINDOW.search(job.description):
        flags.append("Check the graduation or return-to-school dates")
    if re.search(r"electrical|electronics|avionics|hardware|embedded", title):
        total += 12
        reasons.append("Relevant engineering specialty in title")
    matched = [(skill, int(weight)) for skill, weight in profile.get("skills", {}).items() if has_phrase(text, skill)]
    matched.sort(key=lambda x: -x[1])
    total += min(27, sum(w for _, w in matched))
    if matched:
        reasons.append("Skills mentioned: " + ", ".join(s for s, _ in matched[:5]))
    interests = [(term, int(weight)) for term, weight in profile.get("interests", {}).items() if has_phrase(text, term)]
    interests.sort(key=lambda x: -x[1])
    total += min(18, sum(w for _, w in interests))
    if interests:
        reasons.append("Focus areas: " + ", ".join(s for s, _ in interests[:3]))
    location = location_match(job, profile)
    if location:
        tier, reason = location
        total += LOCATION_POINTS[tier]
        reasons.append(reason)
        if tier == "unknown":
            flags.append("Confirm where the internship can be worked")
    mode = workplace(job)
    if mode == "hybrid":
        reasons.append("Hybrid work arrangement")
    if mode == "remote":
        flags.append("Confirm remote work location restrictions")
    if re.search(r"\b(u\.s\. persons?|us persons?|security clearance|citizenship|export.controlled|itar)\b", text):
        flags.append("Check citizenship/export-control/security eligibility yourself")
    return Result(score=max(0, min(100, total)), reasons=tuple(reasons), flags=tuple(flags))
