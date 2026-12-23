"""Loads and validates the Excel rule library. Rule logic uses a tiny, safe language (no eval)."""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path

from openpyxl import load_workbook

DONT_KNOW = "Don't know"
ALLOWED_FUNCS = {"is_", "sel", "lacks", "starts", "unknown", "doc", "flag"}
REQUIRED_SHEETS = ["1_Doc_Types", "2_ROPA_Fields", "3_Questionnaire", "4_Gap_Rules", "5_DPIA_Map",
                   "6_Dictionaries", "7_Contract_Clauses"]


class RuleLibraryError(Exception):
    def __init__(self, problems: list[str]):
        super().__init__("; ".join(problems[:5]))
        self.problems = problems


@dataclass
class DocType:
    id: str
    name: str
    keywords: list[str]
    keywords_hi: list[str]
    required: bool
    required_text: str


@dataclass
class Question:
    id: str
    section: str
    text: str
    kind: str          # single | multi | text
    options: list[str]
    prefill_hint: str
    ropa_cols: str
    gap_rules: str
    dpia: str


@dataclass
class GapRule:
    id: str
    stage: str
    title: str
    trigger_text: str
    evidence_text: str
    dpdp: str
    risk: str
    recommendation: str
    dpia_link: str
    logic: ast.Expression
    confirm: ast.Expression
    downgrade: ast.Expression | None
    logic_src: str = ""
    confirm_src: str = ""
    downgrade_src: str = ""
    questions: set[str] = field(default_factory=set)
    likely: ast.Expression | None = None      # an unanswered check counts as a likely gap when this is true
    ask_dpo: ast.Expression | None = None     # the open point needs a decision by the DPO


@dataclass
class RopaField:
    col: int
    header: str
    definition: str
    default: str
    questions: str


@dataclass
class RiskLevel:
    level: str
    meaning: str
    colour: str
    applied: str


DEFAULT_LEVELS = [
    RiskLevel("Severe", "High gap involving sensitive personal data (health, IDs, financial, children)", "7F1D1D", ""),
    RiskLevel("High", "Identifiable personal data exposed or processed without a basis", "BF4E14", ""),
    RiskLevel("Medium", "Control or document missing; limited exposure", "F1A984", ""),
    RiskLevel("Low", "Good-practice or record-keeping gap", "FAE2D6", ""),
    RiskLevel("No risk / Compliant", "Rule does not fire", "FFFFFF", ""),
]


@dataclass
class DpiaItem:
    id: str
    section: str
    text: str
    source: str
    mode: str


@dataclass
class Clause:
    id: str
    name: str
    applies: list[str]
    keywords: list[str]
    dpdp: str
    gap: str


@dataclass
class DocRequest:
    id: str
    document: str
    doc_types: list[str]
    terms: list[str]
    rules: list[str]
    why: str
    holder: str


@dataclass
class Term:
    category: str
    label: str          # first English synonym, used as option label
    synonyms: list[str]  # English + Hindi search forms


class RuleLibrary:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.problems: list[str] = []
        self.doc_types: dict[str, DocType] = {}
        self.questions: dict[str, Question] = {}
        self.rules: dict[str, GapRule] = {}
        self.ropa: list[RopaField] = []
        self.dpia: list[DpiaItem] = []
        self.clauses: list[Clause] = []
        self.terms: list[Term] = []
        self.requests: list[DocRequest] = []
        self.version = ""
        self.risk_levels: list[RiskLevel] = list(DEFAULT_LEVELS)
        self.severe_if: ast.Expression | None = None
        self.severe_if_src = ""
        self._load()

    # ---------------------------------------------------------------- helpers
    @staticmethod
    def _rows(ws, first_header: str):
        rows = list(ws.iter_rows(values_only=True))
        for i, r in enumerate(rows):
            if r and str(r[0] or "").strip() == first_header:
                headers = [str(h or "").strip() for h in r]
                out = []
                for rr in rows[i + 1:]:
                    if rr is None or all(v in (None, "") for v in rr):
                        continue
                    out.append({headers[j]: ("" if v is None else str(v).strip()) for j, v in enumerate(rr) if j < len(headers)})
                return headers, out
        raise RuleLibraryError([f"Sheet '{ws.title}': header '{first_header}' not found"])

    @staticmethod
    def _split(s: str) -> list[str]:
        return [x.strip() for x in s.replace("\n", ";").split(";") if x.strip() and x.strip() != "—"]

    def _compile(self, src: str, where: str) -> ast.Expression:
        src = (src or "").strip() or "False"
        try:
            tree = ast.parse(src, mode="eval")
        except SyntaxError as e:
            self.problems.append(f"{where}: cannot read logic '{src}' ({e.msg})")
            return ast.parse("False", mode="eval")
        for node in ast.walk(tree):
            ok = isinstance(node, (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not,
                                   ast.Call, ast.Name, ast.Load, ast.Constant))
            if not ok:
                self.problems.append(f"{where}: '{type(node).__name__}' is not allowed in rule logic")
                return ast.parse("False", mode="eval")
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in ALLOWED_FUNCS:
                    self.problems.append(f"{where}: unknown function in '{src}'")
                    return ast.parse("False", mode="eval")
                if node.keywords:
                    self.problems.append(f"{where}: keyword arguments not allowed")
                for a in node.args:
                    if not (isinstance(a, ast.Constant) and isinstance(a.value, str)):
                        self.problems.append(f"{where}: arguments must be text in quotes")
                        return ast.parse("False", mode="eval")
            if isinstance(node, ast.Name) and node.id not in ALLOWED_FUNCS and node.id not in ("True", "False"):
                self.problems.append(f"{where}: unknown name '{node.id}'")
                return ast.parse("False", mode="eval")
            if isinstance(node, ast.Constant) and not isinstance(node.value, (str, bool)):
                self.problems.append(f"{where}: only text and True/False allowed")
                return ast.parse("False", mode="eval")
        return tree

    @staticmethod
    def referenced_questions(tree: ast.Expression) -> set[str]:
        out = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.func.id in ("is_", "sel", "lacks", "starts", "unknown") and node.args:
                out.add(node.args[0].value)
        return out

    # ---------------------------------------------------------------- load
    def _load(self) -> None:
        if not self.path.is_file():
            raise RuleLibraryError([f"Rule library not found: {self.path}"])
        try:
            wb = load_workbook(self.path, read_only=True, data_only=True)
        except Exception as e:  # noqa: BLE001
            raise RuleLibraryError([f"Cannot open rule library: {e}"])
        missing = [s for s in REQUIRED_SHEETS if s not in wb.sheetnames]
        if missing:
            raise RuleLibraryError([f"Missing sheet(s): {', '.join(missing)}"])

        if "README" in wb.sheetnames:
            for r in wb["README"].iter_rows(max_row=3, values_only=True):
                if r and r[0] and "Draft v" in str(r[0]):
                    self.version = str(r[0]).split("·")[0].strip()

        _, rows = self._rows(wb["1_Doc_Types"], "ID")
        for r in rows:
            dt = DocType(r["ID"], r.get("Document type", ""), self._split(r.get("Identification keywords (English)", "")),
                         self._split(r.get("Identification keywords (Hindi)", "")),
                         r.get("Required input?", "").lower().startswith("required"), r.get("Required input?", ""))
            if dt.id in self.doc_types:
                self.problems.append(f"Duplicate document type {dt.id}")
            self.doc_types[dt.id] = dt

        _, rows = self._rows(wb["6_Dictionaries"], "Category")
        for r in rows:
            en = r.get("Term (English, ';' = synonyms)", "")
            hi = r.get("Hindi", "")
            label = en.split(";")[0].strip()
            syn = []
            for part in self._split(en):
                syn += [p.strip() for p in part.split(" / ") if p.strip()]
            syn += [h for h in self._split(hi)]
            self.terms.append(Term(r["Category"], label, syn))

        _, rows = self._rows(wb["3_Questionnaire"], "Q ID")
        for r in rows:
            at = r.get("Answer type", "").lower()
            kind = "multi" if at.startswith("multi") else ("text" if at.startswith("text") else "single")
            opts_s = r.get("Options", "")
            if opts_s.startswith("See 6_Dictionaries"):
                cat = opts_s.split("›")[-1].strip()
                opts = [t.label for t in self.terms if t.category.lower().startswith(cat.lower())] + ["Other (please specify)"]
            else:
                opts = self._split(opts_s)
            if kind != "text" and not opts:
                self.problems.append(f"Question {r['Q ID']}: no options")
            q = Question(r["Q ID"], r.get("Section", ""), r.get("Question", ""), kind, opts,
                         r.get("Pre-fill evidence (what the scan looks for)", ""), r.get("Feeds ROPA col", ""),
                         r.get("Feeds gap rules", ""), r.get("Feeds DPIA Q", ""))
            if q.id in self.questions:
                self.problems.append(f"Duplicate question {q.id}")
            self.questions[q.id] = q

        _, rows = self._rows(wb["4_Gap_Rules"], "Rule ID")
        for r in rows:
            rid = r["Rule ID"]
            lg = r.get("Logic (app)", "")
            cf = r.get("Confirm if (app)", "")
            dg = r.get("Downgrade to Confirm if (app)", "")
            lt = self._compile(lg, f"{rid} logic")
            ct = self._compile(cf, f"{rid} confirm")
            dt = self._compile(dg, f"{rid} downgrade") if dg else None
            lk, dp = r.get("Likely gap if (app)", ""), r.get("Ask DPO if (app)", "")
            kt = self._compile(lk, f"{rid} likely gap") if lk else None
            pt = self._compile(dp, f"{rid} ask DPO") if dp else None
            for t in (kt, pt):
                for q in (self.referenced_questions(t) if t else ()):
                    if q not in self.questions:
                        self.problems.append(f"{rid}: refers to unknown question {q}")
            refs = self.referenced_questions(lt) | self.referenced_questions(ct) | (self.referenced_questions(dt) if dt else set())
            for q in refs:
                if q not in self.questions:
                    self.problems.append(f"{rid}: refers to unknown question {q}")
            risk = r.get("Proposed risk", "Medium") or "Medium"
            if risk not in ("High", "Medium", "Low", "Info"):
                self.problems.append(f"{rid}: risk must be High, Medium, Low or Info")
            self.rules[rid] = GapRule(rid, r.get("Stage", ""), r.get("Gap", ""), r.get("Trigger (questionnaire logic)", ""),
                                      r.get("Document evidence (supporting, never decisive alone)", ""),
                                      r.get("DPDP reference", ""), risk,
                                      r.get("Recommendation", "") or next((v for k, v in r.items() if k.startswith("Recommendation")), ""),
                                      r.get("DPIA Q link", ""), lt, ct, dt, lg, cf, dg, refs, kt, pt)

        _, rows = self._rows(wb["2_ROPA_Fields"], "Col #")
        for r in rows:
            try:
                col = int(float(r["Col #"]))
            except ValueError:
                self.problems.append(f"ROPA field with bad column number {r['Col #']}")
                continue
            self.ropa.append(RopaField(col, r.get("Column header (exact)", ""), r.get("Definition", ""),
                                       r.get("Default if not found", "To be confirmed"), r.get("Questionnaire IDs", "")))
        if len(self.ropa) != 19:
            self.problems.append(f"2_ROPA_Fields must have 19 columns (found {len(self.ropa)})")

        _, rows = self._rows(wb["5_DPIA_Map"], "DPIA item")
        for r in rows:
            self.dpia.append(DpiaItem(r["DPIA item"], r.get("Section", ""), r.get("Question / condition (DPIA template, Oct 2024)", ""),
                                      r.get("Answered from", ""), r.get("Fill mode", "")))

        _, rows = self._rows(wb["7_Contract_Clauses"], "Clause ID")
        for r in rows:
            self.clauses.append(Clause(r["Clause ID"], r.get("Required clause", ""), self._split(r.get("Applies to", "")),
                                       self._split(r.get("Search keywords", "")), r.get("DPDP basis", ""), r.get("If missing → gap", "")))
        if "11_Risk_Scale" in wb.sheetnames:          # optional (added in v0.3); older libraries keep the defaults
            _, rows = self._rows(wb["11_Risk_Scale"], "Level")
            levels = []
            for r in rows:
                colour = (r.get("Colour (hex)", "") or "FFFFFF").lstrip("#").upper()
                if len(colour) != 6 or any(c not in "0123456789ABCDEF" for c in colour):
                    self.problems.append(f"11_Risk_Scale: colour for {r['Level']} must be a 6-digit hex code")
                    colour = "FFFFFF"
                levels.append(RiskLevel(r["Level"], r.get("Meaning", ""), colour, r.get("Applied when", "")))
                if r["Level"].lower() == "severe" and r.get("Escalate to Severe if (app)", ""):
                    self.severe_if_src = r["Escalate to Severe if (app)"]
                    self.severe_if = self._compile(self.severe_if_src, "11_Risk_Scale Severe")
                    for q in self.referenced_questions(self.severe_if):
                        if q not in self.questions:
                            self.problems.append(f"11_Risk_Scale: Severe condition refers to unknown question {q}")
            names = [lv.level.split("/")[0].strip().lower() for lv in levels]
            for need in ("severe", "high", "medium", "low", "no risk"):
                if need not in names:
                    self.problems.append(f"11_Risk_Scale: level '{need}' is missing")
            if levels:
                self.risk_levels = levels
        if "12_Document_Requests" in wb.sheetnames:   # optional (added in v0.4)
            _, rows = self._rows(wb["12_Document_Requests"], "Request ID")
            for r in rows:
                d = DocRequest(r["Request ID"], r.get("Document", ""), self._split(r.get("Found if document type", "")),
                               self._split(r.get("Found if text contains", "")), self._split(r.get("Settles gap rules", "")),
                               r.get("Why it is needed", ""), r.get("Usually held by", ""))
                for x in d.rules:
                    if x not in self.rules:
                        self.problems.append(f"{d.id}: refers to unknown rule {x}")
                for x in d.doc_types:
                    if x not in self.doc_types:
                        self.problems.append(f"{d.id}: refers to unknown document type {x}")
                self.requests.append(d)
        wb.close()
        if self.problems:
            raise RuleLibraryError(self.problems)

    # ---------------------------------------------------------------- lookups
    def terms_in(self, category_prefix: str) -> list[Term]:
        return [t for t in self.terms if t.category.lower().startswith(category_prefix.lower())]

    def questions_by_section(self) -> dict[str, list[Question]]:
        out: dict[str, list[Question]] = {}
        for q in self.questions.values():
            out.setdefault(q.section, []).append(q)
        return out

    def colour(self, level: str) -> str:
        key = level.split("/")[0].strip().lower()
        for lv in self.risk_levels:
            if lv.level.split("/")[0].strip().lower() == key:
                return lv.colour
        return "FFFFFF"

    def rules_for_dpia(self, n: str) -> list[GapRule]:
        res = []
        for r in self.rules.values():
            links = [x.strip() for x in r.dpia_link.replace(";", ",").split(",") if x.strip()]
            if n in links:
                res.append(r)
        return res
