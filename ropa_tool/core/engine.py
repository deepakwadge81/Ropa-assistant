"""Evaluates gap rules, the DPIA and the ROPA row for an activity. Pure functions: easy to test."""
from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field

from .model import Activity, Assessment, ScanResult
from .rules import DONT_KNOW, GapRule, RuleLibrary

FIRE, LIKELY, VERIFY, DPO, PASS = "Gap", "Likely gap", "Please verify", "Ask DPO", "No gap"
STATUSES = [FIRE, LIKELY, VERIFY, DPO, PASS]
OPEN = (LIKELY, VERIFY, DPO)          # not settled: needs evidence, a confirmed answer or a DPO decision
RISK_ORDER = {"Severe": 0, "High": 1, "Medium": 2, "Low": 3, "Info": 4}
LEVELS = ["Severe", "High", "Medium", "Low"]          # ratings a gap can carry; a rule that does not fire is "No risk"
NO_RISK = "No risk"
NOT_RATED = "Not rated"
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
        """Severe / High / Medium / Low for a gap or likely gap; 'Not rated' while open; 'No risk' when settled."""
        if self.status == PASS:
            return NO_RISK
        if self.status in (VERIFY, DPO):
            return NOT_RATED
        base = self.rule.risk
        if base == "High" and self.severe:
            return "Severe"
        return "Low" if base in ("Low", "Info") else base

    @property
    def four_level(self) -> str:
        """High / Medium / Low / No risk scale: Severe shows as High."""
        r = self.rating
        return "High" if r == "Severe" else r

    @property
    def sort_key(self):
        s = STATUSES.index(self.status)
        return (s, RISK_ORDER.get(self.rating, RISK_ORDER.get(self.rule.risk, 9)), self.rule.id)


def fmt(v) -> str:
    if v is None:
        return "not answered"
    if isinstance(v, list):
        return ", ".join(v) if v else "none selected"
    return str(v)


def show(act: Activity, q: str) -> str:
    """An answer as people should read it, with the text typed for 'Others (please specify)'."""
    ans = act.answers.get(q) or {}
    v = ans.get("value")
    other = (ans.get("other") or "").strip()
    items = v if isinstance(v, list) else ([] if v in (None, "") else [v])
    items = [(other or "Other (not specified)") if str(x).startswith("Other") else str(x) for x in items]
    return ", ".join(items)


def evaluate_rules(lib: RuleLibrary, act: Activity, scan: ScanResult | None) -> list[GapResult]:
    """Rule results. An unanswered or merely suggested answer is never reported as compliant."""
    ctx = Context(act.answers, scan)
    sure = Context({k: v for k, v in act.answers.items() if v.get("source") != "suggested"}, scan)
    n_docs = scan.readable() if scan else 0
    out = []
    try:
        sensitive = bool(lib.severe_if is not None and evaluate(lib.severe_if, ctx))
    except Exception:  # noqa: BLE001
        sensitive = False

    def test(tree, c):
        return bool(tree is not None and evaluate(tree, c))

    for r in lib.rules.values():
        ans = [f"{q}: {show(act, q) or 'not answered'}" for q in sorted(r.questions)]
        try:
            fired, down = test(r.logic, ctx), test(r.downgrade, ctx)
            if fired and not down:
                if test(r.logic, sure):
                    res = GapResult(r, FIRE, r.trigger_text, ans)
                else:
                    res = GapResult(r, VERIFY, "An answer suggested from the documents points to this gap. Confirm the answer in the "
                                    "questionnaire: it then becomes a gap.", ans)
            elif fired:
                res = GapResult(r, DPO, "A legal basis other than consent, or a government role, was selected: the DPO must decide "
                                "whether this still applies.", ans, downgraded=True)
            elif test(r.ask_dpo, ctx):
                res = GapResult(r, DPO, "The answers raise a legal question that the Data Protection Officer must decide.", ans)
            elif test(r.confirm, ctx):
                dk = any(ctx.val(q) in (DONT_KNOW, [DONT_KNOW]) for q in r.questions)
                if test(r.likely, ctx) and (n_docs or dk):
                    why = ("The team answered 'Don't know'." if dk else
                           f"No evidence was found in the {n_docs} document(s) read, and the question is not answered.")
                    res = GapResult(r, LIKELY, why + " Treated as a likely gap until evidence is shown.", ans)
                else:
                    res = GapResult(r, VERIFY, "The question is not answered, so this cannot be ruled out.", ans)
            elif test(r.confirm, sure):
                res = GapResult(r, VERIFY, "The documents suggest this is not a gap. Confirm the suggested answer to close it.", ans)
            else:
                res = GapResult(r, PASS, "Confirmed answers do not trigger this gap.", ans)
        except Exception as e:  # noqa: BLE001
            res = GapResult(r, VERIFY, f"Rule could not be evaluated: {e}", ans)
        _apply_override(res, act, r)
        res.severe = sensitive and r.risk == "High"
        out.append(res)
    return sorted(out, key=lambda g: g.sort_key)


def _apply_override(res: GapResult, act: Activity, r: GapRule) -> None:
    ov = act.overrides.get(r.id)
    if ov and ov.get("status") in STATUSES:
        res.overridden = res.status != ov["status"]
        res.status = ov["status"]
        res.note = ov.get("note", "")
    elif ov:
        res.note = ov.get("note", "")


def summary(results: list[GapResult]) -> dict:
    """Counts: Severe / High / Medium / Low (confirmed gaps), then Likely gap, Please verify, Ask DPO, No gap."""
    s = {"Severe": 0, "High": 0, "Medium": 0, "Low": 0, LIKELY: 0, VERIFY: 0, DPO: 0, PASS: 0}
    for g in results:
        s[g.rating if g.status == FIRE else g.status] += 1
    return s


# ---------------------------------------------------------------------- questionnaire progress
def progress(lib: RuleLibrary, act: Activity) -> tuple[int, int, int]:
    """(answered, suggested-not-confirmed, total)"""
    total = len(lib.questions)
    answered = sum(1 for q in lib.questions if act.answers.get(q, {}).get("value") not in (None, "", []))
    suggested = sum(1 for q in lib.questions if act.answers.get(q, {}).get("source") == "suggested")
    return answered, suggested, total


def coverage(lib: RuleLibrary, act: Activity, scan: ScanResult | None, qs=None) -> tuple[int, int]:
    """(questions pre-filled from documents, all questions): how much the scan picked up."""
    ids = list(qs) if qs is not None else list(lib.questions)
    sug = scan.suggestions if scan else {}
    return sum(1 for q in ids if q in sug), len(ids)


def document_requests(lib: RuleLibrary, a: Assessment) -> list[dict]:
    """Documents worth asking for: not found in the folder and linked to checks that are still open."""
    scan = a.scan
    open_rules: dict[str, GapResult] = {}
    for act in a.activities:
        for g in evaluate_rules(lib, act, scan):
            if g.status in OPEN:
                open_rules.setdefault(g.rule.id, g)
    supplied = set(scan.supplied) if scan else set()
    out = []
    for r in lib.requests:
        if r.id in supplied:
            continue
        linked = [x for x in r.rules if x in open_rules]
        if linked:
            out.append({"id": r.id, "document": r.document, "rules": linked, "titles": [open_rules[x].rule.title for x in linked],
                        "why": r.why, "holder": r.holder})
    return sorted(out, key=lambda x: -len(x["rules"]))


def fill_programme(a: Assessment, scan: ScanResult, user: str = "") -> list[str]:
    """Fill empty programme fields from the documents; anything typed by a person is never replaced."""
    done = []
    for key in ("programme", "function"):
        cur, best = getattr(a, key), (scan.programme.get(key) or [None])[0]
        if best and (not cur or a.filled.get(key) == "documents"):
            setattr(a, key, best.value)
            a.filled[key] = "documents"
            done.append(key)
    if user and not a.prepared_by:
        a.prepared_by = user
        a.filled["prepared_by"] = "laptop"
        done.append("prepared_by")
    return done


def apply_suggestions(act: Activity, scan: ScanResult, overwrite: bool = False) -> int:
    """Copy scan suggestions into unanswered questions, marked 'suggested'. User answers are never overwritten."""
    n = 0
    for q in [k for k, v in act.answers.items() if v.get("source") == "suggested" and k not in scan.suggestions]:
        del act.answers[q]                          # a re-scan no longer supports this suggestion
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
        resp = "; ".join(f"{q}: {show(act, q) or 'not answered'}" for q in qids) if qids else ""
        if item.mode.startswith("Manual") or not qids:
            resp = resp or "To be completed by the reviewer"
        linked = [by_id[r.id] for r in lib.rules_for_dpia(n) if r.id in by_id and by_id[r.id].status != PASS]
        fired = [g for g in linked if g.status == FIRE]
        impact = min((g.rating for g in fired), key=lambda r: RISK_ORDER.get(r, 9)) if fired else ("To verify" if linked else "")
        recs = " ".join(dict.fromkeys(g.rule.recommendation for g in fired))
        full.append({"no": n, "section": item.section, "question": item.text, "response": resp,
                     "impact": impact, "recommendation": recs, "rules": ", ".join(g.rule.id for g in linked)})
    return thresholds, full, score


# ---------------------------------------------------------------------- ROPA row
def _v(ctx, q, default=TBC):
    v = ctx.val(q)
    if v is None or v in (DONT_KNOW, [DONT_KNOW]):
        return default
    return show(ctx.act, q) if getattr(ctx, "act", None) else fmt(v)


def grouped_fields(act: Activity) -> str:
    """Column 4: fields in groups, with patient demographics always listed (as 'to be confirmed' when not known)."""
    from .suggest import DEMOGRAPHICS
    c = Context(act.answers, None)
    v = c.val("B5")
    fields = v if isinstance(v, list) else [v] if v else []
    other = (act.answers.get("B5", {}).get("other") or "").strip()
    demo = [x for x in fields if x in DEMOGRAPHICS]
    rest = [(other or "Other (not specified)") if x.startswith("Other") else x for x in fields if x not in DEMOGRAPHICS]
    b7 = c.val("B7")
    sens = [x for x in (b7 if isinstance(b7, list) else [b7] if b7 else []) if x not in ("None", DONT_KNOW)]
    out = []
    if demo:
        out.append("Demographics: " + ", ".join(demo))
    elif c.sel("B1", "Beneficiaries / patients", "Household members", "Children") or fields:
        out.append(f"Demographics (name, age, sex, contact, address): {TBC}")
    if rest:
        out.append("Other fields: " + ", ".join(rest))
    if sens:
        out.append("Sensitive: " + ", ".join(sens))
    return "\n".join(out) or TBC


def grouped_partners(act: Activity, states: list[str]) -> str:
    """Column 2: one line per type of entity, numbered inside each type."""
    c = Context(act.answers, None)
    c.act = act
    lines = [f"Implementing entity: {_v(c, 'A2')}"]
    for part in re.split(r"\s*[;\n]\s*", _v(c, "A8", "")):
        if not part:
            continue
        head, sep, names = part.partition(":")
        items = [x.strip() for x in names.split(",") if x.strip()] if sep else []
        lines.append(f"{head.strip()}: " + ", ".join(f"({i}) {x}" for i, x in enumerate(items, 1)) if items else part)
    if states:
        lines.append(f"States ({len(states)}): {', '.join(states)}")
    else:
        lines.append(f"States: {TBC}")
    lines.append(f"Agreement with government: {_v(c, 'A4')}")
    return "\n".join(lines)


def ropa_row(lib: RuleLibrary, a: Assessment, act: Activity, results: list[GapResult]) -> list[str]:
    c = Context(act.answers, a.scan)
    c.act = act
    scan = a.scan
    states = a.selected_states
    partners = _v(c, "A8", "")
    col = {}
    col[1] = " – ".join(x for x in [a.programme or TBC, act.name if act.name != "Main activity" else ""] if x)
    if a.function:
        col[1] += f"\nFunction: {a.function}"
    col[2] = grouped_partners(act, states)
    col[3] = _v(c, "A1")
    if c.is_("B6", "All fields"):
        col[3] += " (all fields have a stated purpose)"
    col[4] = grouped_fields(act)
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
        for f, label in (("state_conflict", "States differ between documents"), ("entity_mismatch", "Entity mismatch")):
            if scan.flags.get(f):
                notes.append(f"{label}: {scan.flags[f][0].snippet}")
        if scan.missing_inputs:
            notes.append("Missing inputs: " + ", ".join(lib.doc_types[x].name for x in scan.missing_inputs if x in lib.doc_types))
    tbc = sum(1 for v in col.values() if TBC in str(v))
    if tbc:
        notes.append(f"{tbc} column(s) to be confirmed")
    col[18] = " | ".join(notes) or "None"
    open_items = sum(1 for g in results if g.status in OPEN)
    unanswered = sum(1 for q in lib.questions if act.answers.get(q, {}).get("value") in (None, "", [], DONT_KNOW))
    col[19] = (f"Open: {open_items} check(s) and {unanswered} question(s) not answered – see the "
               f"'Open questions' sheet" if (open_items or unanswered) else "None")
    for i in range(1, 20):                      # never leave a cell blank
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
    """Source for each of the 19 ROPA columns."""
    out = []
    for f, value in zip(sorted(lib.ropa, key=lambda x: x.col), row):
        srcs = [s for s in (answer_source(act, a.scan, q) for q in _expand(f.questions)) if s]
        if f.col == 2 and a.scan and a.scan.states:
            st = a.selected_states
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
