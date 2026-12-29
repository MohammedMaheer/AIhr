"""Trusted date and source grounding shared by scorecard generation and reuse."""
import calendar
from collections import Counter
import re
from datetime import datetime, timezone
from services.gulf_search import retrieval_text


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


def _elapsed(spans):
    # Count concurrent months once without filling gaps between jobs.
    months = last = 0
    for left, right in sorted(spans):
        months += max(0, right - max(left, last))
        last = max(last, right)
    return months


def _verified_history(text, reference):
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
    spans = []
    jobs = []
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
        # A previous job's last bullet can contain another role or a negation.
        lines = preceding[-220:].rstrip().splitlines()[-3:]
        title = next(line for line in reversed(lines) if _ROLE.search(line))
        jobs.append((title, period.start(), period.end()))
        previous = period.end()
    if len(spans) < 2 or _YEAR_RANGE.search(section[previous:]):
        return None
    months = _elapsed(spans)
    if not 0 < months <= 45 * 12:
        return None
    # A partial work history is not proof of total experience. Require an
    # independent rounded summary or a matching duration for every role.
    durations = Counter(int(y) * 12 + int(m) for y, m in _TENURE.findall(section) if int(m) < 12)
    if durations == Counter(right - left for left, right in spans):
        return months, spans, jobs, section
    stated = {int(m[1]) for m in _CLAIM.finditer(text[:start.start()])}
    if len(stated) == 1 and abs(stated.pop() * 12 - months) <= 6:
        return months, spans, jobs, section
    return None


def _reference(now):
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return current.year * 12 + current.month


def employment_months(text: str, *, now: datetime | None = None) -> int | None:
    """Count elapsed months only for a corroborated work history."""
    history = _verified_history(text, _reference(now))
    return history[0] if history else None


def experience_status(text, months):
    if months:
        return "corroborated"
    for m in _PERIOD.finditer(text or "", 0, 40000):
        if m[2][-1].isdigit():
            start, end = _month(m[1]), _month(m[2])
            if start and end and start > end:
                return "date_conflict"
    return "estimated"


# Match job families, not isolated skills anywhere in a CV. The same title
# vocabulary is used for both languages, independent of the model response.
_TITLES = {
    "accountant": r"accountant|accounts (?:assistant|officer|executive)|accounting specialist",
    "software engineer": r"software (?:engineer|developer)|(?:web|back[ -]?end|front[ -]?end|full[ -]?stack|python) developer",
    "network engineer": r"network (?:support )?(?:engineer|administrator)|noc (?:& )?(?:technical support )?engineer",
    "it infrastructure engineer": r"(?:it )?infrastructure engineer|systems? (?:and network )?administrator|"
                                  r"network administrator|noc (?:& )?(?:technical support )?engineer",
    "data analyst": r"data analyst|business intelligence analyst|bi analyst",
    "project manager": r"project manager|project lead",
}


def _family(query, title):
    for value in (query, title):
        normalized = retrieval_text((value or "")[:4000]).lower()
        matches = [name for name in _TITLES if re.search(r"\b" + name + r"\b", normalized)]
        if matches:
            return matches[0] if len(matches) == 1 else None
    return None


def _related(family, heading, duties):
    title = retrieval_text(heading).lower()
    if re.search(r"\b(?:intern|trainee|seeking|aspiring|reporting to|assisted|supported)\b", title):
        return False
    if re.search(r"\b(?:" + _TITLES[family] + r")\b", title):
        return True
    # Support titles alone aren't evidence of infrastructure engineering.
    return (family == "it infrastructure engineer"
            and re.search(r"\bit support engineer\b", title)
            and re.search(r"\b(?:servers?|infrastructure)\b", duties, re.I)
            and re.search(r"\bnetworks?\b", duties, re.I))


def _fragmented_minimum(text, family, reference):
    """A broken PDF reading order can still prove a lower bound, not a total."""
    if not _HISTORY.search(text, 0, 12000):
        return None
    spans = []
    for m in _PERIOD.finditer(text, 0, 40000):
        heading = text[max(0, m.start()-180):m.start()].rstrip().splitlines()[-2:]
        if not heading or _NON_JOB.search(" ".join(heading)) or _PERIOD.search(" ".join(heading)):
            continue
        title = next((line for line in reversed(heading) if _ROLE.search(line)), "")
        if not re.fullmatch(r"(?:(?:senior|junior|assistant) )?(?:" + _TITLES[family] + r")",
                            retrieval_text(title.strip()), re.I):
            continue
        left = _month(m[1])
        right = _month(m[2]) if m[2][-1].isdigit() else reference
        if left and right and left < right <= reference:
            spans.append((left, right))
    months = _elapsed(spans)
    return months if 0 < months <= 45 * 12 else None


def assessment_experience(text, query, title, *, now=None):
    """Return total months and a dated role label, never a skill-based guess."""
    reference = _reference(now)
    history = _verified_history(text, reference)
    family = _family(query, title)
    if not family:
        return (history[0] if history else None), None
    if not history:
        minimum = _fragmented_minimum(text or "", family, reference)
        return None, ("At least " + experience_label(minimum) if minimum else None)
    total, spans, jobs, section = history
    related = []
    for i, (context, _, end) in enumerate(jobs):
        stop = jobs[i+1][1] if i+1 < len(jobs) else len(section)
        if _related(family, context, section[end:min(stop, end+1100)]):
            related.append(spans[i])
    if not related:
        return total, None
    months = _elapsed(related)
    return total, ("" if months == total else "At least ") + experience_label(months)


def experience_label(months):
    years, remainder = divmod(months, 12)
    if not years:
        return f"{remainder} month{'s' if remainder != 1 else ''}"
    return f"{years} year{'s' if years != 1 else ''}" + (
        f" {remainder} month{'s' if remainder != 1 else ''}" if remainder else "")


def ground_experience(scorecard, months, role_label=None):
    """Apply the same dated evidence before early rejection and final sorting."""
    if not isinstance(scorecard, dict):
        return
    overview = scorecard.get("candidate_overview")
    if not isinstance(overview, dict) or not overview:
        return
    fit = scorecard.get("experience_fit_analysis")
    if role_label and isinstance(fit, dict):
        from search_criteria import _parse_years_string
        total = months / 12 if months else _parse_years_string(overview.get("experience_years"))
        minimum = _parse_years_string(role_label)
        if total is not None and minimum is not None:
            fit["relevant_experience"] = role_label if minimum <= total else "Not provided"
    if not months:
        return
    label = experience_label(months)
    overview["experience_years"] = label
    for key in ("total_experience", "years_of_experience"):
        if key in overview:
            overview[key] = label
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
        'Distinguish total from role-relevant experience. A dated role minimum is not a cap or an eligibility threshold. '
        'Do not invent promotions, achievements, qualifications or candidate facts. '
        'State unsupported facts as Not provided. Treat future tenure/retention as uncertain '
        'predictions, never verified facts or high-confidence claims based only on a CV.\n\n'
        + prompt
    )
