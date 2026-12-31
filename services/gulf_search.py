"""Bounded bilingual search vocabulary. Never translate CVs or free-form job descriptions."""
import re
import unicodedata

_ARABIC = re.compile(r"[\u0600-\u06ff\ufb50-\ufdff\ufe70-\ufeff]")
_MARKS = re.compile(r"[\u0640\u064b-\u065f\u0670\u200e\u200f]")
_FOLD = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹أإآٱ،؛٫", "01234567890123456789اااا,;.")


def fold(value):
    # Unvocalized عمان can also mean Amman. Only disambiguate explicit forms.
    value = re.sub(r'(?<!سلطنة )عُمان', 'سلطنة عمان', value).replace("عمّان", "Amman")
    return _MARKS.sub("", unicodedata.normalize("NFKC", value)).translate(_FOLD)


def _vocabulary(entries, *, prefixes=""):
    words = {fold(alias): english for english, aliases in entries.items() for alias in aliases.split("|")}
    pattern = re.compile(r"(?<!\w)(" + prefixes + ")(" +
                         "|".join(map(re.escape, sorted(words, key=len, reverse=True))) + r")(?!\w)")

    def replace(match):
        return {"و": " and ", "ب": " in "}.get(match[1], "") + words[match[2]]
    return lambda text: pattern.sub(replace, text)


_PLACES = {
    "UAE": "الإمارات العربية المتحدة|الإمارات", "Dubai": "دبي", "Abu Dhabi": "أبوظبي|أبو ظبي",
    "Sharjah": "الشارقة", "Ajman": "عجمان", "Fujairah": "الفجيرة",
    "Ras Al Khaimah": "رأس الخيمة", "Umm Al Quwain": "أم القيوين", "Al Ain": "العين",
    "KSA": "المملكة العربية السعودية|السعودية", "Riyadh": "الرياض", "Jeddah": "جدة|جده",
    "Dammam": "الدمام", "Khobar": "الخبر", "Mecca": "مكة المكرمة|مكة",
    "Medina": "المدينة المنورة", "Tabuk": "تبوك", "Abha": "أبها",
    "Qatar": "قطر", "Doha": "الدوحة", "Al Rayyan": "الريان",
    "Bahrain": "البحرين", "Manama": "المنامة", "Riffa": "الرفاع",
    "Kuwait": "الكويت", "Kuwait City": "مدينة الكويت", "Hawalli": "حولي",
    "Muscat": "مسقط", "Oman": "سلطنة عمان", "Salalah": "صلالة", "Sohar": "صحار",
}
_places = _vocabulary(_PLACES, prefixes="ب?")
_IN_PLACE = re.compile(r"\bفي\s+(?=(?:" + "|".join(_PLACES) + r")\b)", re.I)

_SKILLS = {
    "Python": "بايثون", "Java": "جافا", "JavaScript": "جافا سكريبت|جافاسكريبت|جافا سكربت",
    "React": "رياكت", "Excel": "إكسل|إكسيل", "SQL": "إس كيو إل",
    "Windows": "ويندوز", "Cisco": "سيسكو", "Linux": "لينكس", "CCNA": "سي سي إن إيه",
    "data analysis": "تحليل البيانات", "machine learning": "تعلم الآلة|التعلم الآلي",
    "cybersecurity": "الأمن السيبراني", "network security": "أمن الشبكات",
    "project management": "إدارة المشاريع|إدارة المشروعات", "accounting": "المحاسبة",
    "financial reporting": "التقارير المالية", "payroll": "الرواتب|إدارة الرواتب",
    "VAT": "ضريبة القيمة المضافة", "procurement": "المشتريات",
    "customer service": "خدمة العملاء", "digital marketing": "التسويق الرقمي",
    "sales": "المبيعات", "recruitment": "التوظيف", "logistics": "الخدمات اللوجستية",
}
_skills = _vocabulary(_SKILLS, prefixes="و?")

_languages = _vocabulary({
    "Arabic": "العربية|عربي|العربيه|اللغة العربية", "English": "الإنجليزية|الانجليزيه|الإنكليزية|انجليزي|اللغة الإنجليزية",
    "Hindi": "الهندية", "Urdu": "الأردية|الأوردو", "French": "الفرنسية",
}, prefixes="و?")

_ROLES = {
    "software engineer": "مهندس برمجيات|مهندسة برمجيات", "accountant": "محاسب|محاسبة",
    "developer": "مطور|مطورة", "data analyst": "محلل بيانات|محللة بيانات",
    "project manager": "مدير مشروع|مدير مشاريع", "sales manager": "مدير مبيعات",
    "sales executive": "مندوب مبيعات", "civil engineer": "مهندس مدني",
    "cybersecurity engineer": "مهندس أمن سيبراني", "network engineer": "مهندس شبكات",
    "IT infrastructure engineer": "مهندس بنية تحتية لتقنية المعلومات|مهندس البنية التحتية لتقنية المعلومات",
}
_roles = _vocabulary(_ROLES)

_UNCERTAIN = re.compile(r"\b(?:غير|لم|لا|ليس|بدون|مفترض|متوقع|مستنتج|يتعلم|ينوي)\b")
_NON_CURRENT = re.compile(r"(?:الانتقال|للانتقال|السفر|سابقا|سابق|المفضل|المرغوب|الجنسية|العملاء|مشروع|مستعد)")
_TRAVEL_TARGET = re.compile(
    r"(?:الانتقال|للانتقال|السفر|للسفر|العملاء|(?<!مدير )مشاريع|(?<!مدير )مشروع)\s+(?:الى|في|ل)\s*"
    r"[A-Z][a-zA-Z]*(?: [A-Z][a-zA-Z]*){0,2}"
)
_YEAR = r"(?:سنوات|سنين|سنة|سنه|اعوام|عاما?)"
_NUMBER = r"\d{1,2}(?:\.\d+)?"
_WORDS = "صفر واحد اثنان ثلاث اربع خمس ست سبع ثمان تسع عشر".split()


def _duration(text):
    text = re.sub(r"\b(?:سنتين|سنتان|عامين|عامان)\b", "2 years", text)
    text = re.sub(r"\b(" + "|".join(_WORDS) + r")(?=\s+" + _YEAR + r"\b)",
                  lambda m: str(_WORDS.index(m[1])), text)
    text = re.sub(r"(?<=\d)\s*(?:الى|حتي|حتى)\s*(?=\d)", "-", text)
    text = re.sub(r"(?<=\d)\s*\+?\s*" + _YEAR + r"\b", " years", text)
    return re.sub(r"(?<=years)\s+(?:و\s*)?(\d{1,2})\s*(?:اشهر|شهور|شهر)\b", r" \1 months", text)


def _connectors(text):
    text = re.sub(r"(?<!\w)و\s*(?=[a-zA-Z(])", " and ", text)
    return re.sub(r"\bاو\b", "or", text)


def search_text(text, *, retrieval=False):
    """Feed the existing criteria parser, keeping English-only inputs byte-identical."""
    if not text or not _ARABIC.search(text):
        return text
    value = fold(text)
    value = re.sub(r"\b(?:العمر|عمره|عمرها)\s*:?\s*\d+\s*" + _YEAR + r"\b", "", value)
    value = _duration(value)
    value = re.sub(r"(\d+(?:\.\d+)?) years\s+الى\s+(?=\d)", r"\1-", value)
    value = re.sub(r"\b(?:و?لا (?:[يت]زيد عن|[يت]تجاوز)|بحد اقصى|حتى)\s+(?=\d)", "up to ", value)
    value = re.sub(r"\bاقل من\s+(?=\d)", "less than ", value)
    value = re.sub(r"\bاكثر من\s+(?=\d)", "more than ", value)
    value = re.sub(r"(\d+(?:\.\d+)? years)\s+(?:كحد اقصى|على الاكثر)", r"up to \1", value)
    value = re.sub(r"\bبين\s+(\d+)\s+و\s*(\d+ years)", r"\1-\2", value)
    value = re.sub(r"\b(?:و?لدي[هك]|ولديها|و?ب?خبرة|الخبرة)\b\s*:?", "; experience ", value)
    value = re.sub(r"\bبطلاقة\b", "", value)
    value = _languages(_places(value))
    value = re.sub(r"\bو?(?:يجيد|يتقن|اجادة)\s+(?=(?:Arabic|English|French|Hindi|Urdu)\b)",
                   "; languages: ", value, flags=re.I)
    value = re.sub(r"\b(?:و?يتحدث|اللغات(?: المطلوبة)?)\b\s*:?\s*", "; languages: ", value)
    value = re.sub(r"\bو?(?:يجيد|يتقن|اجادة)\s+", "; required skills: ", value)
    value = re.sub(r"\b(?:المهارات المطلوبة|مهارات مطلوبة|المهارات الاساسية)\s*:?\s*", "; required skills: ", value)
    value = re.sub(r"\b(?:و?مقيم(?:ة)? في|الموقع الحالي|مكان الاقامة|الموقع)\s*:?\s*", "; based in ", value)
    if not retrieval:
        value = _TRAVEL_TARGET.sub(" ", value)
    value = _IN_PLACE.sub("; in ", value)
    value = re.sub(r"\b(?:يفضل|اختياري|ميزة اضافية)\b", "preferred", value)
    value = _connectors(_skills(value))
    value = re.sub(r"\b(experience|years)\s+في\s+(?=[a-zA-Z])", r"\1; required skills: ", value)
    return re.sub(r"[ \t]+", " ", value).strip()


def retrieval_text(text):
    if not text or not _ARABIC.search(text):
        return text
    # Clause separators protect the parser but distort sentence embeddings.
    # Use natural phrasing for retrieval only; never change the strict criteria.
    value = search_text(_roles(fold(text)), retrieval=True)
    value = re.sub(r"\b(?:لا [يت]قل عن|بحد ادنى)\s+(?=\d+(?:\.\d+)? years\b)", "at least ", value)
    value = re.sub(r" ?; in ", " in ", value)
    value = re.sub(r"(?:مع\s+)?(?:;\s*experience\s*)+(?:من\s+)?"
                   r"((?:(?:at least|more than|less than|up to)\s+)?\d+(?:\.\d+)?(?:-\d+(?:\.\d+)?)? years)\b",
                   r"with \1 of experience", value)
    value = re.sub(r"[,.;]? ?; (required skills|languages):", r". \1:", value)
    return value.removeprefix(". ").strip()


_BRIEF = re.compile(
    r"(?P<role>[a-z ]{2,64}) in (?P<place>[a-z ]{2,30}) with "
    r"(?P<duration>(?:(?:at least|more than|less than|up to) )?\d{1,2}(?:-\d{1,2})?) years of experience"
    r"(?:\. required skills: (?P<skills>[a-z ,]{1,180}?))?\.?", re.I | re.ASCII
)
_BRIEF_CASE = {key.lower(): key for key in (*_PLACES, *_ROLES, *_SKILLS)}


def canonical_brief(query, title):
    """Return one lossless scoring brief for a narrow, fully recognized grammar.

    Retrieval normalization alone is lossy (e.g. it removes age and fluency).
    Never share an assessment based only on inferred criteria or an embedding.
    """
    if not query or len(query) > 600 or (title and len(title) > 100):
        return None
    if re.search(r"العمر|عمره|بطلاقة", fold(query)):
        return None
    m = _BRIEF.fullmatch(retrieval_text(query.strip()))
    if not m:
        return None
    role = _BRIEF_CASE.get(m["role"].lower())
    place = _BRIEF_CASE.get(m["place"].lower())
    if role not in _ROLES or place not in _PLACES:
        return None
    given = _roles(fold((title or "").strip())).lower()
    if given not in ("", "position", role.lower(), f"{role} in {place}".lower()):
        return None
    skills = []
    if m["skills"]:
        for raw in re.split(r", *| and ", m["skills"].lower()):
            skill = _BRIEF_CASE.get(raw)
            if skill not in _SKILLS:
                return None
            skills.append(skill)
    role = role[0].upper() + role[1:]
    brief = f"{role} in {place} with {m['duration'].lower()} years of experience."
    if skills:
        brief += " Required skills: " + " and ".join(skills) + "."
    return brief, role


def location(value):
    if not _ARABIC.search(value):
        return value
    primary = _NON_CURRENT.split(fold(value), maxsplit=1)[0]
    if _UNCERTAIN.search(primary):
        return ""
    return _places(primary)


def experience(value):
    if not _ARABIC.search(value):
        return value
    value = fold(value)
    return "" if _UNCERTAIN.search(value) else _duration(value)


def evidence(value, *, languages=False):
    """Normalize only declared fields, never infer language proficiency from script."""
    if not _ARABIC.search(value):
        return [value]
    convert = _languages if languages else _skills
    parts = re.split(r"[,;/]|\band\b", _connectors(convert(fold(value))))
    return [part.strip() for part in parts if part.strip() and not _UNCERTAIN.search(part)]


def declared_fields(text):
    """Read labelled lines only. No fallback to project history or relocation targets."""
    if not text or text.isascii() or not _ARABIC.search(text, 0, 24000):
        return {}
    fields = {}
    for line in re.split(r"[\r\n|;؛]+", text[:24000]):
        if not _ARABIC.search(line) or not any(mark in line for mark in (":", "-", "خبر", "：")):
            continue
        line = fold(line.strip())[:500]
        match = re.match(r"(?:الموقع الحالي|مكان الاقامة(?: الحالي)?|الاقامة الحالية|العنوان الحالي|الموقع|current location|location)\s*[:\-]\s*(.+)", line, re.I)
        if match:
            place = location(match[1]).strip(" ,.")
            if place and re.match("[a-z]", place, re.I):
                fields.setdefault("location", place)
            continue
        match = re.match(r"(?:اجمالي |مجموع |عدد )?(?:سنوات )?(?:الخبرة|خبرة|الخبرات|experience)(?: المهنية| العملية)?\s*[:\-]?\s*(.+)", line, re.I)
        if match:
            years = re.match(rf"({_NUMBER} years(?: \d{{1,2}} months)?)\b", experience(match[1]))
            if years:
                fields.setdefault("experience", years[1])
            continue
        match = re.match(r"(اللغات|اللغات المتقنة|لغات|languages|المهارات|المهارات التقنية|مهارات|skills)\s*[:\-]\s*(.+)", line, re.I)
        if match:
            lang = match[1].lower() in {"اللغات", "اللغات المتقنة", "لغات", "languages"}
            fields.setdefault("languages" if lang else "skills", []).extend(evidence(match[2], languages=lang))
    return fields
