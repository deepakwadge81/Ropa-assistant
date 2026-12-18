"""Folder scan: read → de-duplicate → classify → evidence → flags → suggestions → contract clause check."""
from __future__ import annotations

import logging
import dataclasses
import re
import shutil
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Callable

from . import evidence as ev
from .config import DEFAULT_MAX_FILE_MB, find_tesseract
from .model import Doc, Hit, ScanResult, Suggestion, now_iso
from .readers import OCR, read_file
from .rules import RuleLibrary

log = logging.getLogger("ropa.scan")
Progress = Callable[[int, int, str], None]

CLASSIFY_THRESHOLD = 3.0
FILENAME_HINTS = [("brief", "DT01"), ("overview", "DT01"), ("concept", "DT01"), ("proposal", "DT01"),
                  ("mou", "DT02"), ("memorandum", "DT02"), ("gsa", "DT03"), ("grant", "DT03"), ("donor", "DT03"),
                  ("contract", "DT04"), ("vendor", "DT04"), ("sow", "DT04"), ("letter", "DT05"), ("approval", "DT05"),
                  ("permission", "DT05"), ("ethic", "DT06"), ("irb", "DT06"), ("questionnaire", "DT07"), ("survey", "DT07"),
                  ("form", "DT07"), ("consent", "DT08"), ("privacy", "DT08"), ("sharing", "DT09"), ("retention", "DT10"),
                  ("sop", "DT11"), ("guideline", "DT11"), ("manual", "DT11"), ("screenshot", "DT12")]
LETTER_MARKERS = re.compile(r"(?im)^\s*(to,?|sub(ject)?\s*[:\-]|ref(erence)?\s*[:\-]|dated?\s*[:\-]?|letter\s*no|no\.\s*[\w/-]+|d\.o\.)|"
                            r"पत्रांक|क्रमांक|दिनांक|विषय|प्रति,|सेवा में|महोदय|yours faithfully|sincerely")
LIVE_PII_THRESHOLD = 20
ENTITY_PATTERNS = {
    "PSMRI": ["Piramal Swasthya Management and Research Institute", "Piramal Swasthya Management & Research Institute",
              "PSMRI", "Piramal Swasthya"],
    "Piramal Foundation": ["Piramal Foundation"],
}
PARTY_TYPE = {"DT02": "Govt", "DT03": "Donor", "DT04": "Vendor"}

# dictionary label -> questionnaire option
B7_MAP = {"TB status / diagnosis": "Health status / test results", "Test result (NAAT, lab)": "Health status / test results",
          "Symptoms": "Health status / test results", "BMI / height / weight": "Health status / test results",
          "Blood pressure / blood sugar": "Health status / test results", "Pregnancy status": "Health status / test results",
          "HIV status": "Health status / test results", "Disability": "Health status / test results",
          "X-ray image": "Images (X-ray, photos)", "Income / assets": "Financial (income, bank)",
          "Bank account": "Financial (income, bank)", "Caste / religion": "Caste / religion"}
G3_MAP = {"WhatsApp": "WhatsApp", "gmail.com": "Personal email", "Google Drive": "Google Drive / Sheets",
          "Pen drive": "Pen drive"}
D2_MAP = {"WhatsApp": "WhatsApp", "Google Drive": None, "ODK": "ODK / SurveyCTO / KoBo", "Paper register": "Paper forms / registers",
          "Laptop": None, "Medical device memory (X-ray, Truenat)": "Medical devices"}
B1_TERMS = [
    ("Beneficiaries / patients", ["patients", "beneficiaries", "presumptive TB", "TB patients", "individuals screened", "मरीज"]),
    ("Household members", ["household members", "households", "family members", "head of the family", "परिवार"]),
    ("Children", ["children", "child", "students", "बच्चों"]),
    ("Community influencers / officials", ["ASHA", "Sahiya", "PRI members", "Panchayat members", "community influencers", "Mitanin"]),
    ("Staff", ["staff data", "employee data", "personnel records"]),
]
D1_TERMS = [
    ("PF staff", ["field team", "project staff", "Piramal staff", "programme team", "camp team"]),
    ("Third-party payroll staff", ["third party pay", "third-party payroll", "HR agency", "manpower agency", "outsourced staff"]),
    ("Fellows / volunteers", ["Gandhi Fellows", "fellows", "volunteers"]),
    ("Government staff", ["ASHA", "ANM", "Community Health Officer", "STS", "STLS", "Medical Officer", "government staff"]),
]
ORG_TERMS = [
    ("Donor / funder", ["Stop TB Partnership", "UNOPS", "USAID", "Global Fund", "Bill & Melinda Gates Foundation", "World Bank", "UNICEF"]),
    ("Government", ["Central TB Division", "Ministry of Health and Family Welfare", "National Health Mission", "State TB Cell",
                    "Ministry of Tribal Affairs"]),
]
PURPOSE_RE = re.compile(r"(?i)\b(?:the\s+)?(?:primary\s+|main\s+)?(?:purpose|objective|aim|goal)\s+of\s+(?:this|the)\s+"
                        r"(?:[\w\s-]{0,25}?)(?:project|programme|program|campaign|abhiyan|abhiyaan)\s+is\s+to\b[^.]{20,240}\.")
RETENTION_RE = re.compile(r"(?i)\b(?:retain\w*|retention|preserv\w*|keep|kept|maintain\w*|stored?)\b[^.]{0,160}?"
                          r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s*(?:\(\d+\)\s*)?(?:years?|months?)\b")
AGE_RE = re.compile(r"(?i)\b(?:aged?|above|below|under|over)\s*(\d{1,2})\s*(?:years|yrs)")
GUIDELINE_RE = re.compile(r"(?i)guideline[s]?[^.]{0,120}(data security|confidentiality|data sharing|privacy)|"
                          r"(data security|confidentiality|data sharing|privacy)[^.]{0,120}guideline")
DONOR_RISK = ["property of the funding source", "shall become the property", "shall be the property", "access to all records",
              "right of access", "shall have access", "title to all"]
HEAD_HH = ["head of the family", "head of family", "head of the household", "household head", "head of household"]
VERBAL = ["verbal consent", "oral consent", "verbally"]


def _syn(t) -> list[str]:
    return t.synonyms


class Scanner:
    def __init__(self, rules: RuleLibrary, tesseract: str | None = None, max_mb: int = DEFAULT_MAX_FILE_MB):
        self.rules = rules
        self.max_mb = max_mb
        self.ocr = OCR(find_tesseract(tesseract))

    # -------------------------------------------------------------- reading
    def list_files(self, folder: Path) -> list[Path]:
        files = []
        for p in sorted(folder.rglob("*")):
            try:
                if p.is_file() and not any(part.startswith(".") for part in p.relative_to(folder).parts):
                    files.append(p)
            except OSError:
                continue
        return files

    def scan(self, folder: str | Path, progress: Progress = lambda i, n, m: None,
             cancel: Callable[[], bool] = lambda: False) -> ScanResult:
        folder = Path(folder)
        res = ScanResult(folder=str(folder), scanned_at=now_iso(), ocr_available=self.ocr.available)
        if self.ocr.error:
            res.warnings.append(self.ocr.error)
        if not self.ocr.available:
            res.warnings.append("OCR is not available: scanned PDFs and images will be listed as not read.")
        if not folder.is_dir():
            res.warnings.append("Folder not found.")
            return res
        files = self.list_files(folder)
        if not files:
            res.warnings.append("The folder is empty. You can still answer the questionnaire.")
        workdir = Path(tempfile.mkdtemp(prefix="ropa_"))
        try:
            seen: dict[str, str] = {}
            for i, f in enumerate(files):
                if cancel():
                    res.warnings.append("Scan cancelled; results are partial.")
                    break
                rel = str(f.relative_to(folder))
                progress(i, len(files), f"Reading {rel}")
                for d in read_file(f, self.ocr, self.max_mb, workdir, rel, cancel=cancel):
                    if d.sha1 and d.sha1 in seen and d.status != "skipped":
                        d.status, d.note, d.pages = "duplicate", f"Same content as {seen[d.sha1]}", []
                    elif d.sha1:
                        seen[d.sha1] = d.name
                    res.docs.append(d)
            progress(len(files), len(files), "Analysing documents")
            self.analyse(res)
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return res

    # -------------------------------------------------------------- analysis
    def analyse(self, res: ScanResult) -> None:
        """Classify and gather evidence. Safe to re-run after the user changes a document type."""
        res.flags, res.states, res.entities, res.suggestions, res.hits, res.clause_checks = {}, {}, {}, {}, [], []
        readable = [d for d in res.docs if d.status in ("ok", "partial") and d.pages]
        for d in readable:
            if not d.type_locked:
                self.classify(d)
            d.contains_live_pii = ev.live_pii_density(d) >= LIVE_PII_THRESHOLD
        evidence_docs = [self._without_template_text(d) for d in readable]
        self._states(res, evidence_docs)
        self._entities(res, evidence_docs)
        self._missing_inputs(res)
        self._flags(res, evidence_docs)
        self._suggest(res, evidence_docs)
        self._clauses(res, evidence_docs)

    def _without_template_text(self, d: Doc) -> Doc:
        """A Pacta Data Flow sheet's header row lists example options ('paper, Google Form, app, … WhatsApp').
        Those words are not evidence, so header lines are removed before searching (edge case E27)."""
        if d.doc_type != "DT13":
            return d
        heads = [f.header.lower()[:22] for f in self.rules.ropa if f.header]
        pages = []
        for p in d.pages:
            keep = [ln for ln in p.text.split("\n") if sum(1 for h in heads if h in ln.lower()) < 3]
            pages.append(dataclasses.replace(p, text="\n".join(keep)))
        return dataclasses.replace(d, pages=pages)

    def classify(self, d: Doc) -> None:
        scores = {}
        name_l = Path(d.name).name.lower()
        for dt in self.rules.doc_types.values():
            if dt.id in ("DT99", "DT13"):
                continue
            s = ev.count(d, dt.keywords + dt.keywords_hi)
            s = s / max(1.0, (len(d.pages) / 5) ** 0.5)          # long documents should not win on volume alone
            s += sum(3 for k in dt.keywords if len(k) > 2 and k.lower() in name_l)
            scores[dt.id] = s
        for hint, dt in FILENAME_HINTS:
            if re.search(rf"(?<![a-z]){hint}", name_l) and dt in scores:
                scores[dt] += 8
        if len(d.pages) <= 4:
            markers = len(LETTER_MARKERS.findall(d.text[:4000]))
            if markers >= 2 and "DT05" in scores:
                scores["DT05"] += 3 + markers
        best, score = max(scores.items(), key=lambda kv: kv[1]) if scores else ("DT99", 0.0)
        if d.ext in (".xlsx", ".xlsm"):
            headers = [f.header.lower()[:25] for f in self.rules.ropa]
            txt = d.text.lower()
            if sum(1 for h in headers if h and h in txt) >= 10:
                best, score = "DT13", 99.0
        d.doc_type = best if score >= CLASSIFY_THRESHOLD else "DT99"
        d.type_score = round(score, 1)

    def _states(self, res: ScanResult, docs: list[Doc]) -> None:
        states = self.rules.terms_in("Indian states")
        found: dict[str, set] = defaultdict(set)
        for d in docs:
            for t in states:
                if self._state_mentioned(d, t):
                    found[t.label].add(d.name)
        res.states = {k: sorted(v) for k, v in sorted(found.items())}
        core = {d.name for d in docs if d.doc_type in ("DT02", "DT03", "DT05", "DT13")}
        res.entities["_suggested_states"] = sorted(s for s, ds in res.states.items() if set(ds) & core)
        # conflict: a filled Data Flow sheet lists states that letters do not mention (or the reverse)
        sheets = [d for d in docs if d.doc_type == "DT13"]
        letters = [d for d in docs if d.doc_type in ("DT02", "DT05")]
        if sheets and letters:
            in_sheet = {s for s, ds in res.states.items() if any(x.name in ds for x in sheets)}
            in_letters = {s for s, ds in res.states.items() if any(x.name in ds for x in letters)}
            only_sheet, only_letters = in_sheet - in_letters, in_letters - in_sheet
            if only_sheet or only_letters:
                msg = []
                if only_sheet:
                    msg.append("in the filled sheet but no letter: " + ", ".join(sorted(only_sheet)))
                if only_letters:
                    msg.append("in letters but not the filled sheet: " + ", ".join(sorted(only_letters)))
                res.flags["state_conflict"] = [Hit("state_conflict", "conflict", sheets[0].name, "-", "; ".join(msg))]

    @staticmethod
    def _state_mentioned(d: Doc, term) -> bool:
        """A real mention of the state, not an office address ('Guwahati – 781 021 Assam, INDIA') or 'New Delhi'."""
        for page in d.pages:
            text = page.text
            for syn in term.synonyms:
                for m in ev.pattern(syn).finditer(text):
                    before, after = text[max(0, m.start() - 45):m.start()], text[m.end():m.end() + 45]
                    if term.label == "Delhi" and re.search(r"new\s*$", before, re.I):
                        continue
                    if re.search(r"(?<!\d)\d{3}\s?\d{3}(?!\d)", before + " " + after) or re.match(r"\s*,?\s*india\b", after, re.I):
                        continue                                   # postal address
                    return True
        return False

    def _entities(self, res: ScanResult, docs: list[Doc]) -> None:
        for ent, pats in ENTITY_PATTERNS.items():
            names = [d.name for d in docs if ev.find(d, pats, ent, "entity", limit=1)]
            if names:
                res.entities[ent] = names
        formal = [d for d in docs if d.doc_type in ("DT02", "DT03", "DT05")]
        hits = {}
        for ent, pats in ENTITY_PATTERNS.items():
            for d in formal:
                h = ev.find(d, pats, ent, "entity", limit=1)
                if h:
                    hits.setdefault(ent, h[0])
        if len(hits) > 1:
            res.flags["entity_mismatch"] = list(hits.values())

    def _missing_inputs(self, res: ScanResult) -> None:
        present = res.doc_types_present()
        res.missing_inputs = [dt.id for dt in self.rules.doc_types.values() if dt.required and dt.id not in present]
        if res.missing_inputs:
            res.flags["missing_inputs"] = [Hit("missing_inputs", "inputs", "-", "-",
                                               "Missing: " + ", ".join(self.rules.doc_types[x].name for x in res.missing_inputs))]

    def _flags(self, res: ScanResult, docs: list[Doc]) -> None:
        # donor clauses
        for d in [x for x in docs if x.doc_type == "DT03"]:
            h = [x for x in ev.find(d, DONOR_RISK, "donor_clause_risk", "clause", limit=6) if not x.negated]
            if h:
                res.flags.setdefault("donor_clause_risk", []).extend(h)
        # cross-border
        cb = []
        for d in docs:
            for t in self.rules.terms_in("Cross-border"):
                cb += [x for x in ev.find(d, t.synonyms, t.label, "cross_border", limit=2) if not x.negated]
        if cb:
            res.flags["cross_border"] = cb[:10]
        # retention conflict
        rh = []
        for d in docs:
            for p in d.pages:
                for m in RETENTION_RE.finditer(p.text or ""):
                    rh.append(Hit("retention", "retention", d.name, p.label, ev.snippet(p.text, m.start(), m.end()),
                                  ev.negated(p.text, m.start()), ev.proposed(p.text, m.start(), m.end())))
        rh = [x for x in rh if not x.negated]
        if rh:
            res.flags["retention_conflict"] = rh[:10]
        # guidelines referenced in government letters but no SOP / guideline document provided
        if "DT11" not in res.doc_types_present():
            gh = []
            for d in [x for x in docs if x.doc_type in ("DT05", "DT02")]:
                for p in d.pages:
                    m = GUIDELINE_RE.search(p.text or "")
                    if m:
                        gh.append(Hit("guideline_reference", "guideline", d.name, p.label, ev.snippet(p.text, m.start(), m.end())))
            if gh:
                res.flags["guideline_reference"] = gh[:5]
        # risky channels (for report evidence)
        for d in docs:
            for t in self.rules.terms_in("Risky channels"):
                res.hits += ev.find(d, t.synonyms, t.label, "channel", limit=3)

    def _suggest(self, res: ScanResult, docs: list[Doc]) -> None:
        S = res.suggestions
        present = res.doc_types_present()
        by_type = defaultdict(list)
        for d in docs:
            by_type[d.doc_type].append(d)

        def all_hits(terms, key, cat, scope=None, limit=3):
            out = []
            for d in (scope if scope is not None else docs):
                out += ev.find(d, terms, key, cat, limit=limit)
            return out

        if "DT02" in present:
            S["A4"] = Suggestion("Yes – available", "A government agreement / MoU was found in the folder",
                                 [Hit("DT02", "doc", d.name, "-", "Classified as MoU / agreement with government") for d in by_type["DT02"]][:3])
        if "DT06" in present:
            S["A6"] = Suggestion("Yes – approved", "An ethics / IRB approval document was found",
                                 [Hit("DT06", "doc", d.name, "-", "Classified as ethics / IRB approval") for d in by_type["DT06"]][:3])
        letters = by_type["DT05"] + by_type["DT02"]
        levels, lh = [], []
        for lvl, terms in (("Central", ["Central TB Division", "Ministry of Health", "MoHFW", "Government of India"]),
                           ("State", ["State TB", "State Health", "Commissioner", "Directorate", "Principal Secretary", "Mission Director"]),
                           ("District", ["District", "DTO", "CMHO", "Collector", "CDM", "Chief Medical"])):
            h = all_hits(terms, lvl, "approval", letters, 1)
            if h:
                levels.append(lvl)
                lh += h[:1]
        if levels:
            S["A7"] = Suggestion(levels, "Government letters mention these levels", lh)
        if res.entities:
            pref = None
            for d in by_type["DT03"] + by_type["DT02"]:
                for ent, pats in ENTITY_PATTERNS.items():
                    if ev.find(d, pats, ent, "entity", limit=1):
                        pref = ent
                        break
                if pref:
                    break
            pref = pref or max(res.entities, key=lambda k: len(res.entities[k]))
            S["A2"] = Suggestion("PSMRI" if pref == "PSMRI" else "Piramal Foundation", "Entity named in agreements / letters",
                                 res.flags.get("entity_mismatch", [])[:2])
        # children
        ch = [h for h in all_hits(self.rules.terms_in("Children")[0].synonyms if self.rules.terms_in("Children") else [], "children", "children")
              if not h.negated]
        for t in self.rules.terms_in("Children")[1:]:
            ch += [h for h in all_hits(t.synonyms, "children", "children") if not h.negated]
        for d in docs:
            for p in d.pages:
                for m in AGE_RE.finditer(p.text or ""):
                    try:
                        if int(m.group(1)) < 18:
                            ch.append(Hit("children", "age", d.name, p.label, ev.snippet(p.text, m.start(), m.end())))
                    except ValueError:
                        pass
        if ch:
            S["B3"] = Suggestion("Yes", "Documents mention children, students or ages under 18", ch[:5])
            S["B2"] = Suggestion("Both", "Documents mention children as well as adults", ch[:2])
        # data fields (forms, app documents, filled sheet)
        forms = by_type["DT07"] + by_type["DT12"] + by_type["DT13"] + by_type["DT08"]
        if forms:
            sel, hh = [], []
            for t in self.rules.terms_in("Personal data"):
                h = [x for x in all_hits(t.synonyms, t.label, "field", forms, 1) if not x.negated]
                if h:
                    sel.append(t.label)
                    hh += h
            if sel:
                S["B5"] = Suggestion(sel, "Fields found in forms / data sheets", hh[:8])
        sens, sh = set(), []
        not_contracts = [d for d in docs if d.doc_type not in ("DT03", "DT04")]
        for t in self.rules.terms_in("Sensitive"):
            # grant and vendor contracts talk about the grantee's own bank account, not beneficiaries' finances
            scope = not_contracts if B7_MAP.get(t.label) == "Financial (income, bank)" else None
            h = [x for x in all_hits(t.synonyms, t.label, "sensitive", scope, 1) if not x.negated]
            if h and t.label in B7_MAP:
                sens.add(B7_MAP[t.label])
                sh += h[:1]
        if any(ev.find(d, ["Aadhaar", "आधार"], "aadhaar", "id", 1) for d in docs):
            sens.add("ID numbers (Aadhaar etc.)")
        if sens:
            S["B7"] = Suggestion(sorted(sens), "Sensitive data terms found in documents", sh[:6])
        # consent
        if "DT08" in present:
            S["C1"] = Suggestion("Written", "A notice / consent form was found", [Hit("DT08", "doc", d.name, "-", "Classified as notice / consent form") for d in by_type["DT08"]][:3])
        h = [x for x in all_hits(HEAD_HH, "head_hh", "consent") if not x.negated]
        if h:
            S["C5"] = Suggestion("Head of household only", "Documents say consent is taken from the head of the family", h[:3])
        h = [x for x in all_hits(VERBAL, "verbal", "consent") if not x.negated]
        if h:
            S["C6"] = Suggestion("Verbal only – not recorded", "Documents mention verbal consent", h[:3])
        # channels / storage
        g3, gh = set(), []
        d2, dh = set(), []
        for t in self.rules.terms_in("Risky channels"):
            h = [x for x in all_hits(t.synonyms, t.label, "channel") if not x.negated]
            if h:
                for k, v in G3_MAP.items():
                    if t.label.startswith(k.split(".")[0]) or k.lower() in t.label.lower():
                        g3.add(v)
                if t.label.startswith("WhatsApp"):
                    d2.add("WhatsApp")
                    dh += h[:1]
                if "Google" in t.label:
                    gf = [x for x in h if re.search(r"(?i)\bgoogle\s*forms?\b", x.snippet)]   # not 'inform' / 'form an integral part'
                    if gf:
                        d2.add("Google Forms")
                        dh += gf[:1]
                gh += h[:2]
        if g3:
            S["G3"] = Suggestion(sorted(g3), "Documents mention these channels (check whether identifiable data is sent this way)", gh[:6])
        e1, eh = [], []
        for t in self.rules.terms_in("Storage"):
            h = [x for x in all_hits(t.synonyms, t.label, "storage") if not x.negated]
            if h:
                e1.append(t.label)
                eh += h[:1]
                for k, v in D2_MAP.items():
                    if v and t.label.startswith(k):
                        d2.add(v)
                        dh += h[:1]
        if e1:
            S["E1"] = Suggestion(e1, "Storage systems mentioned in documents", eh[:6])
        if d2:
            S["D2"] = Suggestion(sorted(d2), "Collection methods mentioned in documents", dh[:6])
        # who the data is about / who collects it / purpose (v1.1: fills more ROPA columns from documents, requirement 1.2)
        programme_docs = by_type["DT01"] + by_type["DT02"] + by_type["DT03"] + by_type["DT05"] + by_type["DT07"] + by_type["DT08"]
        b1, b1h = [], []
        for opt, terms in B1_TERMS:
            h = [x for x in all_hits(terms, opt, "principal", programme_docs, 1) if not x.negated]
            if h:
                b1.append(opt)
                b1h += h[:1]
        if b1 and "B1" not in S:
            S["B1"] = Suggestion(b1, "Documents describe these groups of people", b1h[:6])
        d1, d1h = [], []
        local_docs = [d for d in programme_docs if d.doc_type != "DT01"]      # a national brief describes the scheme, not who collects here
        for opt, terms in D1_TERMS:
            h = [x for x in all_hits(terms, opt, "collector", local_docs, 1) if not x.negated]
            if h:
                d1.append(opt)
                d1h += h[:1]
        if d1 and "D1" not in S:
            S["D1"] = Suggestion(d1, "Documents mention who collects or records the data", d1h[:6])
        for d in by_type["DT03"] + by_type["DT05"] + by_type["DT02"] + by_type["DT01"]:
            for page in d.pages:
                m = PURPOSE_RE.search(page.text)
                if m:
                    sentence = re.sub(r"\s+", " ", m.group(0)).strip()[:240]
                    S.setdefault("A1", Suggestion(f"{sentence} (from {Path(d.name).name}, to be edited)",
                                                  "Purpose stated in the documents",
                                                  [Hit("purpose", "purpose", d.name, page.label, ev.mask(sentence))]))
                    break
            if "A1" in S:
                break
        parts, ph = [], []
        for role, names in ORG_TERMS:
            found = []
            for nm in names:
                h = all_hits([nm], nm, "org", local_docs, 1)
                if h:
                    found.append(nm)
                    ph += h[:1]
            if found:
                parts.append(f"{role}: {', '.join(found)}")
        if parts and "A8" not in S:
            S["A8"] = Suggestion("; ".join(parts) + " (from documents, to be edited)", "Organisations named in the documents", ph[:6])
        if "cross_border" in res.flags:
            S["K1"] = Suggestion("Yes", "Documents mention organisations or locations outside India", res.flags["cross_border"][:4])
        if "retention_conflict" in res.flags:
            S["H2"] = Suggestion("Yes", "An agreement or document sets a retention period", res.flags["retention_conflict"][:3])
        if "donor_clause_risk" in res.flags:
            S["G4"] = Suggestion("No", "The donor agreement has ownership / access clauses that are not limited for personal data",
                                 res.flags["donor_clause_risk"][:4])

    def _clauses(self, res: ScanResult, docs: list[Doc]) -> None:
        for d in docs:
            party = PARTY_TYPE.get(d.doc_type)
            if not party:
                continue
            for c in self.rules.clauses:
                if not any(party.lower() in a.lower() for a in c.applies):
                    continue
                h = [x for x in ev.find(d, c.keywords, c.id, "clause", limit=2) if not x.negated]
                res.clause_checks.append({"doc": d.name, "party": party, "clause": c.id, "name": c.name,
                                          "status": "Found – check wording" if h else "Not found",
                                          "page": h[0].page if h else "", "snippet": h[0].snippet if h else "",
                                          "dpdp": c.dpdp, "gap": c.gap})
