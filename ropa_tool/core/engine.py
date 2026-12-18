"""Evaluates gap rules, the DPIA and the ROPA row for an activity. Pure functions: easy to test."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from .model import Activity, Assessment, ScanResult
from .rules import DONT_KNOW, GapRule, RuleLibrary

FIRE, CONFIRM, PASS = "Gap", "To confirm", "No gap"
RISK_ORDER = {"Severe": 0, "High": 1, "Medium": 2, "Low": 3, "Info": 4}
LEVELS = ["Severe", "High", "Medium", "Low"]          # ratings a gap can carry; a rule that does not fire is "No risk"
NO_RISK = "No risk"
TBC = "To be confirmed"


class Context:
    def __init__(self, answers: dict, scan: ScanResult | None):
        self.answers = answers
        self.scan = scan

    def val(self, q):
        a = self.answers.get(q)
        if not a:
            return None
        v = a.get("value")
        if v in ("", [], None):
            return None
        return v

    def is_(self, q, *vals):
        v = self.val(q)
        if v is None:
            return False
        if isinstance(v, list):
            return any(x in vals for x in v)
        return v in vals

    def sel(self, q, *vals):
        return self.is_(q, *vals)

    def lacks(self, q, *vals):
        v = self.val(q)
        if v is None:
            return False
        v = v if isinstance(v, list) else [v]
        return any(x not in v for x in vals)

    def starts(self, q, *prefixes):
        v = self.val(q)
        if v is None:
            return False
        v = v if isinstance(v, list) else [v]
        return any(str(x).startswith(p) for x in v for p in prefixes)

    def unknown(self, q):
        v = self.val(q)
        return v is None or v == DONT_KNOW or v == [DONT_KNOW]

    def doc(self, dt):
        return bool(self.scan) and dt in self.scan.doc_types_present()

    def flag(self, name):
        return bool(self.scan) and bool(self.scan.flags.get(name))


def evaluate(tree: ast.Expression, ctx: Context) -> bool:
    def ev(n):
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.BoolOp):
            if isinstance(n.op, ast.And):
                return all(ev(v) for v in n.values)
            return any(ev(v) for v in n.values)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not ev(n.operand)
        if isinstance(n, ast.Constant):
            return bool(n.value)
        if isinstance(n, ast.Name):
            return n.id == "True"
        if isinstance(n, ast.Call):
            fn = getattr(ctx, n.func.id)
            return bool(fn(*[a.value for a in n.args]))
        raise ValueError("Unsupported expression")
    return ev(tree)


@dataclass
class GapResult:
    rule: GapRule
    status: str
    reason: str
    answers: list[str] = field(default_factory=list)
    overridden: bool = False
    note: str = ""
    downgraded: bool = False
    severe: bool = False          # High base rating escalated because sensitive data is involved

    @property
    def rating(self) -> str:
        """Severe / High / Medium / Low for a gap, 'To confirm' or 'No risk' otherwise."""
        if self.status == PASS:
            return NO_RISK
        if self.status == CONFIRM:
            return CONFIRM
        base = self.rule.risk
        if base == "High" and self.severe:
            return "Severe"
        return "Low" if base in ("Low", "Info") else base

    @property
    def pacta_rating(self) -> str:
        """Pacta's 4-level scale (High / Medium / Low / No risk): Severe shows as High."""
        r = self.rating
        return "High" if r == "Severe" else r

    @property
    def sort_key(self):
        s = {FIRE: 0, CONFIRM: 1, PASS: 2}[self.status]
        return (s, RISK_ORDER.get(self.rating, RISK_ORDER.get(self.rule.risk, 9)), self.rule.id)


def fmt(v) -> str:
    if v is None:
        return "not answered"
    if isinstance(v, list):
        return ", ".join(v) if v else "none selected"
    return str(v)


def evaluate_rules(lib: RuleLibrary, act: Activity, scan: ScanResult | None) -> list[GapResult]:
    ctx = Context(act.answers, scan)
    out = []
    try:
        sensitive = bool(lib.severe_if is not None and evaluate(lib.severe_if, ctx))
    except Exception:  # noqa: BLE001
        sensitive = False
    for r in lib.rules.values():
        ans = [f"{q}: {fmt(ctx.val(q))}" for q in sorted(r.questions)]
        try:
            fired = evaluate(r.logic, ctx)
            conf = evaluate(r.confirm, ctx)
            down = evaluate(r.downgrade, ctx) if r.downgrade is not None else False
        except Exception as e:  # noqa: BLE001
            out.append(GapResult(r, CONFIRM, f"Rule could not be evaluated: {e}", ans))
            continue
        if fired and not down:
            confirmed = {k: v for k, v in act.answers.items() if v.get("source") != "suggested"}
            if confirmed != act.answers and not evaluate(r.logic, Context(confirmed, scan)):
                res = GapResult(r, CONFIRM, "Triggered by an answer suggested from the documents. Confirm the answer in the "
                                "questionnaire to finalise this gap.", ans)
                _apply_override(res, act, r)
                out.append(res)
                continue
        if fired and down:
            res = GapResult(r, CONFIRM, "A legal basis other than consent, or a government role, was selected: confirm with the DPO.",
                            ans, downgraded=True)
        elif fired:
            res = GapResult(r, FIRE, r.trigger_text, ans)
        elif conf:
            res = GapResult(r, CONFIRM, "Answer missing or 'Don't know'; the gap cannot be ruled out.", ans)
        else:
            res = GapResult(r, PASS, "Answers do not trigger this gap.", ans)
        _apply_override(res, act, r)
        out.append(res)
    for g in out:
        g.severe = sensitive and g.rule.risk == "High"
    return sorted(out, key=lambda g: g.sort_key)


def _apply_override(res: GapResult, act: Activity, r: GapRule) -> None:
    ov = act.overrides.get(r.id)
    if ov and ov.get("status") in (FIRE, CONFIRM, PASS):
        res.overridden = res.status != ov["status"]
        res.status = ov["status"]
        res.note = ov.get("note", "")
    elif ov:
        res.note = ov.get("note", "")


def summary(results: list[GapResult]) -> dict:
    """Counts by rating: Severe, High, Medium, Low (gaps), To confirm, No gap."""
    s = {"Severe": 0, "High": 0, "Medium": 0, "Low": 0, CONFIRM: 0, PASS: 0}
    for g in results:
        if g.status == FIRE:
            s[g.rating] += 1
        else:
            s[g.status] += 1
    return s


# ---------------------------------------------------------------------- questionnaire progress
def progress(lib: RuleLibrary, act: Activity) -> tuple[int, int, int]:
    """(answered, suggested-not-confirmed, total)"""
    total = len(lib.questions)
    answered = sum(1 for q in lib.questions if act.answers.get(q, {}).get("value") not in (None, "", []))
    suggested = sum(1 for q in lib.questions if act.answers.get(q, {}).get("source") == "suggested")
    return answered, suggested, total


def apply_suggestions(act: Activity, scan: ScanResult, overwrite: bool = False) -> int:
    """Copy scan suggestions into unanswered questions, marked 'suggested'. User answers are never overwritten."""
    n = 0
    for q, s in scan.suggestions.items():
        cur = act.answers.get(q)
        if cur and cur.get("source") == "user" and not overwrite:
            continue
        if cur and cur.get("value") not in (None, "", []) and cur.get("source") != "suggested" and not overwrite:
            continue
        act.answers[q] = {"value": s.value, "source": "suggested", "note": s.reason}
        n += 1
    return n


# ---------------------------------------------------------------------- DPIA
def dpia(lib: RuleLibrary, act: Activity, results: list[GapResult], states_count: int = 0) -> tuple[list[dict], list[dict], int]:
    ctx = Context(act.answers, None)
    by_id = {g.rule.id: g for g in results}
    thr_logic = {
        "T1": lambda: ctx.is_("L1", "Yes"), "T2": lambda: ctx.is_("L2", "Yes"), "T3": lambda: ctx.is_("L3", "Yes"),
        "T4": lambda: (isinstance(ctx.val("B7"), list) and any(x != "None" for x in ctx.val("B7"))) or
                      (isinstance(ctx.val("B7"), str) and ctx.val("B7") not in ("None", DONT_KNOW)),
        "T5": lambda: ctx.is_("B8", "> 1 lakh") or states_count > 1, "T6": lambda: ctx.is_("L4", "Yes"),
        "T7": lambda: ctx.is_("B3", "Yes") or ctx.is_("B4", "Yes") or ctx.sel("B1", "Beneficiaries / patients"),
        "T8": lambda: ctx.is_("L5", "Yes"), "T9": lambda: ctx.is_("L6", "Yes"),
    }
    thresholds, full = [], []
    score = 0
    for item in lib.dpia:
        if item.section == "Threshold":
            fn = thr_logic.get(item.id)
            met = bool(fn and fn())
            score += met
            thresholds.append({"id": item.id, "condition": item.text, "met": "Yes" if met else "No", "from": item.source})
            continue
        n = item.id.lstrip("Q")
        qids = [x.strip() for x in item.source.replace("–", ",").replace(";", ",").split(",")]
        qids = [q for q in qids if q in lib.questions]
        if "C4–C6" in item.source:
            qids = ["C4", "C5", "C6"] + [q for q in qids if q not in ("C4", "C5", "C6")]
        resp = "; ".join(f"{q}: {fmt(ctx.val(q))}" for q in qids) if qids else ""
        if item.mode.startswith("Manual") or not qids:
            resp = resp or "To be completed by the reviewer"
        linked = [by_id[r.id] for r in lib.rules_for_dpia(n) if r.id in by_id and by_id[r.id].status != PASS]
        fired = [g for g in linked if g.status == FIRE]
        impact = min((g.rating for g in fired), key=lambda r: RISK_ORDER.get(r, 9)) if fired else ("To confirm" if linked else "")
        recs = " ".join(dict.fromkeys(g.rule.recommendation for g in fired))
        full.append({"no": n, "section": item.section, "question": item.text, "response": resp,
                     "impact": impact, "recommendation": recs, "rules": ", ".join(g.rule.id for g in linked)})
    return thresholds, full, score


# ---------------------------------------------------------------------- ROPA row
def _v(ctx, q, default=TBC):
    v = ctx.val(q)
    if v is None or v == DONT_KNOW:
        return default
    return fmt(v)


def ropa_row(lib: RuleLibrary, a: Assessment, act: Activity, results: list[GapResult]) -> list[str]:
    c = Context(act.answers, a.scan)
    scan = a.scan
    states = a.selected_states or (sorted(scan.states) if scan else [])
    partners = _v(c, "A8", "")
    col = {}
    col[1] = " – ".join(x for x in [a.programme or TBC, act.name if act.name != "Main activity" else ""] if x)
    if c.val("A1") and len(fmt(c.val("A1"))) <= 60:          # a long purpose belongs in column 3 only
        col[1] += f" ({fmt(c.val('A1'))})"
    parts = [f"Implementer: {_v(c, 'A2')}"]
    if partners:
        parts.append(f"Partners / donors / vendors: {partners}")
    if states:
        parts.append(f"States: {', '.join(states)}")
    parts.append(f"Agreement with government: {_v(c, 'A4')}")
    col[2] = "; ".join(parts)
    col[3] = _v(c, "A1") if c.val("A1") else TBC
    if c.is_("B6", "All fields"):
        col[3] += " (all fields have a stated purpose)"
    fields = (c.val("B5") or []) if isinstance(c.val("B5"), list) else ([c.val("B5")] if c.val("B5") else [])
    sens = [x for x in (c.val("B7") or []) if x != "None"] if isinstance(c.val("B7"), list) else []
    col[4] = "; ".join(fields + [f"Sensitive: {', '.join(sens)}"] if sens else fields) or TBC
    col[5] = {"Adults only": "Adult", "Children only": "Child", "Both": "Both"}.get(c.val("B2") or "", TBC)
    if c.is_("B3", "Yes") and col[5] == "Adult":
        col[5] = "Both"
    col[6] = _v(c, "B1")
    col[7] = _v(c, "D1")
    col[8] = _v(c, "D2")
    consent = [f"Notice: {_v(c, 'C1')}", f"Consent: {_v(c, 'C4')}"]
    if c.is_("C4", "Yes"):
        consent += [f"From: {_v(c, 'C5')}", f"Recorded: {_v(c, 'C6')}", f"Covers: {_v(c, 'C7')}", f"Withdrawal: {_v(c, 'C8')}"]
    if c.is_("B3", "Yes"):
        consent.append(f"Children: {_v(c, 'C9')}")
    if c.val("A5"):
        consent.append(f"Legal basis: {_v(c, 'A5')}")
    col[9] = "; ".join(consent)
    col[10] = f"Government: {_v(c, 'A7')}; Ethics / IRB: {_v(c, 'A6')}"
    col[11] = {"Piramal (we decide)": "Piramal (data fiduciary)",
               "Government (we act on its instructions)": "Government (Piramal acts as data processor)",
               "Donor": "Donor", "Jointly": "Joint"}.get(c.val("A3") or "", TBC)
    col[12] = _v(c, "E1")
    col[13] = _v(c, "E2")
    col[14] = {"Aggregated only": "Yes – aggregated only", "Line lists with identifiers": "No – line lists with identifiers",
               "Both": "Both aggregated reports and line lists"}.get(c.val("G6") or "", TBC)
    col[15] = _v(c, "F1") + f"; confidentiality undertakings: {_v(c, 'F2')}; named logins: {_v(c, 'F3')}"
    if c.is_("G1", "No"):
        col[16] = "Not shared with any third party"
    elif c.is_("G1", "Yes"):
        col[16] = (f"Recipients: {partners or TBC}; channels: {_v(c, 'G3')}; agreement: {_v(c, 'G2')}; "
                   f"processor contracts: {_v(c, 'G5')}; outside India: {_v(c, 'K1')}")
    else:
        col[16] = TBC
    col[17] = f"Retention: {_v(c, 'H1')}; other requirement: {_v(c, 'H2')}; deletion process: {_v(c, 'H3')}; device wiping: {_v(c, 'H4')}"
    notes = []
    if scan:
        for f, label in (("state_conflict", "State conflict"), ("entity_mismatch", "Entity mismatch")):
            if scan.flags.get(f):
                notes.append(f"{label}: {scan.flags[f][0].snippet}")
        if scan.missing_inputs:
            notes.append("Missing inputs: " + ", ".join(lib.doc_types[x].name for x in scan.missing_inputs if x in lib.doc_types))
    tbc = sum(1 for v in col.values() if TBC in str(v))
    if tbc:
        notes.append(f"{tbc} column(s) to be confirmed")
    col[18] = " | ".join(notes) or "None"
    open_items = sum(1 for g in results if g.status == CONFIRM)
    unanswered = sum(1 for q in lib.questions if act.answers.get(q, {}).get("value") in (None, "", [], DONT_KNOW))
    col[19] = (f"Open: {open_items} gap check(s) to confirm and {unanswered} question(s) not answered – see the "
               f"'Open questions' sheet" if (open_items or unanswered) else "None")
    for i in range(1, 20):                      # never leave a cell blank (17 Dec decision)
        if not str(col.get(i, "")).strip():
            col[i] = TBC
    return [col[i] for i in range(1, 20)]


def _expand(spec: str) -> list[str]:
    """'C1–C9' / 'A2, A8' / 'G1-G7' -> question IDs."""
    out = []
    for part in spec.replace(";", ",").split(","):
        part = part.strip()
        m = re.match(r"^([A-Z])(\d+)\s*[–-]\s*[A-Z]?(\d+)$", part)
        if m:
            out += [f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1)]
        elif re.match(r"^[A-Z]\d+$", part):
            out.append(part)
    return out


def answer_source(act: Activity, scan: ScanResult | None, q: str) -> str:
    """Where an answer came from: document and page (suggested from the scan) or the programme team."""
    ans = act.answers.get(q, {})
    v = ans.get("value")
    if v in (None, "", []) or v == DONT_KNOW:
        return ""
    sug = scan.suggestions.get(q) if scan else None
    if sug is not None:
        sv = sug.value if isinstance(sug.value, list) else [sug.value]
        av = v if isinstance(v, list) else [v]
        if ans.get("source") == "suggested" or set(sv) & set(av):
            pages = list(dict.fromkeys(f"{h.doc} p.{h.page}" for h in sug.hits[:4]))
            how = "suggested from documents, not yet confirmed" if ans.get("source") == "suggested" else "confirmed by the team"
            return f"{q}: {'; '.join(pages) or 'documents'} ({how})"
    return f"{q}: programme team answer"


def ropa_sources(lib: RuleLibrary, a: Assessment, act: Activity, row: list[str]) -> list[str]:
    """Source for each of the 19 ROPA columns (requirement 1.2: document and page, or 'To be confirmed')."""
    out = []
    for f, value in zip(sorted(lib.ropa, key=lambda x: x.col), row):
        srcs = [s for s in (answer_source(act, a.scan, q) for q in _expand(f.questions)) if s]
        if f.col == 2 and a.scan and a.scan.states:
            st = a.selected_states or sorted(a.scan.states)
            docs = list(dict.fromkeys(d for s_ in st for d in a.scan.states.get(s_, [])))[:4]
            if docs:
                srcs.append("States: " + "; ".join(docs))
        if f.col in (18, 19):
            out.append("Generated by the ROPA Assistant from scan findings and open items")
        elif value.strip() == TBC or (not srcs and TBC in value):
            out.append("To be confirmed – not found in the documents or answers")
        else:
            out.append(" | ".join(srcs) or "Programme / assessment details")
    return out
