"""Gap engine: rule outcomes (TC04–TC18), downgrade, suggestion and override behaviour, risk levels, DPIA, ROPA row."""
import itertools
import random

import pytest

from ropa_tool.core import engine
from ropa_tool.core.engine import DPO, FIRE, LIKELY, OPEN, PASS, VERIFY
from ropa_tool.core.model import Assessment, Hit, ScanResult, Suggestion

from conftest import make_activity, status_of

# Answers for a sample health programme with typical gaps (consent, sharing, retention, breach, rights).
SAMPLE = {
    "A2": "PSMRI", "A3": "Piramal (we decide)", "A4": "Yes – not seen", "A5": "Consent", "A6": "No",
    "A7": ["Central", "State", "District"],
    "B1": ["Beneficiaries / patients", "Household members", "Children", "Community influencers / officials", "Staff"],
    "B2": "Both", "B3": "Yes", "B4": "No", "B5": ["Name", "Age / date of birth", "Mobile number", "Address / village", "Aadhaar",
                                                  "Ni-kshay ID", "Household members", "Occupation"],
    "B6": "Some fields have no clear purpose (list)",
    "B7": ["Health status / test results", "Images (X-ray, photos)", "ID numbers (Aadhaar etc.)", "Financial (income, bank)"],
    "B8": "> 1 lakh",
    "C1": "Verbal script", "C2": ["Data collected and purpose"], "C3": "Local language", "C4": "Yes",
    "C5": "Head of household only", "C6": "Verbal only – not recorded", "C7": ["Data collection"], "C8": "No",
    "C9": "Not taken",
    "D1": ["PF staff", "Third-party payroll staff", "Government staff", "Vendor"], "D2": ["Mobile app", "Paper forms / registers"],
    "E1": ["AWS / Azure / Google Cloud", "Ni-kshay portal", "Laptop / tablet / mobile", "Medical device memory (X-ray, Truenat)"],
    "E2": "Don't know", "E3": "Don't know", "E4": "Don't know", "E5": "Don't know", "E6": "No",
    "F2": "None", "F3": "Shared logins exist", "F4": "Never", "F5": "No",
    "G1": "Yes", "G2": "No", "G3": ["Official portal (e.g. Ni-kshay)", "WhatsApp", "Personal email", "Google Drive / Sheets"],
    "G4": "No", "G5": "None", "G6": "Line lists with identifiers", "G7": "No",
    "H1": "Informal", "H2": "Yes", "H3": "No", "H4": "No",
    "I1": "No", "I2": "No", "I3": "No", "J1": "No", "J2": "No", "J3": "No", "K1": "Yes",
}


def sample_scan():
    h = Hit("x", "flag", "doc.pdf", "1", "…")
    return ScanResult(flags={"entity_mismatch": [h], "donor_clause_risk": [h], "cross_border": [h],
                             "retention_conflict": [h], "missing_inputs": [h]})


@pytest.fixture(scope="module")
def sample(lib):
    return engine.evaluate_rules(lib, make_activity(lib, SAMPLE), sample_scan())


@pytest.mark.parametrize("tc,rules", [
    ("TC03", ["G13"]), ("TC04", ["G05", "G06"]), ("TC05", ["G07"]), ("TC06", ["G09"]), ("TC07", ["G11"]),
    ("TC08", ["G12"]), ("TC09", ["G14"]), ("TC10", ["G16"]), ("TC11", ["G17"]), ("TC12", ["G20", "G21"]),
    ("TC14", ["G26", "G28"]), ("TC15", ["G30", "G31"]), ("TC16", ["G33", "G35", "G36"]),
])
def test_expected_findings_reproduced(sample, tc, rules):
    for r in rules:
        assert status_of(sample, r) == FIRE, f"{tc}: {r}"


def test_tc13_unknown_is_never_compliant(sample):
    assert status_of(sample, "G22") in OPEN
    assert status_of(sample, "G23") in OPEN


def test_tc17_no_individual_data_on_social_media(lib):
    res = engine.evaluate_rules(lib, make_activity(lib, {"G7": "No"}), None)
    assert status_of(res, "G19") == PASS


COMPLIANT = {
    "A1": "Screening and treatment support", "A2": "Piramal Foundation", "A3": "Piramal (we decide)", "A4": "Yes – available",
    "A5": "Consent", "A6": "Yes – approved", "A7": ["State"], "A8": "None",
    "B1": ["Beneficiaries / patients"], "B2": "Adults only", "B3": "No", "B4": "No", "B5": ["Name", "Age / date of birth"],
    "B6": "All fields", "B7": ["Health status / test results"], "B8": "1,000 – 1 lakh",
    "C1": "Written", "C2": ["Data collected and purpose", "How to withdraw consent", "How to exercise rights",
                            "How to complain to the Data Protection Board", "Contact person"],
    "C3": "Both", "C4": "Yes", "C5": "Each adult individually", "C6": "Digital in app with date and person",
    "C7": ["Data collection", "Each test / procedure", "Sharing with government", "Sharing with donor", "Photos / media"],
    "C8": "Yes – documented", "C9": "Verifiable – parent identity checked and recorded",
    "D1": ["PF staff"], "D2": ["Mobile app"], "E1": ["AMRIT"], "E2": "Known – India", "E3": "Yes – all", "E4": "Yes – defined",
    "E5": "Yes", "E6": "Yes – documented", "F1": ["Field team"], "F2": "All", "F3": "Yes", "F4": "Quarterly or more often",
    "F5": "Yes – documented", "G1": "Yes", "G2": "Yes", "G3": ["Official portal (e.g. Ni-kshay)"], "G4": "Yes", "G5": "All",
    "G6": "Aggregated only", "G7": "No", "H1": "Yes – documented", "H2": "No", "H3": "Yes", "H4": "Yes",
    "I1": "Yes", "I2": "Yes", "I3": "Yes – 1 year or more", "J1": "Yes", "J2": "Yes", "J3": "Yes", "K1": "No",
    "L1": "No", "L2": "No", "L3": "No", "L4": "No", "L5": "No", "L6": "No",
}


def _best_compliant(lib):
    return COMPLIANT, 0


def _unused_search(lib):
    """Coordinate search for the answer set with fewest gaps; proves the rules are jointly satisfiable (no contradictions)."""
    answers = {}
    def score(a):
        res = engine.evaluate_rules(lib, make_activity(lib, a), None)
        return sum(2 if r.status == FIRE else 1 for r in res if r.status != PASS)
    best = score(answers)
    for _ in range(3):
        for q in lib.questions.values():
            if not q.options:
                continue
            cands = [o for o in q.options if o != "Don't know"]
            choices = [[c] for c in cands] + [cands] if q.kind == "multi" else cands
            for c in choices:
                trial = {**answers, q.id: c}
                s = score(trial)
                if s < best:
                    best, answers = s, trial
    return answers, best


def test_tc18_all_compliant_gives_no_gaps(lib):
    answers, best = _best_compliant(lib)
    res = engine.evaluate_rules(lib, make_activity(lib, answers), ScanResult())
    bad = [(r.rule.id, r.status) for r in res if r.status != PASS]
    assert not bad, bad


def test_tc18_only_info_with_missing_inputs_flag(lib):
    answers, _ = _best_compliant(lib)
    scan = ScanResult(flags={"missing_inputs": [Hit("x", "f", "d", "1", "s")]})
    res = engine.evaluate_rules(lib, make_activity(lib, answers), scan)
    fired = [r.rule for r in res if r.status == FIRE]
    assert fired and all(r.risk == "Info" for r in fired)


def test_empty_answers_never_report_a_gap(lib):
    res = engine.evaluate_rules(lib, make_activity(lib, {}), None)
    assert not [r.rule.id for r in res if r.status == FIRE]
    # and almost everything is still open, not silently "compliant"
    assert sum(r.status in OPEN for r in res) >= 35


@pytest.mark.parametrize("rid", [f"G{i:02d}" for i in range(1, 41)])
def test_each_rule_can_fire_and_can_pass(lib, rid):
    """Random search per rule: every rule must be reachable both ways (except G10, which is confirm-only by design)."""
    rule = lib.rules[rid]
    qs = sorted(lib.referenced_questions(rule.logic) | lib.referenced_questions(rule.confirm)
                | (lib.referenced_questions(rule.downgrade) if rule.downgrade is not None else set()))
    rnd = random.Random(rid)
    h = Hit("x", "f", "d", "1", "s")
    flags = {f: [h] for f in ("entity_mismatch", "donor_clause_risk", "cross_border", "retention_conflict",
                              "missing_inputs", "guideline_reference")}
    seen = set()
    for i in range(1500):
        a = {}
        for q in qs:
            o = lib.questions[q].options
            if not o or rnd.random() < 0.15:
                continue
            a[q] = rnd.sample(o, rnd.randint(1, min(3, len(o)))) if lib.questions[q].kind == "multi" else rnd.choice(o)
        scan = ScanResult(flags=flags if rnd.random() < 0.5 else {})
        st = status_of(engine.evaluate_rules(lib, make_activity(lib, a), scan), rid)
        seen.add(st)
        if {FIRE, PASS} <= seen:
            break
    if rid == "G10":
        assert FIRE not in seen and seen & set(OPEN)
    else:
        assert FIRE in seen, f"{rid} can never fire"
        assert PASS in seen, f"{rid} can never pass"


def test_legitimate_use_downgrades_consent_gaps(lib):
    a = {**SAMPLE, "A5": "State function / benefit / service (DPDP s.7)"}
    res = engine.evaluate_rules(lib, make_activity(lib, a), None)
    for r in ("G05", "G06", "G07", "G08"):
        g = next(x for x in res if x.rule.id == r)
        assert g.status == DPO and g.downgraded, r


def test_government_role_downgrades(lib):
    a = {**SAMPLE, "A3": "Government (we act on its instructions)"}
    res = engine.evaluate_rules(lib, make_activity(lib, a), None)
    assert status_of(res, "G05") in OPEN


def test_consent_gap_needs_consent_basis(lib):
    act = make_activity(lib, {"C4": "No", "A5": "Medical emergency or public health measure (s.7)"})
    assert status_of(engine.evaluate_rules(lib, act, None), "G04") == PASS
    act = make_activity(lib, {"C4": "No", "A5": "Consent"})
    assert status_of(engine.evaluate_rules(lib, act, None), "G04") == FIRE


def test_children_exemption_is_to_confirm(lib):
    act = make_activity(lib, {"B3": "Yes", "C9": "Exemption claimed (confirm with DPO)"})
    assert status_of(engine.evaluate_rules(lib, act, None), "G09") in OPEN


def test_suggested_answer_gives_to_confirm_until_confirmed(lib):
    act = make_activity(lib, {"G3": ["WhatsApp"]}, source="suggested")
    assert status_of(engine.evaluate_rules(lib, act, None), "G14") in OPEN
    act.answers["G3"]["source"] = "user"
    assert status_of(engine.evaluate_rules(lib, act, None), "G14") == FIRE


def test_override_and_note(lib):
    act = make_activity(lib, {"C1": "None"})
    act.overrides["G01"] = {"status": PASS, "note": "Notice is in the app (screenshot filed)"}
    g = next(r for r in engine.evaluate_rules(lib, act, None) if r.rule.id == "G01")
    assert g.status == PASS and g.overridden and "screenshot" in g.note
    act.overrides["G01"] = {"status": "", "note": "only a note"}
    g = next(r for r in engine.evaluate_rules(lib, act, None) if r.rule.id == "G01")
    assert g.status == FIRE and not g.overridden and g.note == "only a note"


def test_sorting_puts_high_gaps_first(sample):
    s = sorted(sample, key=lambda r: r.sort_key)
    assert s[0].status == FIRE and s[0].rating == "Severe"
    assert s[-1].status != FIRE


def test_summary_counts(sample):
    s = engine.summary(sample)
    assert s["Severe"] + s["High"] + s["Medium"] + s["Low"] == sum(r.status == FIRE for r in sample)
    assert s["Severe"] >= 8 and s["High"] == 0          # the sample collects health data, so every High gap is Severe


def test_progress(lib):
    act = make_activity(lib, {"C1": "None", "G1": "Yes"})
    act.answers["G3"] = {"value": ["WhatsApp"], "source": "suggested", "note": ""}
    done, sugg, total = engine.progress(lib, act)
    assert (sugg, total) == (1, 62) and done >= 2


def test_apply_suggestions_never_overwrites_user(lib):
    act = make_activity(lib, {"C1": "Written"})
    scan = ScanResult(suggestions={"C1": Suggestion("None", "r"), "G3": Suggestion(["WhatsApp"], "r")})
    n = engine.apply_suggestions(act, scan)
    assert n == 1
    assert act.answers["C1"]["value"] == "Written"
    assert act.answers["G3"]["source"] == "suggested"


def test_dpia_threshold_and_full(lib, sample):
    act = make_activity(lib, SAMPLE)
    thr, full, impact = engine.dpia(lib, act, sample, states_count=8)
    by = {t["id"]: t for t in thr}
    assert by["T4"]["met"] == "Yes"   # sensitive data
    assert by["T5"]["met"] == "Yes"   # large scale / >1 state
    assert sum(t["met"] == "Yes" for t in thr) >= 3
    assert full and all("response" in f for f in full)


def test_dpia_empty_is_not_yes(lib):
    act = make_activity(lib, {})
    res = engine.evaluate_rules(lib, act, None)
    thr, _, _ = engine.dpia(lib, act, res, 0)
    assert not [t for t in thr if t["met"] == "Yes"]


def test_ropa_row_shape(lib, sample):
    a = Assessment(programme="Sample")
    a.activities[0].answers = make_activity(lib, SAMPLE).answers
    row = engine.ropa_row(lib, a, a.activities[0], sample)
    assert len(row) == len(lib.ropa) == 19
    assert all(isinstance(c, str) for c in row)
    empty = engine.ropa_row(lib, Assessment(), Assessment().activities[0], [])
    assert sum("To be confirmed" in c for c in empty) >= 10


def test_severe_needs_sensitive_data(lib):
    base = {"C1": "None", "B7": ["None"], "B3": "No"}
    g = next(r for r in engine.evaluate_rules(lib, make_activity(lib, base), None) if r.rule.id == "G01")
    assert g.status == FIRE and g.rating == "High" and g.four_level == "High"
    for extra in ({"B7": ["Health status / test results"]}, {"B7": ["ID numbers (Aadhaar etc.)"]}, {"B3": "Yes"}):
        g = next(r for r in engine.evaluate_rules(lib, make_activity(lib, {**base, **extra}), None) if r.rule.id == "G01")
        assert g.rating == "Severe" and g.four_level == "High", extra


def test_medium_is_not_escalated(lib):
    act = make_activity(lib, {"B6": "Some fields have no clear purpose (list)", "B7": ["Health status / test results"]})
    g = next(r for r in engine.evaluate_rules(lib, act, None) if r.rule.id == "G11")
    assert g.status == FIRE and g.rating == "Medium"


def test_ratings_for_non_gaps(lib):
    res = engine.evaluate_rules(lib, make_activity(lib, COMPLIANT), None)
    assert {g.rating for g in res} == {engine.NO_RISK}
    res = engine.evaluate_rules(lib, make_activity(lib, {}), None)
    assert engine.NOT_RATED in {g.rating for g in res}


def test_info_rule_shows_as_low(lib):
    scan = ScanResult(flags={"missing_inputs": [Hit("x", "f", "d", "1", "s")]})
    g = next(r for r in engine.evaluate_rules(lib, make_activity(lib, COMPLIANT), scan) if r.rule.id == "G40")
    assert g.status == FIRE and g.rating == "Low"


def test_ropa_row_never_blank(lib, sample):
    for answers in ({}, SAMPLE, COMPLIANT):
        a = Assessment(programme="X")
        a.activities[0].answers = make_activity(lib, answers).answers
        row = engine.ropa_row(lib, a, a.activities[0], engine.evaluate_rules(lib, a.activities[0], None))
        assert all(c.strip() for c in row), answers


def test_ropa_sources(lib):
    from ropa_tool.core.model import Suggestion
    a = Assessment(programme="X")
    a.scan = ScanResult(suggestions={"D2": Suggestion(["WhatsApp"], "found", [Hit("k", "c", "Form.docx", "2", "s")])})
    a.activities[0].answers = make_activity(lib, {"D2": ["WhatsApp"], "E1": ["Ni-kshay portal"]}).answers
    row = engine.ropa_row(lib, a, a.activities[0], [])
    src = engine.ropa_sources(lib, a, a.activities[0], row)
    assert len(src) == 19
    assert "Form.docx p.2" in src[7]                         # manner of collection from the document
    assert "programme team answer" in src[11]                # storage from the team
    assert src[12].startswith("To be confirmed")             # hosting not known
    assert engine._expand("C1–C3, A8") == ["C1", "C2", "C3", "A8"]
