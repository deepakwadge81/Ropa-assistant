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
from . import suggest as sg
from .config import DEFAULT_MAX_FILE_MB, find_tesseract
from .model import Doc, Hit, ScanResult, now_iso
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
PARTY_TYPE = {"DT02": "Govt", "DT03": "Donor", "DT04": "Vendor"}
RETENTION_RE = re.compile(r"(?i)\b(?:retain\w*|retention|preserv\w*|keep|kept|maintain\w*|stored?)\b[^.]{0,160}?"
                          r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s*(?:\(\d+\)\s*)?(?:years?|months?)\b")
GUIDELINE_RE = re.compile(r"(?i)guideline[s]?[^.]{0,120}(data security|confidentiality|data sharing|privacy)|"
                          r"(data security|confidentiality|data sharing|privacy)[^.]{0,120}guideline")
DONOR_RISK = ["property of the funding source", "shall become the property", "shall be the property", "access to all records",
              "right of access", "shall have access", "title to all"]
# lines that carry an organisation's name but say nothing about who implements (e-mail footers, web addresses)
FOOTER = re.compile(r"(?i)originated\s+(?:from\s+)?outside|do\s+not\s+click\s+links|this\s+e-?mail|www\.|https?://|disclaimer")
SIMILAR_ENTITY = re.compile(r"(?i)Piramal\s+Foundation\s+for\s+Education\s+Leadership")


# instructions inside square brackets in a blank or half-filled template, e.g. "[Describe how consent is obtained …]"
PLACEHOLDER = re.compile(r"(?i)\[\s*(?=(?:describe|state|list|set out|insert|enter|specify|mention|add|explain|provide|fill|write|action title|"
                         r"additional risk|data set|programme name|program name|short description|name of)\b|[^\[\]]{0,400}?\be\.g\.)[^\[\]]{4,900}\]")
BLANK_NOTE = "Blank template – not used as evidence"


def _without_placeholders(d: Doc) -> tuple[Doc, bool]:
    """The document without template instructions, and whether only the template's headings are left.
    Text that somebody filled in is always kept."""
    text = d.text
    if not PLACEHOLDER.search(text):
        return d, False
    pages = [dataclasses.replace(p, text=PLACEHOLDER.sub(" ", p.text)) for p in d.pages]
    longest = max((len(ln.split()) for p in pages for ln in p.text.split("\n")), default=0)
    return dataclasses.replace(d, pages=pages), len(PLACEHOLDER.findall(text)) >= 5 and longest < 9


def _body(text: str) -> str:
    """Text without e-mail footers (the line that carries one, and the line it wraps on to)."""
    out, skip = [], False
    for ln in (text or "").split("\n"):
        if FOOTER.search(ln):
            skip = True
            continue
        if not (skip and len(ln) < 120):
            out.append(ln)
        skip = False
    return SIMILAR_ENTITY.sub(" ", "\n".join(out))


class Scanner:
    def __init__(self, rules: RuleLibrary, tesseract: str | None = None, max_mb: int = DEFAULT_MAX_FILE_MB,
                 policies: list[Doc] | None = None):
        self.rules = rules
        self.policies = policies or []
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

    def scan(self, folder: str | Path | None, progress: Progress = lambda i, n, m: None,
             cancel: Callable[[], bool] = lambda: False, extra: list[str] | None = None) -> ScanResult:
        """Read a folder, a list of single files, or both."""
        extra = [Path(x) for x in (extra or [])]
        folder = Path(folder) if folder else None
        res = ScanResult(folder=str(folder or ""), scanned_at=now_iso(), ocr_available=self.ocr.available)
        if self.ocr.error:
            res.warnings.append(self.ocr.error)
        if not self.ocr.available:
            res.warnings.append("OCR is not available: scanned PDFs and images will be listed as not read.")
        files: list[tuple[Path, str]] = []
        if folder and folder.is_dir():
            files = [(f, str(f.relative_to(folder))) for f in self.list_files(folder)]
        elif folder:
            res.warnings.append("Folder not found.")
            if not extra:
                return res
        used = {f.resolve() for f, _ in files}
        names = {n for _, n in files}
        for x in extra:
            if not x.is_file():
                res.warnings.append(f"File not found: {x.name}")
            elif x.resolve() not in used:
                used.add(x.resolve())
                name, k = x.name, 2
                while name in names:
                    name, k = f"{x.stem} ({k}){x.suffix}", k + 1
                names.add(name)
                files.append((x, name))
        if not files:
            res.warnings.append("The folder is empty. You can still answer the questionnaire.")
        workdir = Path(tempfile.mkdtemp(prefix="ropa_"))
        try:
            seen: dict[str, str] = {}
            for i, (f, rel) in enumerate(files):
                if cancel():
                    res.warnings.append("Scan cancelled; results are partial.")
                    break
                progress(i, len(files), f"Reading {rel}")
                for d in read_file(f, self.ocr, self.max_mb, workdir, rel, cancel=cancel):
                    if d.sha1 and d.sha1 in seen and d.status != "skipped":
                        d.status, d.note, d.pages = "duplicate", f"Same content as {seen[d.sha1]}", []
                    elif d.sha1:
                        seen[d.sha1] = d.name
                    if d.ext in (".xlsx", ".xlsm") and d.status in ("ok", "partial"):
                        d.rows = self._sheet_rows(Path(d.path))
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
        res.state_hits, res.programme = {}, {}
        res.policies = [p.name + (" (draft)" if "[draft]" in p.note else "") for p in self.policies]
        readable = [d for d in res.docs if d.status in ("ok", "partial") and d.pages]
        evidence_docs = []
        for d in readable:
            clean, blank = _without_placeholders(d)
            if d.note == BLANK_NOTE and not blank:
                d.note = ""
            if not d.type_locked:
                self.classify(d)
                if blank:
                    d.doc_type = "DT99"
            if blank:
                d.note = d.note or BLANK_NOTE
            d.contains_live_pii = ev.live_pii_density(d) >= LIVE_PII_THRESHOLD
            clean = dataclasses.replace(clean, doc_type=d.doc_type, contains_live_pii=d.contains_live_pii)
            evidence_docs.append(self._without_template_text(clean))
        res.programme = {"programme": sg.programme_name(evidence_docs, res.folder),
                         "function": sg.programme_function(self.rules, evidence_docs)}
        row = sg.data_flow_row(evidence_docs, [x.value for x in res.programme["programme"] if not x.reason.startswith("Row of")], res.folder)
        # a filled sheet can hold rows for other programmes: only this programme's row is evidence
        evidence_docs = [dataclasses.replace(d, pages=[dataclasses.replace(d.pages[0], label=f"row {row[1]}", text=" | ".join(row[2]))]
                                             if row and row[0].name == d.name else []) if d.doc_type == "DT13" and d.rows else d
                         for d in evidence_docs]
        self._states(res, evidence_docs)
        self._entities(res, evidence_docs)
        self._missing_inputs(res)
        self._flags(res, evidence_docs)
        sg.suggest(self.rules, res, evidence_docs, self.policies, row)
        self._clauses(res, evidence_docs)
        have = res.doc_types_present()
        # a template's own headings ("Data Retention", "Breach Notification") do not mean that the document was supplied
        forms = {d.name for d in readable if len(PLACEHOLDER.findall(d.text)) >= 5}
        pool = [d for d in evidence_docs if d.doc_type != "DT01" and d.name not in forms] + [p for p in self.policies if "[draft]" not in p.note]
        res.supplied = [r.id for r in self.rules.requests
                        if set(r.doc_types) & have or (r.terms and any(not h.negated for d in pool for h in ev.find(d, r.terms, r.id, "request", 2)))]

    def _without_template_text(self, d: Doc) -> Doc:
        """A 19-column data flow sheet's header row lists example options ('paper, Google Form, app, … WhatsApp').
        Those words are not evidence, so header lines are removed before searching (edge case E27)."""
        if d.doc_type != "DT13":
            return d
        heads = [f.header.lower()[:22] for f in self.rules.ropa if f.header]
        pages = []
        for p in d.pages:
            keep = [ln for ln in p.text.split("\n") if sum(1 for h in heads if h in ln.lower()) < 3]
            pages.append(dataclasses.replace(p, text="\n".join(keep)))
        return dataclasses.replace(d, pages=pages)

    def _sheet_rows(self, path: Path) -> list[list[str]]:
        """Data rows of a filled 19-column data flow sheet; [] for any other workbook."""
        from openpyxl import load_workbook
        heads = [f.header.lower()[:22] for f in sorted(self.rules.ropa, key=lambda x: x.col)]
        try:
            wb = load_workbook(path, read_only=True, data_only=True)
        except Exception:  # noqa: BLE001
            return []
        try:
            for ws in wb.worksheets:
                order, rows = None, []
                for r in ws.iter_rows(max_row=400, max_col=60, values_only=True):
                    vals = ["" if v is None else str(v).strip() for v in r]
                    if order is None:
                        low = [re.sub(r"\s+", " ", v.lower()) for v in vals]
                        pos = [next((i for i, v in enumerate(low) if v.startswith(h)), None) for h in heads]
                        if sum(p is not None for p in pos) >= 15:
                            order = pos
                    elif any(vals):
                        rows.append([vals[p] if p is not None and p < len(vals) else "" for p in order])
                if order is not None:
                    return rows
            return []
        except Exception:  # noqa: BLE001
            return []
        finally:
            wb.close()

    def load_policies(self, folder: str | Path) -> list[Doc]:
        """Organisation policies: read once, used as supporting evidence for every programme."""
        res = self.scan(folder)
        out = [_without_placeholders(d)[0] for d in res.docs if d.status in ("ok", "partial") and d.pages and d.note != BLANK_NOTE]
        for d in out:
            d.note = ("[draft] " if sg.is_draft(d) else "") + "Organisation policy"
        return out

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
        found: dict[str, list[Hit]] = defaultdict(list)
        for d in docs:
            for t in self.rules.terms_in("Indian states"):
                h = self._state_hit(d, t)
                if h:
                    found[t.label].append(h)
        res.state_hits = dict(sorted(found.items()))
        res.states = {k: sorted({h.doc for h in v}) for k, v in res.state_hits.items()}
        # ticked by default only when an agreement, a letter or the programme's own sheet names the state;
        # a national brief lists many states where the programme does not work
        core = {d.name for d in docs if d.doc_type in ("DT02", "DT03", "DT05", "DT13")}
        res.entities["_suggested_states"] = sorted(s for s, ds in res.states.items() if set(ds) & core)
        # conflict: a filled Data Flow sheet lists states that letters do not mention (or the reverse)
        sheets = [d for d in docs if d.doc_type == "DT13"]
        letters = [d for d in docs if d.doc_type in ("DT02", "DT05")]
        if sheets and letters:
            in_sheet = {s for s, ds in res.states.items() if any(x.name in ds for x in sheets)}
            in_letters = {s for s, ds in res.states.items() if any(x.name in ds for x in letters)}
            only_sheet, only_letters = in_sheet - in_letters, in_letters - in_sheet
            if in_sheet and (only_sheet or only_letters):
                msg = []
                if only_sheet:
                    msg.append("in the filled sheet but no letter: " + ", ".join(sorted(only_sheet)))
                if only_letters:
                    msg.append("in letters but not the filled sheet: " + ", ".join(sorted(only_letters)))
                res.flags["state_conflict"] = [Hit("state_conflict", "conflict", sheets[0].name, "-", "; ".join(msg))]

    @classmethod
    def _state_mentioned(cls, d: Doc, term) -> bool:
        return cls._state_hit(d, term) is not None

    @staticmethod
    def _state_hit(d: Doc, term) -> Hit | None:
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
                    return Hit(term.label, "state", d.name, page.label, ev.snippet(text, m.start(), m.end()))
        return None

    def _entities(self, res: ScanResult, docs: list[Doc]) -> None:
        clean = [dataclasses.replace(d, pages=[dataclasses.replace(p, text=_body(p.text))
                                               for p in d.pages]) for d in docs]
        formal = [d for d in clean if d.doc_type in ("DT02", "DT03", "DT05")]
        hits = {}
        for t in self.rules.terms_in("Implementing entities"):
            names = [d.name for d in clean if ev.find(d, t.synonyms, t.label, "entity", limit=1)]
            if names:
                res.entities[t.label] = names
            for d in formal:
                h = ev.find(d, t.synonyms, t.label, "entity", limit=1)
                if h:
                    hits.setdefault(t.label, h[0])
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
        # cross-border: a foreign body matters when it has reporting, audit or access rights, or data is held abroad
        near = re.compile(r"(?i)report|audit|access|records?|share|data|submit|property|store|host|server")
        cb = []
        for d in [x for x in docs if x.doc_type != "DT01"]:
            for t in self.rules.terms_in("Cross-border"):
                cb += [x for x in ev.find(d, t.synonyms, t.label, "cross_border", limit=4) if not x.negated and near.search(x.snippet)][:2]
        if cb:
            res.flags["cross_border"] = cb[:10]
        # retention conflict
        rh = []
        for d in [x for x in docs if x.doc_type not in ("DT01", "DT13")]:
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
