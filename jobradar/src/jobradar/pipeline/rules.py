"""Deterministic extraction. Every pattern used by scoring lives in this module."""

from __future__ import annotations

import re

from jobradar.config import Profile

# Roles above his level whatever the seniority: lead, manage, architect.
_ROLE_TITLE = re.compile(r"lead|architect|architekt|manager|head of|director|kierownik|główn|\bteamleiter\b|\bleiter\b|avdelningschef|osakonnajuht")  # główn: all gender forms
_SENIOR_TITLE = re.compile(r"senior|sr\.|principal|expert|staff engineer|starsz|ekspert")  # starsz: all gender forms
# "DevOps Engineer (Mid/Senior)", "Production Engineer (senior/mid)", "(regular/senior)": a mid
# level is offered too, so seniority alone does not exclude the job (2026-10-12).
_MID_OFFERED = re.compile(
    r"(?:mid|regular|middle|junior)\s*/\s*(?:senior|sr\.?)|(?:senior|sr\.?)\s*/\s*(?:mid|regular|middle|junior)"
)


class _TitleExcluded:
    """A lead / manager / architect title, or a senior one that offers no mid or junior level."""

    def search(self, text: str):
        role = _ROLE_TITLE.search(text)
        if role:
            return role
        return None if _MID_OFFERED.search(text) else _SENIOR_TITLE.search(text)


_TITLE_EXCLUDED = _TitleExcluded()
# Sources use this to skip senior offers before fetching their full text.
TITLE_EXCLUDED_PATTERN = _TITLE_EXCLUDED
_OFF_DOMAIN = re.compile(
    r"test automation|test engineer|\btester|qa |developer|programista|software engineer|data scientist|"
    r"sales|account manager|recruit|marketing|"
    # Customer service / call centre: phone and ticket work for customers, not IT infrastructure.
    r"customer service|customer care|call cent(?:er|re)|contact cent(?:er|re)|"
    r"obsług\w* klienta|telesales|telemarket"
)

# Web / full-stack development, the one developer track he wants (2026-10-12): the resume has
# Next.js / TypeScript / Node.js, PHP and Flask projects. Such titles are not off-domain.
_WEB = re.compile(
    r"full[ -]?stack|front[ -]?end|web (?:developer|engineer|programmer)|"
    r"(?:node(?:\.?js)?|react(?:\.?js)?|next\.?js|typescript|javascript|js|php|laravel|symfony|flask)\s+"
    r"(?:developer|engineer|programmer|programista)|"
    r"programista (?:web|php|javascript|front|full)"
)

# First match wins. D is listed before A, as required.
_FAMILIES: list[tuple[str, str, re.Pattern[str]]] = [
    ("D", "devops", re.compile(r"devops|cloud engineer|platform engineer|site reliability|\bsre\b|دوآپس|دواپس")),
    (
        "A",
        "linux_admin",
        re.compile(
            r"linux admin|(?<!embedded )linux engineer|linux specialist|system(?:s)? administrator|sysadmin|unix admin|"
            r"administrator system(?:ów|u)|administrator linux|"
            # Titles the patterns missed on 2026-10-12 (stage none, -30, never sent to the LLM).
            r"\bit administrator|administrator it\b|windows admin|administrator windows|"
            r"server administrator|infrastructure administrator|microsoft 365 admin|m365 admin|"
            # Local DE / NL / SE / EE / IR equivalents.
            r"systemadministrator|systeembeheerder|systemadministratör|süsteemiadministraator|"
            r"linux[- ]?tekniker|drifttekniker|systemtekniker|it[- ]?beheerder|"
            r"مدیر سرور|ادمین سرور|کارشناس لینوکس|مهندس لینوکس|ادمین لینوکس|مدیر سیستم|ادمین سیستم|کارشناس سیستم"
        ),
    ),
    ("A", "noc", re.compile(r"\bnoc\b|network operations|specjalista noc|کارشناس مانیتورینگ|مانیتورینگ|مرکز عملیات شبکه|اپراتور شبکه")),
    (
        "A",
        "infrastructure",
        re.compile(
            r"infrastructure (?:engineer|specialist)|monitoring engineer|observability|"
            r"administrator infrastruktury|ds\. infrastruktury|"
            # The resume title since 2026-10-07 is "Network & Systems Engineer".
            r"system(?:s)? engineer|inżynier system|systemingenjör|monitooringuinsener|"
            r"operations engineer|it operations|server operations|vmware|virtuali[sz]ation|openshift|"
            r"storage administrator|backup administrator|database administrator|\bdba\b|"
            r"کارشناس زیرساخت|مهندس زیرساخت|زیرساخت شبکه|مجازی[‌ ]?سازی|پایگاه داده"
        ),
    ),
    ("A", "automation", re.compile(r"it automation|python automation|automatyzacj|اتوماسیون|برنامه[‌ ]?نویس پایتون|پایتون")),
    (
        "A",
        "production_support",
        re.compile(
            r"production support|application support|l2 support|l3 support|second line|2nd line|3rd line|"
            r"wsparci\w* aplikacji|wsparci\w* produkcji|پشتیبان نرم[‌ ]?افزار|پشتیبانی نرم[‌ ]?افزار|استقرار نرم[‌ ]?افزار|کارشناس استقرار"
        ),
    ),
    (
        "A",
        "technical_support",
        re.compile(
            r"technical support|tech support|support engineer|cloud support|inżynier wsparcia|wsparci\w* techniczn|"
            r"پشتیبانی فنی|کارشناس پشتیبانی|کارشناس پشتیبان|پشتیبان سیستم|پشتیبان سایت|ادمین سایت"
        ),
    ),
    (
        "B",
        "network_admin",
        re.compile(
            r"network administrator|network engineer|administrator sieci|inżynier sieci|"
            r"network (?:technician|specialist|analyst)|"
            r"netzwerkadministrator|netwerkbeheerder|nätverkstekniker|nätverksingenjör|võrguadministraator|"
            r"کارشناس شبکه|مهندس شبکه|متخصص شبکه|تکنسین شبکه|نصاب شبکه|فنی شبکه|پسیو شبکه|پشتیبان شبکه|ادمین شبکه|مسئول شبکه"
        ),
    ),
    ("B", "soc", re.compile(r"soc analyst|security operations|analityk soc|\bg?soc l[123]|cyber defen[cs]e|مرکز عملیات امنیت")),
    (
        "B",
        "security",
        # Network security is a focus of the resume since 2026-10-07.
        re.compile(
            r"network security|cyber ?security|penetration test|pentest|"
            r"(?:it |information |infrastructure )?security (?:engineer|analyst|specialist|administrator)|"
            r"bezpieczeństw\w* (?:it|sieci|informacji)|امنیت اطلاعات|امنیت سایبری|امنیت شبکه|کارشناس امنیت|مهندس امنیت|تست نفوذ|پنتست"
        ),
    ),
    (
        "B",
        "datacenter",
        re.compile(r"data ?cent(?:er|re) (?:technician|engineer|specialist|operations)|datacenter|server room|technik centrum danych|مرکز داده|دیتاسنتر|اتاق سرور"),
    ),
    (
        "C",
        "iot",
        # Searched since 2026-10-12 (Raspberry Pi / Arduino projects in the resume). Firmware and
        # embedded software developers are off-domain already ("developer", "software engineer").
        re.compile(
            r"\biot\b|internet of things|embedded linux|embedded systems? (?:engineer|technician|specialist|administrator)|"
            r"raspberry pi|arduino|اینترنت اشیا|سخت[‌ ]?افزار"
        ),
    ),
    (
        "C",
        "it_support",
        re.compile(
            r"it support|service ?desk|help ?desk|desktop support|wsparcie it|specjalista it|"
            r"1st line|first line|\bl1\b|\bit specialist|on-?site (?:it )?support|onsite it|it on-?site|"
            r"it technician|technik it|informatyk|it[- ]?techniker|it[- ]?tekniker|it[- ]?tugi|"
            r"کارشناس فناوری اطلاعات|مهندس فناوری اطلاعات|مهندس کامپیوتر|تکنسین کامپیوتر|مهندس it|کارشناس it|"
            r"پشتیبان it|پشتیبانی it|مسئول it|مسئول آی[‌ ]?تی|کارمند سایت it|کارشناس آی[‌ ]?تی|فناوری اطلاعات|رشته کامپیوتر"
        ),
    ),
    # Last, so an infrastructure, network or support word in the title wins.
    (
        "D",
        "web",
        re.compile(
            _WEB.pattern
            + r"|برنامه[‌ ]?نویس|توسعه[‌ ]?دهنده|طراح وب|مهندس نرم[‌ ]?افزار|کارشناس نرم[‌ ]?افزار|"
            + r"فول[‌ ]?استک|بک[‌ ]?اند|فرانت[‌ ]?اند|وب[‌ ]?مستر"
        ),
    ),
]
_IR_GOV_BANK_TAGS = re.compile(
    r"آزمون استخدامی|استخدام دولتی|استخدام بانک|استخدام-دولتی-سازمانی-سراسری|استخدام-بانک-ها"
)
_IR_GOV_BANK_TITLE = re.compile(
    r"آزمون استخدامی|استخدام فراگیر|استخدام بانک|استخدام وزارت|استخدام سازمان|"
    r"استخدام دانشگاه|استخدام تامین اجتماعی|استخدام توزیع (?:نیروی )?برق|"
    r"استخدام شرکت (?:های )?(?:برق|توزیع|ملی|پتروشیمی|نفت|گاز)|"
    r"استخدام صدا و سیما|استخدام شهرداری|استخدام قوه قضائیه|استخدام آموزش و پرورش|دستگاه[‌ ]?های اجرایی"
)
_IR_GOV_EXCLUDED = re.compile(r"بهورزی|سرایداری|نیروی خدماتی|آداب و زندگی|دستیاری پزشکی|پرستاری و مامایی")
_ARABIC_TO_PERSIAN = str.maketrans("يك", "یک")
_AUTOMATION_ENGINEER = re.compile(r"automation engineer")
_TEST_OR_QA = re.compile(r"test|\bqa\b")

_POLISH_REQUIRED = re.compile(
    r"język(?:a)? polski|znajomość (?:języka )?polskiego|biegł\w* .{0,20}polsk|"
    r"fluent polish|native polish|polish (?:b2|c1|c2)|polish language"
)
_POLISH_NOT = re.compile(
    r"polish (?:is )?not required|no polish|język polski nie jest wymagany|english only"
)
_NICE = re.compile(
    r"mile widzian|nice to have|an advantage|a plus|preferred|atut|"
    r"von vorteil|wünschenswert|een pre|meriterande|kasuks tuleb"
)

_YEARS_EN = re.compile(r"(\d+)\s*\+?\s*(?:-|–|to)?\s*\d*\s*(?:years?|yrs?)")
_YEARS_PL = re.compile(r"(\d+)\s*\+?\s*(?:lat|lata|roku)")
_YEARS_EU = re.compile(r"(\d+)\s*\+?\s*(?:-|–|bis|tot|till)?\s*\d*\s*(?:jahre|jahren|jaar|år|aasta(?:t)?)")
_YEARS_MIN = re.compile(r"min(?:imum|\.)?\s+(\d+)")

_JUNIOR = re.compile(
    r"junior|trainee|entry level|młodszy|stażysta|bez doświadczenia|no experience"
)

_UOP = re.compile(r"umowa o pracę|uop|employment contract|contract of employment")
_B2B = re.compile(r"\bb2b\b")
_CIVIL = re.compile(r"umowa zlecenie|contract of mandate")

# Remote-only needs an explicit statement: "remote" alone is often about the work
# (remote support, remote access, Terraform remote state) or an option, not the arrangement.
# No trailing \b after "remote": scraped text often glues words ("Model: remoteEmployment").
_REMOTE = re.compile(
    r"(?:100\s*%|fully|full[ -]?time|entirely|completely|exclusively)\s+remote"
    r"|\bremote[ -](?:only|first)\b"
    r"|\bwork(?:ing)?[ -]?(?:model|mode|type|format|arrangement)\s*:?\s*(?:100\s*%\s*)?remote"
    r"|\bmodel\s*:\s*remote"
    r"|praca zdalna|w pełni zdaln|całkowicie zdaln|wyłącznie zdaln|100\s*%\s*zdaln"
    r"|100\s*%\s*home[- ]?office|volledig op afstand|helt på distans|täielikult kaugtöö"
)
_HYBRID = re.compile(r"hybrid|hybryd|hybride|hübriid")
_ONSITE = re.compile(r"\bonsite\b|on-site|stacjonarn|w biurze|vor ort|op locatie|på plats|kohapeal")
# Structured field from the board (Hexjobs workModes, JobSpy is_remote / work_from_home_type).
_RAW_REMOTE = re.compile(r"remote|zdaln")
_RAW_ONSITE = re.compile(r"onsite|on-site|office|stacjonarn")

_DEGREE = re.compile(r"wykształcenie wyższe|higher education|bachelor|degree in|university degree")
_DEGREE_NO = re.compile(r"no degree|degree not required|without a degree|bez wykształcenia wyższego")

_FOREIGN = re.compile(
    r"dla obcokrajowców|cudzoziemc|obcokrajow|relocation|relokacj|"
    # "visa" alone also matches the company Visa, so it needs a support word next to it.
    r"visa (?:support|sponsor\w*|assistance|help|process)|"
    r"(?:support|sponsor\w*|assist\w*|help) (?:with |for |in )?(?:your |the |a )?(?:work )?visa|work visa|"
    r"\bwiz[ay]\b|"
    r"work permit|zezwoleni\w* na pracę|legalizac|sponsorship|foreigners|іноземців|"
    r"blue card|blaue karte|kennismigrant|highly skilled migrant|recogni[sz]ed sponsor|"
    r"visa sponsorship:\s*yes"
)
# Scoring uses this to check the quote the LLM gives for foreigners_signal.
FOREIGNERS_PATTERN = _FOREIGN

# The employer will not get a work permit, or wants one already. The candidate needs an
# employer-sponsored permit, so this outweighs a relocation line in the same post. These
# sentences contain "sponsorship" / "work permit", which _FOREIGN alone would count as positive.
_NO_SPONSORSHIP = re.compile(
    r"(?:will not|won't|do not|don't|does not|doesn't|cannot|can't|unable to|not able to)\s+"
    r"(?:be able to\s+)?(?:(?:offer|provide|support)\s+(?:a\s+|any\s+)?(?:visa|work permit|relocation|immigration)|sponsor)"
    r"|(?:visa|work permit|immigration|relocation)\s+(?:sponsorship|support|assistance)\s+(?:is\s+|will\s+)?"
    r"(?:not|n't)\s+(?:be\s+)?(?:available|provided|offered|possible|supported)"
    r"|(?:sponsorship|relocation)\s+(?:is\s+)?not\s+(?:available|provided|offered|possible)"
    r"|\bno (?:visa |work permit )?sponsorship\b|\bno relocation\b|sponsorship\?\s*no\b|visa sponsorship:\s*no\b"
    r"|without (?:the need (?:for|of) )?(?:visa |work permit )?sponsorship"
    r"|must (?:already )?(?:have|hold|possess)[^.\n]{0,25}(?:right to work|work permit|permit to work|work authori[sz]ation)"
    r"|must (?:already )?be (?:eligible|authori[sz]ed|legally (?:allowed|entitled)) to work in "
    r"(?:poland|germany|the netherlands|netherlands|sweden|estonia|the eu|europe)"
    r"|(?:pre-existing|existing|current|valid) (?:legal )?right to work"
    r"|right to work in (?:poland|germany|the netherlands|netherlands|sweden|estonia|the eu) without"
    r"|(?:eu|european union) (?:citizens?|nationals?|citizenship)[^.\n]{0,20}(?:only|required)"
    r"|only (?:eu|european union) (?:citizens?|nationals?)"
    r"|nie (?:jesteśmy w stanie|możemy|oferujemy|zapewniamy|zapewnimy)[^.\n]{0,40}(?:sponsoring|wiz|zezwoleni|relokacj)"
    r"|(?:wymagan\w*|posiadani\w*|konieczn\w*)[^.\n]{0,25}(?:praw\w* do pracy|zezwoleni\w* na pracę)"
    r"|obywatelstw\w* (?:ue|polsk\w*|unii europejskiej)[^.\n]{0,15}wymagan"
    r"|keine visums?unterstützung|kein visa[- ]?sponsoring|geen (?:visum|kennismigrant)"
    r"|inget arbetstillstånd|svenskt medborgarskap[^.\n]{0,20}krävs"
)
# Scoring uses this to reject an LLM foreigners quote that is in fact a refusal.
NO_SPONSORSHIP_PATTERN = _NO_SPONSORSHIP

# Recruitment agencies post for many clients: a relocation line in one of their posts says
# nothing about the others. KRAZ is the Polish register number of employment agencies.
AGENCY_PATTERN = re.compile(
    r"recruit|rekrutac|agencja pracy|\bkraz\b|staffing|personnel|headhunt|talent|"
    r"\bhays\b|\bantal\b|michael page|randstad|adecco|manpower|experis|devire|grafton|\bhrk\b"
)

# Shift work. Bare "shift" is avoided ("shift left"), and so is bare "24/7" (often the
# service the team runs, not the hours). On-call is common in infrastructure and not counted.
_NIGHT_SHIFT = re.compile(
    r"night shifts?|overnight shifts?|night work|nocn\w* zmian|zmian\w* nocn|prac\w* w nocy"
)
_SHIFT_WORK = re.compile(
    r"shift work|rotating shifts?|rotational shifts?|rotation(?:al)? schedule|shift[- ]based|"
    r"shift schedule|work(?:ing)? in shifts|24/7 (?:shifts?|rotation|rota)|"
    r"praca zmianow|pracy zmianow|system\w* zmianow|grafik\w* zmianow"
)


def shift_kind(text: str) -> str:
    """night, shift or none for lower-cased text."""
    if _NIGHT_SHIFT.search(text):
        return "night"
    if _SHIFT_WORK.search(text):
        return "shift"
    return "none"


# A language named in the title ("with German", "German-speaking", "z językiem niemieckim")
# is nearly always required. Value: the English name used in score labels.
_TITLE_LANGUAGES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bgerman\b|niemieck"), "german"),
    (re.compile(r"\bfrench\b|francusk"), "french"),
    (re.compile(r"\bdutch\b|niderlandzk|holendersk"), "dutch"),
    (re.compile(r"\bitalian\b|włosk"), "italian"),
    (re.compile(r"\bspanish\b|hiszpańsk"), "spanish"),
    (re.compile(r"\bportuguese\b|portugalsk"), "portuguese"),
    (re.compile(r"\bczech\b|czesk"), "czech"),
    (re.compile(r"\bslovak\b|słowack"), "slovak"),
    (re.compile(r"\bhungarian\b|węgiersk"), "hungarian"),
    (re.compile(r"\bswedish\b|szwedzk"), "swedish"),
    (re.compile(r"\bdanish\b|duńsk"), "danish"),
    (re.compile(r"\bnorwegian\b|norwesk"), "norwegian"),
    (re.compile(r"\bfinnish\b|fińsk"), "finnish"),
    (re.compile(r"\bestonian\b|estońsk|eesti keel"), "estonian"),
    (re.compile(r"\bjapanese\b|japońsk"), "japanese"),
]

# Non-Polish local posting languages -> English name used in score labels.
_LOCAL_LANG_NAMES = {"de": "german", "nl": "dutch", "sv": "swedish", "et": "estonian"}

# Explicit local-language requirements in the body (guarded by _NICE so "is a plus" stays neutral).
_TEXT_REQUIRED_LANGUAGES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:fluent|native|business[- ]?fluent|proficient)\s+(?:in\s+)?german|german\s+(?:b2|c1|c2|required|mandatory)|sehr gute deutsch|fließend\w*\s+deutsch|verhandlungssicher\w*\s+deutsch"), "german"),
    (re.compile(r"(?:fluent|native|proficient)\s+(?:in\s+)?dutch|dutch\s+(?:b2|c1|c2|required|mandatory)|vloeiend\s+nederlands|goede beheersing van de nederlandse taal"), "dutch"),
    (re.compile(r"(?:fluent|native|proficient)\s+(?:in\s+)?swedish|swedish\s+(?:b2|c1|c2|required|mandatory)|flytande svenska|svenska i tal och skrift"), "swedish"),
    (re.compile(r"(?:fluent|native|proficient)\s+(?:in\s+)?estonian|estonian\s+(?:b2|c1|c2|required|mandatory)|väga hea eesti keel|eesti keele oskus"), "estonian"),
]


def _title_languages(title: str) -> list[str]:
    return [name for pattern, name in _TITLE_LANGUAGES if pattern.search(title)]


def _text_required_languages(text: str) -> list[str]:
    found: list[str] = []
    for pattern, name in _TEXT_REQUIRED_LANGUAGES:
        matches = list(pattern.finditer(text))
        if matches and any(not _near(text, m.start(), m.end(), _NICE) for m in matches):
            found.append(name)
    return found


def _near(text: str, start: int, end: int, pattern: re.Pattern[str], window: int = 60) -> bool:
    left = max(0, start - window)
    right = min(len(text), end + window)
    return pattern.search(text[left:right]) is not None


def _family(title: str) -> tuple[str, str]:
    for stage, family, pattern in _FAMILIES:
        if pattern.search(title):
            return stage, family
    if _AUTOMATION_ENGINEER.search(title) and not _TEST_OR_QA.search(title):
        return "A", "automation"
    return "none", "none"


def title_family(title: str) -> str:
    """The role family the title alone gives, as apply_rules decides it ("none": no family)."""
    return _family((title or "").casefold())[1]


def title_stage(title: str) -> str:
    """The stage (A-D, "none") the title alone gives, as apply_rules decides it."""
    return _family((title or "").casefold())[0]


def _polish(text: str, posting_lang: str) -> str:
    if _POLISH_NOT.search(text):
        return "not_required"
    matches = list(_POLISH_REQUIRED.finditer(text))
    if matches:
        bare = [match for match in matches if not _near(text, match.start(), match.end(), _NICE)]
        return "required" if bare else "nice_to_have"
    if posting_lang == "pl":
        return "implied_by_language"
    return "unknown"


MAX_PLAUSIBLE_YEARS = 15


def _years(text: str) -> int | None:
    numbers: list[int] = []
    for marker in ("experience", "doświadcz", "erfahrung", "ervaring", "erfarenhet", "kogemus"):
        start = 0
        while True:
            index = text.find(marker, start)
            if index < 0:
                break
            window = text[max(0, index - 80) : index + 80]
            for pattern in (_YEARS_EN, _YEARS_PL, _YEARS_EU, _YEARS_MIN):
                for match in pattern.finditer(window):
                    numbers.append(int(match.group(1)))
            start = index + len(marker)
    # Above MAX_PLAUSIBLE_YEARS it is the company's age ("32+ years of experience as a partner").
    numbers = [number for number in numbers if number <= MAX_PLAUSIBLE_YEARS]
    return min(numbers) if numbers else None


def _contract(text: str) -> str:
    found = set()
    if _UOP.search(text):
        found.add("uop")
    if _B2B.search(text):
        found.add("b2b")
    if _CIVIL.search(text):
        found.add("civil")
    if len(found) > 1:
        return "mixed"
    if len(found) == 1:
        return next(iter(found))
    return "unknown"


def _work_mode(text: str, raw: str = "") -> str:
    raw = (raw or "").casefold()
    if raw:
        remote = _RAW_REMOTE.search(raw) is not None
        hybrid = _HYBRID.search(raw) is not None
        onsite = _RAW_ONSITE.search(raw) is not None
        if hybrid or (remote and onsite):
            return "hybrid"
        if remote:
            return "remote"
        if onsite:
            return "onsite"
    remote = _REMOTE.search(text) is not None
    hybrid = _HYBRID.search(text) is not None
    onsite = _ONSITE.search(text) is not None
    if remote and not hybrid and not onsite:
        return "remote"
    if hybrid or (remote and onsite):
        return "hybrid"
    if onsite:
        return "onsite"
    return "unknown"


def _degree(text: str) -> str:
    if _DEGREE_NO.search(text):
        return "no"
    match = _DEGREE.search(text)
    if not match:
        return "unknown"
    if _near(text, match.start(), match.end(), _NICE):
        return "preferred"
    return "required"


def _keyword_found(keyword: str, text: str) -> bool:
    pattern = re.escape(keyword.casefold())
    return re.search(rf"(?<!\w){pattern}(?!\w)", text) is not None


# Neutral prior added to the spec 9.3 ratio: SKILL_PRIOR_WEIGHT points, half of them "matched".
# Without it one keyword and no gaps gives 100, so most posts saturate. With it an empty
# match still gives 50, one weight-3 keyword gives 60, and eight give 83.
SKILL_PRIOR_WEIGHT = 12


_PERSIAN_SKILLS: tuple[tuple[str, str, int], ...] = (
    ("لینوکس", "linux", 3),
    ("شبکه", "networking", 3),
    ("میکروتیک", "mikrotik", 3),
    ("فایروال", "firewall", 3),
    ("مانیتورینگ", "monitoring", 3),
    ("پایتون", "python", 3),
    ("امنیت شبکه", "network security", 2),
    ("امنیت اطلاعات", "security", 2),
    ("ویندوز سرور", "windows server", 2),
    ("اکتیو دایرکتوری", "active directory", 2),
    ("مجازی سازی", "virtualization", 2),
    ("مجازی‌سازی", "virtualization", 2),
    ("پایگاه داده", "sql", 2),
    ("پشتیبانی", "technical support", 2),
    ("سرور", "server administration", 2),
    ("دیتاسنتر", "datacenter", 2),
    ("انجینکس", "nginx", 2),
    ("پستگرس", "postgresql", 2),
    ("ردیس", "redis", 2),
    ("تجهیزات شبکه", "routing", 2),
    ("فناوری اطلاعات", "it operations", 2),
    ("اتوماسیون", "automation", 2),
    ("برنامه نویس", "software", 2),
    ("برنامه‌نویس", "software", 2),
    ("نرم افزار", "software", 1),
    ("نرم‌افزار", "software", 1),
)


def skill_match(description: str | None, profile: Profile) -> tuple[int, list[str], list[str]]:
    """50 when nothing matches. Otherwise weighted profile hits over profile hits plus gap hits,
    shrunk toward 50 by SKILL_PRIOR_WEIGHT so a few keywords cannot reach 100."""
    text = (description or "").casefold()
    matched: list[tuple[str, int]] = []
    seen: set[str] = set()
    for cluster in profile.skill_clusters:
        for keyword in cluster.keywords:
            folded = keyword.casefold()
            if folded in seen:
                continue
            if _keyword_found(keyword, text):
                seen.add(folded)
                matched.append((keyword, cluster.weight))
    for fa_term, en_label, weight in _PERSIAN_SKILLS:
        if en_label in seen:
            continue
        if fa_term in text:
            seen.add(en_label)
            matched.append((en_label, weight))
    gaps = []
    for gap in profile.known_gaps:
        if _keyword_found(gap, text):
            gaps.append(gap)
    if not matched and not gaps:
        return 50, [], []
    matched_weight = sum(weight for _, weight in matched)
    numerator = matched_weight + SKILL_PRIOR_WEIGHT / 2
    denominator = matched_weight + 2 * len(gaps) + SKILL_PRIOR_WEIGHT
    return round(100 * numerator / denominator), [name for name, _ in matched], gaps


def apply_rules(
    *,
    title: str,
    description: str | None,
    posting_lang: str,
    profile: Profile,
    extra_text: str = "",
    work_mode_raw: str = "",
    country: str = "",
) -> dict:
    title_l = (title or "").translate(_ARABIC_TO_PERSIAN).casefold()
    extra_l = (extra_text or "").translate(_ARABIC_TO_PERSIAN).casefold()
    body = "\n".join(part for part in ((description or "").translate(_ARABIC_TO_PERSIAN), extra_l) if part).casefold()
    whole = f"{title_l}\n{body}"
    local_iran = (country or "").strip().upper() == "IR"
    gov_bank_exam = (
        local_iran
        and _IR_GOV_EXCLUDED.search(title_l) is None
        and (_IR_GOV_BANK_TAGS.search(extra_l) is not None or _IR_GOV_BANK_TITLE.search(title_l) is not None)
    )
    stage, family = _family(title_l)
    if gov_bank_exam and stage == "none":
        stage, family = "B", "gov_bank_exam"
    score, matched, missing = skill_match(whole if posting_lang == "fa" else (body or description), profile)
    no_sponsorship = False if local_iran else (_NO_SPONSORSHIP.search(whole) is not None)
    return {
        "country": (country or "").strip().upper() or None,
        "gov_bank_exam": gov_bank_exam,
        "title_excluded": False if gov_bank_exam else (_TITLE_EXCLUDED.search(title_l) is not None),
        "off_domain": False if gov_bank_exam else (_OFF_DOMAIN.search(title_l) is not None and _WEB.search(title_l) is None),
        "other_languages_title": [] if local_iran else _title_languages(title_l),
        "other_languages_text": [] if local_iran else _text_required_languages(whole),
        "implied_local_language": None if local_iran else _LOCAL_LANG_NAMES.get(posting_lang),
        "stage": stage,
        "role_family": family,
        "polish": "not_required" if local_iran else _polish(whole, posting_lang),
        "years_required": _years(whole),
        "junior_signal": _JUNIOR.search(whole) is not None,
        "contract": _contract(whole),
        "work_mode": _work_mode(whole, work_mode_raw),
        # False when "remote" comes only from the board's flag (Indeed's is_remote is often set
        # on office jobs). Such jobs still go to the LLM, whose work_mode then wins.
        "remote_in_text": _REMOTE.search(whole) is not None,
        "shift": shift_kind(whole),
        "degree_required": _degree(whole),
        "no_sponsorship": no_sponsorship,
        "foreigners_signal": False if local_iran else (_FOREIGN.search(whole) is not None and not no_sponsorship),
        "skill_match_rules": score,
        "matched_skills": matched,
        "missing_skills": missing,
        # Short posts leave Polish, years and degree unknown, and unknown scores as neutral.
        "description_chars": len((description or "").strip()),
    }
