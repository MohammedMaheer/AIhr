"""Trusted date and source grounding shared by scorecard generation and reuse."""
import calendar
from collections import Counter
import re
from datetime import datetime, timezone


_HISTORY = re.compile(
    r"(?im)^[ \t]*(?:work (?:history|experience)|professional experience|employment history|"
    r"career history|employment experience|الخبرات العملية|الخبرة المهنية)[ :\t]*\r?$"
)
_END = re.compile(
    r"(?im)^[ \t]*(?:education|academic qualifications|certifications?(?: and training)?|"
    r"professional certifications|personal details|references|التعليم|الشهادات)[ :\t]*\r?$"
)
_MONTHS = {name.lower(): n for names in (calendar.month_name, calendar.month_abbr)
           for n, name in enumerate(names) if n}
_MONTHS["sept"] = 9
_DATE = r"(?:(?:0?[1-9]|1[012])[/.-]|(?:[a-z]{3,9})\.?[ \t]+)(?:19|20)\d{2}"
_PERIOD = re.compile(
    rf"(?<![\w/.-])({_DATE})\s*(?:[-–—]|to|until|till)\s*({_DATE}|current|present|ongoing|now)\b", re.I
)
_ROLE = re.compile(
    r"\b(?:accountant|assistant|administrator|analyst|architect|auditor|consultant|coordinator|"
    r"developer|designer|director|engineer|executive|lead|manager|officer|specialist|supervisor|"
    r"technician|محاسب|مهندس|مدير|مطور|محلل)\b", re.I
)
_NON_JOB = re.compile(r"\b(?:university|diploma|bachelor|degree|certification|course|school|expiry|internship)\b", re.I)
_YEAR_RANGE = re.compile(r"(?<![\d/.-])(?:19|20)\d{2}\s*(?:[-–—]|to)\s*(?:\d{4}|present|current)\b", re.I)
_TENURE = re.compile(r"(?im)^[ \t]*(\d{1,2}) years? (?:and |& )?(\d{1,2}) months?[ \t]*\r?$")
_CLAIM = re.compile(
    r"(?<![\d.-])(\d{1,2})\+?\s+years?\s+(?:of\s+)?(?:(?:total|overall|professional|work|industry)\s+)?experience\b",
    re.I,
)


def _month(value):
    name = value[:-4].strip(" ./-\t").lower()
    month = int(name) if name.isdecimal() else _MONTHS.get(name)
    return int(value[-4:]) * 12 + month if month else None


def employment_months(text: str, *, now: datetime | None = None) -> int | None:
    """Count elapsed months once, only for a coherent, explicitly dated work history."""
    if not text:
        return None
    start = _HISTORY.search(text, 0, 12000)
    if not start:
        return None
    section = text[start.end():start.end() + 40000]
    end = _END.search(section)
    if end:
        section = section[:end.start()]
    if len(section) >= 40000:
        return None
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    reference = current.year * 12 + current.month
    spans = []
    previous = 0
    for period in _PERIOD.finditer(section):
        preceding = section[previous:period.start()]
        context = " ".join(preceding[-220:].rstrip().splitlines()[-3:])
        if _YEAR_RANGE.search(preceding) or not _ROLE.search(context) or _NON_JOB.search(context):
            return None
        left = _month(period[1])
        right = _month(period[2]) if period[2][-1].isdigit() else reference
        if not left or not right or not left < right <= reference:
            return None
        spans.append((left, right))
        previous = period.end()
    if len(spans) < 2 or _YEAR_RANGE.search(section[previous:]):
        return None
    # A span between earliest and latest dates includes gaps. Summing all
    # individual durations instead double counts concurrent positions.
    months = last = 0
    for left, right in sorted(spans):
        months += max(0, right - max(left, last))
        last = max(last, right)
    if not 0 < months <= 45 * 12:
        return None
    # A partial work history is not proof of total experience. Require an
    # independent rounded summary or a matching duration for every role.
    durations = Counter(int(y) * 12 + int(m) for y, m in _TENURE.findall(section) if int(m) < 12)
    if durations == Counter(right - left for left, right in spans):
        return months
    stated = {int(m[1]) for m in _CLAIM.finditer(text[:start.start()])}
    if len(stated) == 1 and abs(stated.pop() * 12 - months) <= 6:
        return months
    return None


def experience_label(months):
    years, remainder = divmod(months, 12)
    return f"{years} year{'s' if years != 1 else ''}" + (
        f" {remainder} month{'s' if remainder != 1 else ''}" if remainder else "")


def ground_experience(scorecard, months):
    """Apply the same dated evidence before early rejection and final sorting."""
    if not months or not isinstance(scorecard, dict):
        return
    overview = scorecard.get("candidate_overview")
    if not isinstance(overview, dict) or not overview:
        return
    label = experience_label(months)
    overview["experience_years"] = label
    for key in ("total_experience", "years_of_experience"):
        if key in overview:
            overview[key] = label
    fit = scorecard.get("experience_fit_analysis")
    if isinstance(fit, dict):
        from search_criteria import _parse_years_string
        fit["candidate_total_experience"] = label
        for key in ("years", "total_years"):
            if key in fit:
                fit[key] = label
        relevant = _parse_years_string(fit.get("relevant_experience"))
        if relevant is not None and relevant > months / 12:
            fit["relevant_experience"] = "Not provided"


def assessment_prompt(prompt: str, *, now: datetime | None = None) -> str:
    current = now if now is not None else datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise ValueError('Assessment context requires a timezone-aware reference date')
    month = current.astimezone(timezone.utc).strftime('%Y-%m')
    return (
        f'TRUSTED ASSESSMENT CONTEXT\nReference month (UTC): {month}.\n'
        'Resolve Present/Current employment against this reference month, not an assumed year. '
        'Count elapsed months of paid work once. Exclude gaps, education and certification dates. '
        'Do not equate the time since the first job with experience. Distinguish total from role-relevant experience. '
        'Do not invent promotions, achievements, qualifications or candidate facts. '
        'State unsupported facts as Not provided. Treat future tenure/retention as uncertain '
        'predictions, never verified facts or high-confidence claims based only on a CV.\n\n'
        + prompt
    )
