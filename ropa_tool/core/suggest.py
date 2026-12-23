"""Turns document evidence into suggested answers. Every suggestion carries its source and must be confirmed by a person.

Order of trust: the programme's own data flow sheet → the programme's own documents → organisation policies.
A national brief (DT01) describes the scheme, not what this team does, so it never decides collection, sharing or access."""
from __future__ import annotations

import difflib
import re
from collections import defaultdict
from pathlib import Path

from . import evidence as ev
from .model import Doc, Hit, ScanResult, Suggestion
from .rules import RuleLibrary

DEMOGRAPHICS = ["Name", "Age / date of birth", "Sex / gender", "Mobile number", "Address / village", "Household members", "Occupation"]
HEALTH, IMAGES, IDS = "Health status / test results", "Images (X-ray, photos)", "ID numbers (Aadhaar etc.)"
MONEY, CASTE, LOCATION = "Financial (income, bank)", "Caste / religion", "Location"
B7_MAP = {"TB status / diagnosis": HEALTH, "Test result (NAAT, lab)": HEALTH, "Symptoms": HEALTH, "BMI / height / weight": HEALTH,
          "Blood pressure / blood sugar": HEALTH, "Pregnancy status": HEALTH, "HIV status": HEALTH, "Disability": HEALTH,
          "X-ray image": IMAGES, "Income / assets": MONEY, "Bank account": MONEY, "Caste / religion": CASTE}
B1_TERMS = [
    ("Beneficiaries / patients", ["patients", "beneficiaries", "presumptive TB", "individuals screened", "tribal communities",
                                  "people living in", "community members", "मरीज", "रुग्ण", "लाभार्थी"]),
    ("Household members", ["household members", "households", "family members", "head of the family", "परिवार"]),
    ("Children", ["children", "child", "students", "adolescents", "बच्चों"]),
    ("Community influencers / officials", ["PRI members", "Panchayat members", "community influencers", "community leaders",
                                           "teachers", "village heads"]),
    ("Staff", ["staff data", "employee data", "personnel records", "employee records"]),
    ("Fellows / volunteers", ["fellow data", "volunteer data"]),
]
DOES_COLLECT = re.compile(r"(?i)\b(collect\w*|record\w*|enumerat\w*|enter(?:s|ed|ing)?\s+(?:the\s+)?data|data\s+entry|fill\w*|"
                          r"survey\w*|line[- ]?list\w*|upload\w*|register(?:s|ed|ing)\b|screening\s+(?:of|the))")
D1_TERMS = [
    ("Third-party payroll staff", re.compile(r"(?i)\b(third[- ]?party\s+pay\s*roll|HR\s+agency|manpower\s+agency|outsourced\s+(?:staff|personnel)|staffing\s+agency)"), False),
    ("PF staff", re.compile(r"(?i)\b(field\s+teams?|project\s+staff|piramal\s+(?:field\s+)?(?:staff|teams?)|programme\s+team|camp\s+team|community\s+mobili[sz]ers?|project\s+team)"), True),
    ("Fellows / volunteers", re.compile(r"(?i)\b(gandhi\s+fellows?|karuna\s+fellows?|fellows|volunteers)\b"), True),
    ("Government staff", re.compile(r"\b(ASHAs?|ANMs?|CHOs?|STLS|STS|[Mm]edical\s+[Oo]fficers?|[Gg]overnment\s+(?:staff|health\s+workers?)|[Hh]ealth\s+[Ss]upervisors?|[Aa]nganwadi\s+workers?)\b"), True),
]
ORG_TERMS = [
    ("Donor / funder", ["Stop TB Partnership", "UNOPS", "USAID", "Global Fund", "Bill & Melinda Gates Foundation", "Gates Foundation",
                        "World Bank", "UNICEF", "CIFF"]),
    ("Government", ["Central TB Division", "Ministry of Health and Family Welfare", "National Health Mission", "State TB Cell",
                    "Ministry of Tribal Affairs", "Ministry of Education", "NITI Aayog"]),
]
PURPOSE_RE = re.compile(r"(?i)\b(?:the\s+)?(?:primary\s+|main\s+)?(?:purpose|objective|aim|goal)\s+of\s+(?:this|the)\s+"
                        r"(?:[\w\s-]{0,25}?)(?:project|programme|program|campaign|abhiyan|abhiyaan)\s+is\s+to\b[^.]{20,240}\.")
AGE_RE = re.compile(r"(?i)\b(?:aged?|above|below|under|over)\s*(\d{1,2})\s*(?:years|yrs)")
HEAD_HH = ["head of the family", "head of family", "head of the household", "household head", "head of household"]
VERBAL = ["verbal consent", "oral consent", "obtained verbally", "verbally"]
SEND = re.compile(r"(?i)\b(send|sent|shar\w+|submit\w*|forward\w*|upload\w*|line[- ]?lists?|reports?\s+(?:on|to|via|by)|circulat\w+|"
                  r"data\s+(?:is|are|will|to)|maintain\w*|stored?|kept|keep|save[ds]?|collect\w*|fill\w*|enter\w*)\b")
SEND_GMAIL = re.compile(r"(?i)\b(line[- ]?lists?|(?:send|share|submit|forward|mail)\w*\s+(?:the\s+|all\s+|daily\s+|weekly\s+)*(?:data|list|report|details|excel|sheet|file)\w*)")
ADDRESS_LINE = re.compile(r"(?i)(?:^|\s)(from|to|cc|bcc|e-?mail|phone|tel|mobile)\s*[:\-]|<[^>]*@|@[^\s;,]+[;,>]\s*\S+@")
APP_RE = re.compile(r"(?i)\b(mobile\s+app(?:lication)?|online\s+application|android\s+app(?:lication)?|digital\s+recording|"
                    r"\w+\s+APP\b|application\s+will\s+be\s+(?:developed|deployed|used))|\bAMRIT\b")
DATA_ROW_PERSONNEL = re.compile(r"(?i)\b(HR|human\s+resources?|onboarding|payroll|recruitment|employee)\b")

# Controls: (question, answer, pattern, allowed from an organisation policy?)
CONTROLS = [
    ("I1", "Yes", r"(?:data\s+)?breach\s+(?:management|response|notification)\s+(?:procedure|plan|policy|process)|incident\s+response\s+(?:plan|procedure)|breach\s+register", True),
    ("I2", "Yes", r"train\w*[^.\n]{0,60}(?:report\w*[^.\n]{0,30}(?:breach|incident|lost)|data\s+(?:privacy|protection))|(?:privacy|data\s+protection)\s+training", True),
    ("I3", "Yes – 1 year or more", r"logs?\b[^.\n]{0,80}(?:one|1|two|2|three|3)\s*(?:\(\d\)\s*)?years?|logs?\b[^.\n]{0,60}(?:12|24|36)\s+months", True),
    ("I3", "Yes – period not known", r"audit\s+(?:logs?|trail)|access\s+logs?|(?:interactions|access\s+events?|activity)\s+(?:is|are)\s+logged|centrali[sz]ed\s+logging", True),
    ("F3", "Yes", r"role[- ]based\s+access|(?:individual|named|unique)\s+(?:user\s+)?(?:logins?|ids?|accounts?|credentials)|rather\s+than\s+through\s+shared\s+credentials", True),
    ("F4", "Quarterly or more often", r"access[^.\n]{0,60}review\w*[^.\n]{0,30}(?:quarterly|monthly|every\s+(?:3|three)\s+months)|(?:quarterly|monthly)\s+(?:user\s+)?access\s+review", True),
    ("F4", "Periodically – interval not stated", r"access[^.\n]{0,40}(?:is|are)\s+reviewed\s+periodically|periodic(?:al)?\s+(?:user\s+)?access\s+review", True),
    ("F5", "Yes – documented", r"(?:revok|remov|disabl|deactivat)\w*[^.\n]{0,40}(?:access|accounts?|login)[^.\n]{0,60}(?:exit|leav|resign|separat|terminat)|exit\s+(?:checklist|procedure)[^.\n]{0,60}(?:access|device)", True),
    ("F2", "Some", r"confidentiality\s+undertakings?|undertaking\s+of\s+confidentiality|employee\s+non[- ]disclosure", True),
    ("E2", "Known – India", r"ap-south-[12]|(?:AWS|Azure|cloud|server|hosted|stored|data\s+cent(?:re|er))[^.\n]{0,60}\b(?:Mumbai|Hyderabad|Chennai|Pune|in\s+India|India\s+region)|MeitY[- ]empanel\w+\s+(?:cloud|data)", True),
    ("E3", "Yes – all", r"(?:all\s+)?(?:tablets?|laptops?|devices?|phones?)\b[^.\n]{0,60}(?:encrypt\w+|password[- ]protect\w+)|device\s+encryption|(?:encrypt\w+|password[- ]protect\w+)\s+(?:tablets?|laptops?|devices?)", True),
    ("E4", "Yes – defined", r"(?:delet|purg|clear|remov|eras)\w*[^.\n]{0,60}(?:devices?|tablets?|phones?)[^.\n]{0,60}(?:sync|upload)|(?:after|once)\s+(?:sync|upload)\w*[^.\n]{0,60}(?:delet|purg|clear|remov|eras)\w*", True),
    ("E5", "Yes", r"(?:paper|physical|registers?|hard\s+cop(?:y|ies))[^.\n]{0,80}(?:lock\w*|under\s+lock)|locked\s+(?:cabinet|cupboard|almirah|storage|paper)", True),
    ("H3", "Yes", r"(?:deletion|disposal|destruction|erasure)\s+(?:process|procedure|schedule|register|certificate|log)|securely\s+(?:remove|delete|destroy|erase|dispose)", True),
    ("H4", "Yes", r"(?:wip|saniti[sz])\w*[^.\n]{0,50}(?:devices?|laptops?|tablets?|disks?|drives?)|(?:devices?|laptops?|tablets?|disks?|drives?)[^.\n]{0,50}(?:wiped|saniti[sz]ed)", True),
    ("J1", "Yes", r"grievance\s+(?:officer|contact|redress\w*|cell)", True),
    ("J2", "Yes", r"(?:data\s+(?:subject|principal)s?['’]?s?\s+rights?|rights?\s+requests?)\b[^.\n]{0,40}(?:procedure|process|request|register)|right\s+to\s+(?:access|erase|erasure|rectification|correction)", True),
    ("J3", "Yes", r"data\s+(?:protection|privacy)\s+officer|(?<![\w])dpo@", True),
    ("C8", "Yes – documented", r"withdraw\w*\s+(?:of\s+)?(?:their\s+|your\s+|my\s+|earlier\s+given\s+)?consent|consent\s+(?:can|may)\s+be\s+withdrawn|opt(?:ing)?[- ]out", True),
    ("C9", "Verifiable – parent identity checked and recorded", r"verifiable\s+(?:parental|guardian)?\s*consent", False),
    ("C6", "Digital in app with date and person", r"(?:digital|electronic|in-app)\s+consent|consent[^.\n]{0,50}(?:recorded|captured)\s+(?:in|on|through)\s+the\s+app", False),
    ("C6", "Signed paper form", r"signed\s+consent|consent[^.\n]{0,60}(?:signature|thumb\s+impression)", False),
    ("E6", "No", r"(?:title\s+to\s+(?:all\s+)?|ownership\s+of\s+(?:the\s+)?|)equipment[^.\n]{0,120}property\s+of\s+the\s+(?:funding\s+source|donor|grantor)|(?:sold|transferred)\s*,?\s*(?:transferred)?\s*or\s+donated", False),
    ("L1", "Yes", r"risk\s+scor\w+|vulnerability\s+(?:scor|index)\w*|profil(?:ing|ed)\s+(?:of\s+)?(?:individuals|patients|beneficiaries)", False),
    ("L3", "Yes", r"GPS\s+(?:track|locat|coordinat)\w*|geo-?tag\w*|location\s+tracking|CCTV", False),
    ("L4", "Yes", r"integrat\w+\s+with\s+(?:the\s+)?(?:Ni-?kshay|HMIS|ABDM|RCH|government|national)\w*|(?:merged|combined|linked)\s+with\s+(?:Ni-?kshay|HMIS|census)", False),
    ("L5", "Yes", r"(?-i:\bAI\b)[^.\n]{0,40}(?:x-?ray|enabled|based|tool|read|cad)|artificial\s+intelligence|biometric|facial\s+recognition", False),
]
CONTROLS = [(q, v, re.compile("(?i)" + p), pol) for q, v, p, pol in CONTROLS]
NOTICE_PARTS = [
    ("Data collected and purpose", r"purpose|why\s+we\s+collect|उद्देश्य"),
    ("How to withdraw consent", r"withdraw|opt[- ]out|वापस"),
    ("How to exercise rights", r"right\s+to\s+(?:access|correct|erase)|your\s+rights|अधिकार"),
    ("How to complain to the Data Protection Board", r"data\s+protection\s+board"),
    ("Contact person", r"contact|phone|e-?mail|संपर्क"),
]
SCALE_RE = re.compile(r"(?i)\b(\d[\d,]*(?:\.\d+)?)\s*(lakhs?|crores?|million)?\s+(?:tribal\s+|rural\s+|target\s+)?(beneficiaries|people|persons|individuals|households|population|patients|students)")
AGGREGATE = re.compile(r"(?i)\baggregat\w+|de-?identified|anonymi[sz]ed")
LINE_LIST = re.compile(r"(?i)\bline[- ]?lists?\b|beneficiary[- ]wise|patient[- ]wise")
SHARE_OUT = re.compile(r"(?i)\bshar\w+[^.\n]{0,60}\b(?:with|to)\s+(?:the\s+)?(?:state|district|block|centre|central|CTD|donor|ministry|government|govt|STO|DTO|funding\s+source|partner)")


def _hit(d: Doc, page, a: int, b: int, key: str, cat: str) -> Hit:
    t = page.text
    return Hit(key, cat, d.name, page.label, ev.snippet(t, a, b), ev.negated(t, a), ev.proposed(t, a, b))


def regex_hits(docs: list[Doc], rx: re.Pattern, key: str, cat: str, limit: int = 3, near: re.Pattern | None = None,
               reject: re.Pattern | None = None, window: int = 110) -> list[Hit]:
    """Positive (not negated) matches, optionally only when `near` occurs around the match and `reject` does not."""
    out = []
    for d in docs:
        n = 0
        for p in d.pages:
            for m in rx.finditer(p.text or ""):
                around = p.text[max(0, m.start() - window):m.end() + window]
                if near and not near.search(around):
                    continue
                if reject and reject.search(around):
                    continue
                h = _hit(d, p, m.start(), m.end(), key, cat)
                if h.negated:
                    continue
                out.append(h)
                n += 1
                if n >= limit:
                    break
            if n >= limit:
                break
    return out


def plan_note(hits: list[Hit]) -> str:
    return " (the text describes a plan – check current practice)" if hits and all(h.proposed for h in hits) else ""


# ------------------------------------------------------------------------ programme details
NAME_KEY = r"(?:Abhiyaan|Abhiyan|Programme|Program|Project|Mission|Initiative|Yojana|Campaign|Scheme|Collaborative)"
QUOTED = re.compile(r"[“\"‘']\s*([^“”\"‘’'\n]{6,90}?)\s*[”\"’']")
TITLED = re.compile(rf"\b((?:[A-Z][\w&-]*|of|for|and)(?:\s+(?:[A-Z][\w&-]*|of|for|and)){{1,7}}\s+{NAME_KEY})\b(?!\s+(?:Officer|Manager|Director|Coordinator|Lead|Team))")
GENERIC = re.compile(r"(?i)^(the\s+)?(this\s+)?(national|state|district|community|health|public)?\s*(health\s+)?(programme|program|project|mission|initiative|scheme|campaign)s?$|"
                     r"^(details|implementation|support)\b|annex|clause|agreement|funding source|grantee|national health mission|tuberculosis elimination program|^(guidelines|letter|subject|office)\b|\b(january|february|march|april|june|july|august|september|october|november|december|deadline|quarter)\b")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9ऀ-ॿ ]", "", re.sub(r"\s+", " ", s.lower())).strip()


def similar(a: str, b: str) -> float:
    return difflib.SequenceMatcher(None, _norm(a), _norm(b)).ratio()


def programme_name(docs: list[Doc], folder: str = "") -> list[Suggestion]:
    """Candidate names, best first: named in the most documents, with a bonus for quoted titles."""
    groups: list[dict] = []
    folder_name = Path(folder).name if folder else ""

    def add(text: str, d: Doc, page, m, weight: float):
        text = re.sub(r"\s+", " ", text).strip(" .,:;-–()")
        text = re.sub(r"(?i)^(the|of|for|and|project|programme|regarding|under|in)\s+(?=\S+\s+\S+)", "", text)
        if len(text) < 6 or len(text.split()) > 10 or GENERIC.search(text) or not re.search(r"[A-Za-zऀ-ॿ]{3}", text):
            return
        for g in groups:
            if similar(g["name"], text) > 0.84:
                break
        else:
            g = {"name": text, "docs": defaultdict(float), "forms": defaultdict(int), "hits": []}
            groups.append(g)
        g["forms"][text] += 1
        g["docs"][d.name] = max(g["docs"][d.name], weight)
        if len(g["hits"]) < 6 and d.name not in {h.doc for h in g["hits"]}:
            g["hits"].append(_hit(d, page, m.start(), m.end(), "programme", "programme"))

    sheets = [d for d in docs if d.doc_type == "DT13"]
    for d in [x for x in docs if x not in sheets]:
        scheme = 0.35 if d.doc_type == "DT01" else 1.0
        for p in d.pages[:12]:
            t = p.text or ""
            for m in QUOTED.finditer(t):
                before = t[max(0, m.start() - 60):m.start()]
                if re.search(rf"(?i)\b({NAME_KEY[3:-1]}|titled|called|support\s+of|implementation\s+of|under)\b", before + m.group(1)):
                    add(m.group(1), d, p, m, 1.5 * scheme)
            for m in TITLED.finditer(t):
                add(m.group(1), d, p, m, 1.0 * scheme)
    out = []
    for g in groups:
        g["name"] = max(g["forms"], key=lambda k: (g["forms"][k], len(k)))
        initials = "".join(w[0] for w in g["name"].split() if w[0].isupper())
        bonus = 1.5 if folder_name and (similar(folder_name, g["name"]) > 0.6 or (len(initials) > 2 and initials in folder_name.upper())) else 0
        out.append((sum(g["docs"].values()) + bonus, g))
    out.sort(key=lambda x: (-x[0], x[1]["name"]))
    pick = [x for x in out if x[0] >= 1.0] or [x for x in out if x[0] >= 0.3]      # a name found only in a brief is better than none
    res = [Suggestion(g["name"], f"Named in {len(g['docs'])} document(s)", g["hits"]) for _, g in pick[:5]]
    if not res and folder_name and not re.fullmatch(r"(?i)(documents?|downloads?|desktop|new folder.*|files?|scan\w*|prog\w*)", folder_name):
        res = [Suggestion(re.sub(r"[_-]+", " ", folder_name).strip(), "Taken from the folder name", [])]
    own = [(d, i, r[0]) for d in sheets for i, r in enumerate(d.rows, 1) if r and r[0].strip() and not DATA_ROW_PERSONNEL.search(r[0])]
    if own and (not res or not res[0].hits):
        rows = [Suggestion(re.sub(r"\s+", " ", t).strip()[:90], "Row of the filled data flow sheet", [Hit("programme", "programme", d.name, f"row {i}", ev.mask(t[:200]))])
                for d, i, t in own[:5]]
        res = rows + res if len(rows) == 1 else res + rows
    return res


def programme_function(lib: RuleLibrary, docs: list[Doc]) -> list[Suggestion]:
    scored = []
    for t in lib.terms_in("Programme functions"):
        hits, docs_n, total = [], 0, 0
        for d in docs:
            h = [x for x in ev.find(d, t.synonyms, t.label, "function", limit=8) if not x.negated]
            if h:
                docs_n += 1
                total += min(len(h), 8)
                hits += h[:1]
        if docs_n and total >= 2:
            scored.append((docs_n * 2 + total / 4, t.label, docs_n, hits))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [Suggestion(lbl, f"Key terms found in {n} document(s)", h[:5]) for _, lbl, n, h in scored[:4]]


# ------------------------------------------------------------------------ filled data flow sheet
def data_flow_row(docs: list[Doc], names: list[str], folder: str) -> tuple[Doc, int, list[str]] | None:
    """The row of a filled 19-column sheet that belongs to this programme (other rows belong to other activities)."""
    rows = [(d, i, r) for d in docs if d.doc_type == "DT13" for i, r in enumerate(d.rows, 1) if r and r[0].strip()]
    if not rows:
        return None
    best, score = None, 0.0
    targets = [n for n in names[:3]] + ([Path(folder).name] if folder else [])
    for d, i, r in rows:
        for t in targets:
            s = similar(r[0], t)
            words = {w for w in _norm(t).split() if len(w) > 3}
            if words:
                s = max(s, len(words & set(_norm(r[0]).split())) / len(words) * 0.9)
            if s > score:
                best, score = (d, i, r), s
    if best and score >= 0.62:
        return best
    own = [x for x in rows if not DATA_ROW_PERSONNEL.search(x[2][0])]
    return own[0] if len(own) == 1 else None


def from_data_flow(lib: RuleLibrary, row: tuple[Doc, int, list[str]]) -> dict[str, Suggestion]:
    d, idx, cells = row
    cells = (cells + [""] * 19)[:19]
    S: dict[str, Suggestion] = {}

    def put(q, value, col, reason):
        text = re.sub(r"\s+", " ", cells[col - 1]).strip()
        S[q] = Suggestion(value, reason, [Hit(q, "data flow sheet", d.name, f"row {idx}, column {col}", ev.mask(text)[:260])])

    def has(col, rx):
        return re.search(rx, cells[col - 1], re.I)

    c = lambda i: re.sub(r"\s+", " ", cells[i - 1]).strip()  # noqa: E731
    src = "The programme's data flow sheet says so"
    if len(c(3)) > 12:
        put("A1", c(3), 3, src)
    one = Doc(d.path, d.name, d.ext, pages=[type(d.pages[0])("x", c(4))]) if d.pages else None
    if one and c(4):
        f = [t.label for t in lib.terms_in("Personal data") if ev.find(one, t.synonyms, "", "", 1)]
        if re.search(r"(?i)\bage\b", c(4)) and "Age / date of birth" not in f:
            f.append("Age / date of birth")
        if re.search(r"(?i)\bsex\b|gender", c(4)) and "Sex / gender" not in f:
            f.append("Sex / gender")
        if f:
            put("B5", [t.label for t in lib.terms_in("Personal data") if t.label in f], 4, src)
        s = {B7_MAP[t.label] for t in lib.terms_in("Sensitive") if t.label in B7_MAP and ev.find(one, t.synonyms, "", "", 1)}
        if s:
            put("B7", sorted(s), 4, src)
    child, adult = has(5, r"child|both|student|minor"), has(5, r"adult|both")
    if child or adult:
        put("B2", "Both" if (child and adult) or has(5, "both") else "Children only" if child else "Adults only", 5, src)
        put("B3", "Yes" if child else "No", 5, src)
    who = [o for o, rx in (("Beneficiaries / patients", r"patient|beneficiar|communit|people|resident|citizen"),
                           ("Household members", r"household|famil"), ("Children", r"child|student"),
                           ("Community influencers / officials", r"influencer|official|teacher|PRI\b|panchayat"),
                           ("Staff", r"\bstaff|employee"), ("Fellows / volunteers", r"fellow|volunteer|intern")) if has(6, rx)]
    if who:
        put("B1", who, 6, src)
    coll = [o for o, rx in (("PF staff", r"piramal|field team|programme team|project team|\bPF\b|PSMRI"),
                            ("Third-party payroll staff", r"pay\s*roll|agency|outsourc"), ("Fellows / volunteers", r"fellow|volunteer"),
                            ("Government staff", r"\bASHA|\bANM|\bgov|frontline|front line|\bSTS\b|\bCHO\b"), ("Vendor", r"vendor")) if has(7, rx)]
    if coll:
        put("D1", coll, 7, src)
    how = [o for o, rx in (("Mobile app", r"\bapp\b|application|AMRIT"), ("ODK / SurveyCTO / KoBo", r"\bODK|survey\s*cto|kobo"),
                           ("Paper forms / registers", r"paper|register"), ("Google Forms", r"google\s*form"),
                           ("Phone / IVR", r"phone|IVR|call"), ("Email", r"e-?mail"), ("WhatsApp", r"whats\s*app"),
                           ("Medical devices", r"x-?ray|device|machine")) if has(8, rx)]
    if how:
        put("D2", how, 8, src)
    if has(9, r"\bno\s+(?:form\s+)?(?:notice|consent)|not\s+(?:given|taken|collected)|\bno\s+notice"):
        put("C1", "None", 9, src)
        if has(9, r"no\s+(?:\w+\s+){0,2}consent"):
            put("C4", "No", 9, src)
    elif has(9, r"written|signed|form"):
        put("C1", "Written", 9, src)
    elif has(9, r"verbal|oral"):
        put("C1", "Verbal script", 9, src)
    ap = [o for o, rx in (("Central", r"CTD|central|ministry|MoHFW"), ("State", r"\bstate|STO\b|NTEP"), ("District", r"district|DTO|collector")) if has(10, rx)]
    if ap and not has(10, r"^\s*no\b"):
        put("A7", ap, 10, src)
    store = [t.label for t in lib.terms_in("Storage") if one and ev.find(Doc("", "", "", pages=[type(d.pages[0])("x", c(12))]), t.synonyms, "", "", 1)]
    if store:
        put("E1", store, 12, src)
    if has(13, r"\bindia\b|mumbai|hyderabad"):
        put("E2", "Known – India", 13, src)
    if has(14, r"line\s*list|identif|non\s*anonym|no\b"):
        put("G6", "Line lists with identifiers", 14, src)
    elif has(14, r"aggregat|anonym"):
        put("G6", "Aggregated only", 14, src)
    acc = [o for o, rx in (("Field team", r"field"), ("Block / district / state teams", r"block|district|state"),
                           ("Central team", r"central|national|core|\bCTM\b|\bIT\b|M\s*(?:and|&)\s*E"),
                           ("Interns / fellows", r"intern|fellow"), ("External staff", r"extern|vendor|consultant")) if has(15, rx)]
    if acc:
        put("F1", acc, 15, src)
    if c(16) and c(16).upper() not in ("NA", "N/A"):
        no = has(16, r"^\s*no\b")
        yes = has(16, r"govern|\bgovt|donor|access|upload|insur|vendor|\byes\b|partner|state|district")
        if yes:
            put("G1", "Yes", 16, "The sheet describes others who receive or can see the data" if no else src)
        elif no:
            put("G1", "No", 16, src)
    if has(17, r"forever|not\s+deleted|never|no\s+(?:policy|period|retention|deletion)|indefinite"):
        put("H1", "None", 17, src)
    elif has(17, r"\b\d+\s*(?:year|month)|(?:one|two|three|five|seven)\s+year"):
        put("H1", "Informal", 17, "A period is written in the data flow sheet; no policy document was found")
    return S


# ------------------------------------------------------------------------ main entry
UNION = {"B1", "B5", "B7", "D1", "D2", "E1", "A7"}


def suggest(lib: RuleLibrary, res: ScanResult, docs: list[Doc], policies: list[Doc],
            row: tuple[Doc, int, list[str]] | None = None) -> None:
    S = res.suggestions
    present = {d.doc_type for d in docs}
    by = defaultdict(list)
    for d in docs:
        by[d.doc_type].append(d)
    local = [d for d in docs if d.doc_type not in ("DT01", "DT13")]
    contracts = by["DT03"] + by["DT04"]
    practice = [d for d in local if d.doc_type not in ("DT03", "DT04")]         # what the team does, not contract boilerplate

    def terms(ts, key, cat, scope, limit=3):
        out = []
        for d in scope:
            out += [h for h in ev.find(d, ts, key, cat, limit=limit) if not h.negated]
        return out

    def add(q, value, reason, hits):
        if q in UNION and q in from_sheet and isinstance(value, list):     # the sheet's answer plus what other documents add
            extra = [v for v in value if v not in S[q].value]
            if extra:
                added = [v for v in S[q].value if v not in base[q]] + extra
                S[q] = Suggestion(S[q].value + extra, f"The programme's data flow sheet says so; other documents add: {', '.join(added)}",
                                  (S[q].hits + hits)[:6])
            return
        if q not in S and value not in (None, "", []):
            S[q] = Suggestion(value, reason + plan_note(hits), hits[:6])

    from_sheet: set[str] = set()
    if row:
        S.update(from_data_flow(lib, row))
        from_sheet = set(S)
    base = {k: list(v.value) for k, v in S.items() if isinstance(v.value, list)}

    # ---- A. programme and roles
    if "DT02" in present:
        add("A4", "Yes – available", "A government agreement / MoU was found",
            [Hit("DT02", "doc", d.name, "-", "Classified as MoU / agreement with government") for d in by["DT02"]])
        own = regex_hits(by["DT02"], re.compile(r"(?i)(?:department|government|state|ministry|mission)[^.\n]{0,60}(?:is|remain\w*|shall\s+be)\s+the\s+(?:sole\s+)?owner\s+of\s+(?:the\s+|all\s+)?data"
                                                 r"|data\s+processor\s+(?:for|of|on\s+behalf\s+of)\s+the\s+(?:government|department|state)"), "role", "role")
        add("A3", "Government (we act on its instructions)" if own else None, "The agreement says the government owns the data", own)
    if "DT06" in present:
        add("A6", "Yes – approved", "An ethics / IRB approval document was found",
            [Hit("DT06", "doc", d.name, "-", "Classified as ethics / IRB approval") for d in by["DT06"]])
    if "DT08" in present:
        add("A5", "Consent", "A notice / consent form was found, so consent appears to be the legal basis",
            [Hit("DT08", "doc", d.name, "-", "Classified as notice / consent form") for d in by["DT08"]])
    letters = by["DT05"] + by["DT02"]
    levels, lh = [], []
    for lvl, ts in (("Central", ["Central TB Division", "Ministry of Health", "MoHFW", "Government of India"]),
                    ("State", ["State TB", "State Health", "Commissioner", "Directorate", "Principal Secretary", "Mission Director"]),
                    ("District", ["District", "DTO", "CMHO", "Collector", "CDM", "Chief Medical"])):
        h = terms(ts, lvl, "approval", letters, 1)
        if h:
            levels.append(lvl)
            lh += h[:1]
    add("A7", levels, "Government letters mention these levels", lh)
    ents = [k for k in res.entities if not k.startswith("_")]
    if ents:
        order = by["DT03"] + by["DT02"] + by["DT04"] + by["DT05"]
        pick = next((e for d in order for e in ents if d.name in res.entities[e]), None) or max(ents, key=lambda k: len(res.entities[k]))
        ts = next((t.synonyms for t in lib.terms_in("Implementing entities") if t.label == pick), [pick])
        add("A2", pick, "Entity named in the agreement or letters", terms(ts, pick, "entity", order or docs, 1))
    stated: set[str] = set()
    for d in by["DT03"] + by["DT05"] + by["DT02"] + by["DT01"]:
        for page in d.pages:
            m = PURPOSE_RE.search(page.text)
            if m:
                sentence = re.sub(r"\s+", " ", m.group(0)).strip()[:240]
                stated.add("A1")
                S["A1"] = Suggestion(sentence, "Purpose stated in the documents",
                                     [Hit("purpose", "purpose", d.name, page.label, ev.mask(sentence))] + (S["A1"].hits if "A1" in S else []))
                break
        if stated:
            break
    parts, ph = [], []
    for role, orgs in ORG_TERMS:
        found = []
        for nm in orgs:
            h = terms([nm], nm, "org", local, 1)
            if h and not any(nm in x for x in found):
                found.append(nm)
                ph += h[:1]
        if found:
            parts.append(f"{role}: {', '.join(found)}")
    vend = regex_hits(local, re.compile(r"(?i)\bHR\s+agency\b|\b(?:AWS|Amazon\s+Web\s+Services)\b"), "vendor", "org", 1)
    vn = [n for n, rx in (("HR agency (name to be added)", r"(?i)HR\s+agency"), ("AWS (hosting)", r"AWS|Amazon")) if any(re.search(rx, h.snippet) for h in vend)]
    if vn:
        parts.append("Vendors: " + ", ".join(vn))
        ph += vend[:2]
    add("A8", "; ".join(parts) if parts else None, "Organisations named in the documents", ph)

    # ---- B. people and data
    for scope, why in ((practice + contracts, "Documents describe these groups of people"),
                       (by["DT01"], "Only a programme brief describes these groups – check they apply here")):
        b1, bh = [], []
        for opt, ts in B1_TERMS:
            h = terms(ts, opt, "principal", scope, 1)
            if h:
                b1.append(opt)
                bh += h[:1]
        add("B1", b1, why, bh)
    kids = []
    for t in lib.terms_in("Children"):
        kids += terms(t.synonyms, "children", "children", practice + by["DT03"], 2)
    for d in practice + by["DT03"]:
        for p in d.pages:
            for m in AGE_RE.finditer(p.text or ""):
                if int(m.group(1)) < 18 and re.search(r"(?i)below|under|aged", m.group(0)):
                    kids.append(_hit(d, p, m.start(), m.end(), "children", "age"))
    if not kids:
        for t in lib.terms_in("Children"):
            kids += terms(t.synonyms, "children", "children", by["DT01"], 1)
    add("B3", "Yes" if kids else None, "Documents mention children, students or ages under 18", kids)
    add("B2", "Both" if kids else None, "Documents mention children as well as adults", kids[:2])
    forms = by["DT07"] + by["DT12"] + by["DT08"]
    sel, fh = [], []
    fields = lib.terms_in("Personal data")
    for t in fields:
        h = terms(t.synonyms, t.label, "field", forms, 1)
        if h:
            sel.append(t.label)
            fh += h[:1]
    for d in [x for x in local if x not in forms]:                    # a field list inside a letter or agreement
        for p in d.pages:
            spots = sorted((m.start(), t.label) for t in fields for s in t.synonyms if len(s) > 2 for m in ev.pattern(s).finditer(p.text or ""))
            for i, (pos, _) in enumerate(spots):
                win = {lbl for at, lbl in spots[i:i + 12] if at - pos <= 220}
                around = p.text[max(0, pos - 80):pos + 240]
                if len(win) >= 3 and not re.search(r"(?i)officer|doctor|in-?charge|\bMO\b|nodal|co-?ordinator", around):   # officials' contacts are not a field list
                    new = [x for x in win if x not in sel]
                    if new:
                        sel += new
                        fh.append(_hit(d, p, pos, min(len(p.text), pos + 200), "fields", "field"))
                    break
    add("B5", [t.label for t in fields if t.label in sel], "Fields listed in forms, app documents or letters", fh)
    sens, sh = set(), []
    for t in lib.terms_in("Sensitive"):
        lab = B7_MAP.get(t.label)
        if not lab:
            continue
        # contracts talk about the organisation's own bank account and insurance, not beneficiaries' finances
        h = terms(t.synonyms, t.label, "sensitive", practice if lab in (MONEY, CASTE) else practice + contracts, 1)
        if h:
            sens.add(lab)
            sh += h[:1]
    if terms(["Aadhaar", "Aadhar", "आधार"], "aadhaar", "id", practice, 1):
        sens.add(IDS)
    add("B7", sorted(sens), "Sensitive data terms found in documents", sh)
    best = (0.0, None)
    for h_doc in practice + contracts:
        for p in h_doc.pages:
            for m in SCALE_RE.finditer(p.text or ""):
                n = float(m.group(1).replace(",", "") or 0) * {"l": 1e5, "c": 1e7, "m": 1e6}.get((m.group(2) or " ")[0].lower(), 1)
                n *= 4 if m.group(3).lower() == "households" else 1
                if n > best[0]:
                    best = (n, _hit(h_doc, p, m.start(), m.end(), "scale", "scale"))
    if best[1]:
        add("B8", "> 1 lakh" if best[0] > 1e5 else "1,000 – 1 lakh" if best[0] >= 1000 else "< 1,000", "Largest number of people mentioned", [best[1]])
    dis = regex_hits(practice, re.compile(r"(?i)persons?\s+with\s+disabilit\w+|दिव्यांग"), "disability", "principal", 2)
    add("B4", "Yes" if dis else None, "Documents mention persons with disability", dis)

    # ---- C. notice and consent
    if "DT08" in present:
        nh = [Hit("DT08", "doc", d.name, "-", "Classified as notice / consent form") for d in by["DT08"]]
        add("C1", "Written", "A notice / consent form was found", nh)
        add("C4", "Yes", "A consent form was found", nh)
        txt = "\n".join(d.text for d in by["DT08"])
        add("C2", [o for o, rx in NOTICE_PARTS if re.search(rx, txt, re.I)], "Elements found in the notice / consent form", nh)
        dev, lat = len(re.findall(r"[\u0900-\u0DFF]", txt)), len(re.findall(r"[A-Za-z]", txt))
        if dev + lat > 80:
            share = dev / (dev + lat)
            add("C3", "English" if share < 0.05 else "Local language" if share > 0.85 else "Both", "Script used in the notice / consent form", nh)
    h = terms(HEAD_HH, "head_hh", "consent", practice, 2)
    h = [x for x in h if re.search(r"(?i)consent|permission|सहमति", x.snippet)]
    add("C5", "Head of household only" if h else None, "Documents say consent is taken from the head of the family", h)
    h = terms(VERBAL, "verbal", "consent", practice, 2)
    add("C6", "Verbal only – not recorded" if h else None, "Documents mention verbal consent", h)

    # ---- D. collection: only the programme's own documents
    d1, dh = [], []
    for opt, rx, need_verb in D1_TERMS:
        h = regex_hits(local, rx, opt, "collector", 1, near=DOES_COLLECT if need_verb else None, window=90)
        if h:
            d1.append(opt)
            dh += h[:1]
    add("D1", d1, "Documents link these people to collecting or recording data", dh)
    d2, mh = [], []
    app_scope = local + by["DT12"]
    for opt, rx, near in (("Mobile app", APP_RE, None),
                          ("ODK / SurveyCTO / KoBo", re.compile(r"\bODK\b|(?i:survey\s*cto|kobo\s*(?:toolbox|collect)?)"), None),
                          ("Paper forms / registers", re.compile(r"(?i)\bpaper[- ]based|paper\s+(?:forms?|registers?)|\bregisters?\s+(?:is|are|will)\s+(?:be\s+)?(?:filled|maintained)|(?:screening|survey|enrolment)\s+(?:form|register)"), None),
                          ("Google Forms", re.compile(r"(?i)\bgoogle\s*forms?\b"), None),
                          ("Phone / IVR", re.compile(r"(?i)\bIVRS?\b|tele-?calling|phone\s+survey"), None),
                          ("WhatsApp", re.compile(r"(?i)\bwhats\s*app\b|व्हाट्सएप"), re.compile(r"(?i)collect|send|share|line[- ]?list|data")),
                          ("Medical devices", re.compile(r"(?i)(?:hand-?held|portable|digital)\s+x-?ray|\bHHX\b|\bTruenat\b"), None)):
        h = regex_hits(app_scope, rx, opt, "channel", 1, near=near)
        if h:
            d2.append(opt)
            mh += h[:1]
    add("D2", d2, "Collection channels named in the programme's own documents", mh)

    # ---- E. storage, G. sharing
    e1, eh = [], []
    for t in lib.terms_in("Storage"):
        h = terms([x for x in t.synonyms if x.lower() not in ("file", "mobile")], t.label, "storage", local, 1)
        if h:
            e1.append(t.label)
            eh += h[:1]
    add("E1", e1, "Storage systems mentioned in the programme's documents", eh)
    g3, gh = [], []
    for opt, rx, near, reject in (
            ("WhatsApp", re.compile(r"(?i)\bwhats\s*app\b|व्हाट्सएप"), SEND, None),
            ("Personal email", re.compile(r"(?i)[\w.]+@(?:gmail|yahoo|hotmail|rediffmail|outlook)\.\w+"), SEND_GMAIL, ADDRESS_LINE),
            ("Personal email", re.compile(r"(?i)\bpersonal\s+e-?mails?\b"), None, None),
            ("Google Drive / Sheets", re.compile(r"(?i)\bgoogle\s+(?:drive|sheets?|spreadsheets?|forms?)\b"), SEND, None),
            ("Pen drive", re.compile(r"(?i)\bpen\s*drives?\b|\bUSB\s+(?:drive|stick)"), None, None),
            ("Official portal (e.g. Ni-kshay)", re.compile(r"(?i)(?:enter|upload|updat|report|record)\w*[^.\n]{0,50}ni-?kshay"), None, None)):
        h = regex_hits(practice, rx, opt, "channel", 2, near=near, reject=reject)
        if h and opt not in g3:
            g3.append(opt)
            gh += h[:2]
    add("G3", g3, "Documents say data is sent or kept this way (check whether it identifies people)", gh)
    out = regex_hits(local, SHARE_OUT, "sharing", "sharing", 1)
    add("G1", "Yes" if out or (S.get("G3") and "G3" in S) else None, "Documents describe data or reports shared with others", out or gh)
    ll, ag = regex_hits(local, LINE_LIST, "line list", "reports", 1), regex_hits(local, AGGREGATE, "aggregate", "reports", 1)
    add("G6", "Both" if ll and ag else "Line lists with identifiers" if ll else "Aggregated only" if ag else None, "Report formats mentioned in documents", ll + ag)
    if "DT09" in present:
        add("G2", "Yes", "A data-sharing agreement was found", [Hit("DT09", "doc", d.name, "-", "Classified as data-sharing agreement") for d in by["DT09"]])
    if by["DT04"]:
        good = [d for d in by["DT04"] if re.search(r"(?i)personal\s+data|data\s+protection|data\s+processing", d.text)]
        add("G5", "All" if len(good) == len(by["DT04"]) else "Some" if good else "None",
            f"{len(good)} of {len(by['DT04'])} vendor contract(s) in the folder mention personal data protection",
            [Hit("DT04", "doc", d.name, "-", "Mentions personal data protection" if d in good else "No personal data clause found") for d in by["DT04"]])
    if "cross_border" in res.flags:
        add("K1", "Yes", "An organisation based outside India has reporting, audit or access rights, or data is held abroad", res.flags["cross_border"])
    if "retention_conflict" in res.flags:
        add("H2", "Yes", "An agreement or document sets a retention period", res.flags["retention_conflict"])
    if "donor_clause_risk" in res.flags:
        add("G4", "No", "The donor agreement has ownership / access clauses that are not limited for personal data", res.flags["donor_clause_risk"])
    for d in by["DT10"]:
        h = [x for x in res.flags.get("retention_conflict", []) if x.doc == d.name]
        add("H1", "Yes – documented" if h else None, "A retention document states a period", h)

    # ---- controls: programme documents first, then organisation policies
    control_docs = [d for d in docs if d.doc_type not in ("DT01", "DT03", "DT13")]
    for q, value, rx, _ in CONTROLS:
        scope = control_docs + (by["DT03"] if q in ("E6", "L3", "L4", "L5") else [])
        if q in ("C8", "J1", "J3", "C6", "C9"):
            scope = [d for d in scope if d.doc_type != "DT04"]
        h = regex_hits(scope, rx, q, "control", 2)
        add(q, value if h else None, "The programme's documents describe this control" if q[0] != "L" and q != "E6" else "Documents mention this", h)
    for q, value, rx, ok in CONTROLS:
        if not ok or q in S:
            continue
        h = regex_hits(policies, rx, q, "policy", 2)
        if h:
            draft = all(any(p.name == x.doc and "[draft]" in p.note for p in policies) for x in h)
            add(q, value, "Organisation policy" + (" (draft, not approved)" if draft else "")
                + ": the rule exists on paper. Confirm that this programme follows it", h)


def is_draft(d: Doc) -> bool:
    head, body = "\n".join(p.text for p in d.pages[:2])[:4000], d.text
    return bool(re.search(r"(?i)\bdraft\b", d.name + " " + head[:600]) or re.search(r"(?i)version\s*[:\-]?\s*0\.\d", head)
                or re.search(r"<\s*(?:name|appr\s*oved|description of\s*change)\s*>|\bdd-mm-\s*yyyy\b", body))
