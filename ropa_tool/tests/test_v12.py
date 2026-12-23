"""v1.2: documents-first flow, stricter evidence, likely gaps, external-safe exports, and hostile input."""
import json
import random
import re
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from conftest import make_activity, status_of
from test_engine import COMPLIANT
from ropa_tool.core import engine, suggest
from ropa_tool.core.engine import DPO, FIRE, LIKELY, OPEN, PASS, VERIFY
from ropa_tool.core.exporters import export_all
from ropa_tool.core.model import Assessment, Doc, Hit, Page, ScanResult
from ropa_tool.core.scan import Scanner


def scan(lib, tmp_path, files: dict, **kw):
    d = tmp_path / "prog"
    d.mkdir(exist_ok=True)
    for n, t in files.items():
        (d / n).parent.mkdir(parents=True, exist_ok=True)
        (d / n).write_text(t, encoding="utf-8")
    return Scanner(lib, **kw).scan(d)


def value(res, q):
    return res.suggestions[q].value if q in res.suggestions else None


LETTER = "Office of the Mission Director. Letter No. 12. Date: 01/07/2026. To, The Programme Lead. Subject: approval. "
BRIEF = "Programme brief. Overview and objectives. Key activities and geographical coverage. "


# ------------------------------------------------------------------ evidence that misled v1.1
def test_officials_gmail_in_header_is_not_a_leak(lib, tmp_path):
    res = scan(lib, tmp_path, {"letter.txt": LETTER + "To: Dr A <a.b@gmail.com>, STO Bihar <sto@rntcp.org>\nEmail - x@gov.in; officer.one@gmail.com\nPlease support the team."})
    assert "Personal email" not in (value(res, "G3") or [])
    res = scan(lib, tmp_path, {"letter2.txt": LETTER + "Send the line list daily to team.bihar@gmail.com before 6 pm."})
    assert "Personal email" in value(res, "G3")


def test_national_brief_does_not_decide_how_we_collect(lib, tmp_path):
    res = scan(lib, tmp_path, {"National brief.txt": BRIEF + "Reports should be shared daily in the Google Forms by ASHA workers who record data. Runs in Goa, Manipur and Sikkim.",
                               "letter.txt": LETTER + "The field team records data in the mobile application in Rajasthan."})
    assert value(res, "D2") == ["Mobile app"] and value(res, "D1") == ["PF staff"]
    assert "G3" not in res.suggestions
    assert res.entities["_suggested_states"] == ["Rajasthan"]
    assert {"Goa", "Manipur", "Sikkim"} <= set(res.states) and res.state_hits["Goa"][0].doc == "National brief.txt"


def test_unticked_states_never_reach_the_outputs(lib, tmp_path):
    a = Assessment(programme="P")
    a.scan = scan(lib, tmp_path, {"National brief.txt": BRIEF + "Runs in Goa and Manipur."})
    row = engine.ropa_row(lib, a, a.activities[0], [])
    assert "Goa" not in " ".join(row) and "States: To be confirmed" in row[1]


def test_government_staff_need_a_collecting_role(lib, tmp_path):
    res = scan(lib, tmp_path, {"l.txt": LETTER + "All ASHAs and Medical Officers are requested to extend cooperation."})
    assert "D1" not in res.suggestions
    res = scan(lib, tmp_path, {"m.txt": LETTER + "ASHAs will record the details of each household. The HR agency supplies camp workers."})
    assert set(value(res, "D1")) == {"Government staff", "Third-party payroll staff"}


def test_entity_in_email_footer_is_ignored(lib, tmp_path):
    res = scan(lib, tmp_path, {"l.txt": LETTER + "Approval to Piramal Swasthya to start work.\nThis email originated outside Piramal Foundation Do not click links\nwww.piramalfoundation.org"})
    assert value(res, "A2") == "PSMRI" and "entity_mismatch" not in res.flags
    res = scan(lib, tmp_path, {"n.txt": LETTER + "Approval is given to Kaivalya Education Foundation."})
    assert "entity_mismatch" in res.flags


@pytest.mark.parametrize("text,entity", [("Sangam Collaborative", "Sangam Collaborative"), ("Piramal School of Leadership", "Piramal School of Leadership"),
                                         ("Kaivalya Education Foundation", "Kaivalya Education Foundation"), ("Piramal Foundation", "Piramal Foundation")])
def test_each_entity_recognised(lib, tmp_path, text, entity):
    assert value(scan(lib, tmp_path, {"l.txt": LETTER + f"Approval is granted to {text} for the project."}), "A2") == entity


def test_other_registered_entity_is_not_mistaken(lib, tmp_path):
    assert "A2" not in scan(lib, tmp_path, {"l.txt": LETTER + "Approval is granted to Piramal Foundation for Education Leadership."}).suggestions


# ------------------------------------------------------------------ filled data flow sheet
def sheet(lib, path, rows):
    wb = openpyxl.Workbook()
    for f in lib.ropa:
        wb.active.cell(2, f.col).value = f.header
    for i, r in enumerate(rows, 3):
        for c, v in r.items():
            wb.active.cell(i, c).value = v
    wb.save(path)


def test_right_row_of_the_data_flow_sheet_is_used(lib, tmp_path):
    d = tmp_path / "prog"
    d.mkdir()
    sheet(lib, d / "Data Flow.xlsx", [
        {1: "HR - Onboarding", 4: "Aadhaar, bank account", 6: "staff", 8: "google form", 9: "written form", 17: "Forever"},
        {1: "Swasth Jnajati Abhiyan", 3: "To find and treat TB early in tribal blocks", 4: "name, age sex, mobile numbers, address plus medical history",
         5: "Adult and child", 6: "Tribal communities", 7: "Field teams", 8: "PROGRAMME APP", 9: "No notice for now", 13: "India", 16: "NO, though government has access"}])
    (d / "letter.txt").write_text(LETTER + "Support for “Swasth Janjati Abhiyan” project in Odisha.", encoding="utf-8")
    res = Scanner(lib).scan(d)
    assert value(res, "D2") == ["Mobile app"] and value(res, "C1") == "None" and value(res, "D1") == ["PF staff"]
    assert value(res, "B5")[:5] == ["Name", "Age / date of birth", "Sex / gender", "Mobile number", "Address / village"]
    assert value(res, "B7") == ["Health status / test results"] and value(res, "B2") == "Both" and value(res, "G1") == "Yes"
    assert "H1" not in res.suggestions                                    # 'Forever' belongs to the HR row
    assert "row 2, column 8" in res.suggestions["D2"].hits[0].page
    assert res.programme["programme"][0].value == "Swasth Janjati Abhiyan"


def test_sheet_with_several_unknown_rows_is_not_guessed(lib, tmp_path):
    d = tmp_path / "prog"
    d.mkdir()
    sheet(lib, d / "Data Flow.xlsx", [{1: "Water quality survey", 8: "paper"}, {1: "School census", 8: "app"}])
    res = Scanner(lib).scan(d)
    assert "D2" not in res.suggestions and res.docs[0].doc_type == "DT13"


# ------------------------------------------------------------------ programme details
def test_programme_details_from_documents(lib, tmp_path):
    a = Assessment()
    a.scan = scan(lib, tmp_path, {"a.txt": LETTER + "Sub: Implementation of “Swasth Gaon Abhiyan” for tuberculosis and TB patients under NTEP.",
                                  "b.txt": LETTER + "The project titled “Swasth Gaon Abhiyan” supports TB screening."})
    assert engine.fill_programme(a, a.scan, "Asha K") == ["programme", "function", "prepared_by"]
    assert (a.programme, a.function, a.prepared_by) == ("Swasth Gaon Abhiyan", "Public Health – Tuberculosis", "Asha K")
    assert a.scan.programme["programme"][0].hits


def test_nothing_found_leaves_fields_empty(lib):
    a = Assessment()
    assert engine.fill_programme(a, ScanResult(), "") == [] and a.programme == ""


# ------------------------------------------------------------------ statuses
def test_nothing_unanswered_is_ever_shown_as_no_risk(lib):
    docs = ScanResult(docs=[Doc("x", "x.txt", ".txt", pages=[Page("1", "text")])])
    for sc in (None, docs):
        res = engine.evaluate_rules(lib, make_activity(lib, {}), sc)
        assert [g.rule.id for g in res if g.status == PASS] in ([], ["G39", "G40"], ["G40", "G39"])


def test_removing_any_answer_from_a_compliant_set_reopens_its_checks(lib):
    base = {g.rule.id: g.status for g in engine.evaluate_rules(lib, make_activity(lib, COMPLIANT), ScanResult())}
    assert set(base.values()) == {PASS}
    decisive = "A2 A3 A4 B3 B4 B6 C1 C2 C3 C4 C5 C6 C7 C8 E2 E3 E4 E5 E6 F2 F3 F4 F5 G2 G3 G5 G6 G7 H1 H2 H3 H4 I1 I2 I3 J1 J2 J3 K1 A6".split()
    for q in decisive:
        res = engine.evaluate_rules(lib, make_activity(lib, {k: v for k, v in COMPLIANT.items() if k != q}), ScanResult())
        assert any(g.status != PASS for g in res), q


def test_suggested_compliant_answers_never_close_a_check(lib):
    act = make_activity(lib, COMPLIANT, source="suggested")
    for g in engine.evaluate_rules(lib, act, ScanResult()):
        if g.rule.questions:
            assert g.status == VERIFY, (g.rule.id, g.status)


def test_likely_gap_needs_a_search_or_dont_know(lib):
    docs = ScanResult(docs=[Doc("x", "x.txt", ".txt", pages=[Page("1", "text")])])
    assert status_of(engine.evaluate_rules(lib, make_activity(lib, {}), None), "G33") == VERIFY
    g = next(x for x in engine.evaluate_rules(lib, make_activity(lib, {}), docs) if x.rule.id == "G33")
    assert g.status == LIKELY and g.rating == "High" and "1 document" in g.reason
    g = next(x for x in engine.evaluate_rules(lib, make_activity(lib, {"I1": "Don't know", "B3": "Yes"}), None) if x.rule.id == "G33")
    assert g.status == LIKELY and g.rating == "Severe"


def test_dpo_questions(lib):
    res = engine.evaluate_rules(lib, make_activity(lib, {"B4": "Yes", "B3": "Yes", "C9": "Exemption claimed (confirm with DPO)", "A6": "Don't know"}), None)
    assert {status_of(res, r) for r in ("G10", "G09", "G38")} == {DPO}


def test_team_can_close_the_donor_clause_check(lib):
    sc = ScanResult(flags={"donor_clause_risk": [Hit("k", "c", "d", "1", "s")]})
    assert status_of(engine.evaluate_rules(lib, make_activity(lib, {}), sc), "G16") == FIRE
    assert status_of(engine.evaluate_rules(lib, make_activity(lib, {"G4": "Yes"}), sc), "G16") == PASS


def test_every_status_can_be_set_by_a_reviewer(lib):
    act = make_activity(lib, {})
    for st in engine.STATUSES:
        act.overrides["G01"] = {"status": st, "note": "checked"}
        g = next(x for x in engine.evaluate_rules(lib, act, None) if x.rule.id == "G01")
        assert g.status == st and g.note == "checked"


def test_rescan_drops_stale_suggestions_only(lib):
    act = make_activity(lib, {"C1": "Written"})
    act.answers["I1"] = {"value": "Yes", "source": "suggested", "note": ""}
    engine.apply_suggestions(act, ScanResult())
    assert "I1" not in act.answers and act.answers["C1"]["value"] == "Written"


def test_document_requests_shrink_when_documents_arrive(lib, tmp_path):
    a = Assessment(programme="P")
    a.scan = scan(lib, tmp_path, {"l.txt": LETTER})
    before = {x["id"] for x in engine.document_requests(lib, a)}
    assert {"R06", "R10", "R11"} <= before
    a.scan = scan(lib, tmp_path, {"breach.txt": "Data breach management procedure and breach register."})
    assert "R10" not in {x["id"] for x in engine.document_requests(lib, a)}


# ------------------------------------------------------------------ ROPA content
def test_demographics_always_listed(lib):
    act = make_activity(lib, {"B1": ["Beneficiaries / patients"], "B7": ["Health status / test results"]})
    assert "Demographics (name, age, sex, contact, address): To be confirmed" in engine.grouped_fields(act)
    act = make_activity(lib, {"B5": ["Name", "Sex / gender", "Aadhaar"]})
    assert engine.grouped_fields(act).startswith("Demographics: Name, Sex / gender\nOther fields: Aadhaar")


def test_partners_grouped_and_other_entity_written_out(lib):
    act = make_activity(lib, {"A2": "Others (please specify)", "A8": "Donor / funder: UNOPS, USAID; Government: State TB Cell"})
    act.answers["A2"]["other"] = "Enable Health Society"
    t = engine.grouped_partners(act, ["Bihar"])
    assert "Implementing entity: Enable Health Society" in t and "Donor / funder: (1) UNOPS, (2) USAID" in t and "States (1): Bihar" in t


# ------------------------------------------------------------------ saved files from v1.1
def test_v11_file_opens(lib, tmp_path):
    old = {"id": "a1", "programme": "Old", "function": "", "prepared_by": "", "folder": "", "selected_states": ["Bihar"], "schema": 1,
           "activities": [{"id": "x", "name": "Main activity", "answers": {"A2": {"value": "Other (specify)", "source": "user", "note": "EHS"},
                           "B5": {"value": ["Name", "Other"], "source": "user", "note": ""}}, "overrides": {"G01": {"status": "To confirm", "note": "n"}}}],
           "scan": {"folder": "", "docs": [{"path": "x", "name": "x", "ext": ".txt", "pages": [{"label": "1", "text": "t", "ocr": False, "unread": False}]}],
                    "suggestions": {"C1": {"value": "Written", "reason": "r", "hits": []}}}}
    p = tmp_path / "old.json"
    p.write_text(json.dumps(old), encoding="utf-8")
    a = Assessment.load(p)
    act = a.activities[0]
    assert engine.show(act, "A2") == "EHS" and act.overrides["G01"]["status"] == VERIFY
    for q in ("A2", "B5"):
        v = act.answers[q]["value"]
        assert all(x in lib.questions[q].options for x in (v if isinstance(v, list) else [v]))
    assert len(export_all(lib, a, tmp_path / "o", None, which=("ropa", "report", "dpia"))) == 3


# ------------------------------------------------------------------ hostile text and names
def test_formulas_control_characters_and_long_text(lib, tmp_path):
    a = Assessment(programme='=HYPERLINK("http://x","y")\x0b \x00/\\:*?', function="@SUM(A1)", prepared_by="-1+1")
    a.activities[0].name = "=cmd|' /C calc'!A0 [bad/name]:*?"
    a.add_activity(a.activities[0].name)
    a.activities[0].answers = {"A1": {"value": "=1+1\x0c" + "very long " * 6000, "source": "user", "note": ""},
                               "A8": {"value": "+91 ; =x: a, b", "source": "user", "note": "=2"}}
    a.activities[0].overrides = {"G01": {"status": FIRE, "note": "=3+3\x01"}}
    out = export_all(lib, a, tmp_path / "o", None, which=("ropa", "report", "dpia"))
    for p in out[:1] + out[2:]:
        for ws in openpyxl.load_workbook(p):
            for r in ws.iter_rows():
                for c in r:
                    if c.data_type == "f":
                        assert re.match(r"=(COUNTIF|IF)\(", str(c.value)), (ws.title, c.coordinate, c.value)
    Document(out[1])


@pytest.mark.parametrize("name", ["", "   ", "टीबी मुक्त जनजाति अभियान", "A" * 300, "CON", "a/b\\c", "....", "🙂 Health"])
def test_any_programme_name_exports(lib, tmp_path, name):
    out = export_all(lib, Assessment(programme=name), tmp_path / "o", None)
    assert all(p.exists() and len(p.name) < 130 for p in out)


def test_random_bytes_in_every_file_type(lib, tmp_path):
    from ropa_tool.core.readers import SUPPORTED
    rnd = random.Random(7)
    d = tmp_path / "junk"
    d.mkdir()
    for e in sorted(SUPPORTED):
        (d / f"junk{e}").write_bytes(bytes(rnd.randrange(256) for _ in range(4000)))
    res = Scanner(lib).scan(d)
    assert len(res.docs) == len(SUPPORTED)
    a = Assessment(programme="Junk")
    a.scan = res
    engine.apply_suggestions(a.activities[0], res)
    assert len(export_all(lib, a, tmp_path / "o", None, which=("ropa", "report", "dpia"))) == 3
    a.save(tmp_path / "j.json")
    Assessment.load(tmp_path / "j.json")


def test_single_files_with_same_name_and_missing_file(lib, tmp_path):
    for k in ("a", "b"):
        (tmp_path / k).mkdir()
        (tmp_path / k / "letter.txt").write_text(LETTER + k * 40, encoding="utf-8")
    res = Scanner(lib).scan("", extra=[str(tmp_path / "a" / "letter.txt"), str(tmp_path / "b" / "letter.txt"), str(tmp_path / "none.pdf")])
    assert sorted(d.name for d in res.docs) == ["letter (2).txt", "letter.txt"] and any("none.pdf" in w for w in res.warnings)


def test_analysis_time_grows_in_line_with_document_size(lib):
    """CPU time for pages four times as long must stay near four times (a runaway pattern gives sixteen or more).
    A ratio is used, not seconds, so that a slow or busy computer does not fail the build."""
    import time
    line = LETTER + "The field team records name, age, sex, mobile number and address in the mobile application. Line list shared with the state. "

    def cpu(times):
        res = ScanResult(docs=[Doc(f"{i}", f"letter {i}.pdf", ".pdf", pages=[Page(str(p), line * times) for p in range(1, 11)]) for i in range(12)])
        t = time.process_time()
        Scanner(lib).analyse(res)
        assert res.suggestions
        return time.process_time() - t

    cpu(2)                                      # warm up
    small = min(cpu(6), cpu(6))
    big = cpu(24)
    assert big < 6.5 * small, (small, big)


# ------------------------------------------------------------------ controls and policies
@pytest.mark.parametrize("text,q,expected", [
    ("Access is reviewed quarterly by the IT team.", "F4", "Quarterly or more often"),
    ("Audit logs are kept for one year.", "I3", "Yes – 1 year or more"),
    ("API interactions are logged to support audit.", "I3", "Yes – period not known"),
    ("All tablets are encrypted and password protected.", "E3", "Yes – all"),
    ("Data is deleted from the device after upload.", "E4", "Yes – defined"),
    ("Paper registers are kept under lock and key.", "E5", "Yes"),
    ("Servers are hosted on AWS in the Mumbai region.", "E2", "Known – India"),
    ("The platform is hosted on Amazon Web Services.", "E2", None),
    ("Data held in AWS storage services is encrypted at rest.", "E3", None),
    ("There is no breach management procedure.", "I1", None),
])
def test_control_evidence(lib, tmp_path, text, q, expected):
    assert value(scan(lib, tmp_path, {"SOP manual.txt": "Standard operating procedure. " + text}), q) == expected


def test_draft_policy_is_marked(lib, tmp_path):
    p = tmp_path / "pol"
    p.mkdir()
    (p / "Policy.txt").write_text("Data Privacy Policy Version : 0.6. The Data Protection Officer is the grievance officer.", encoding="utf-8")
    pol = Scanner(lib).load_policies(p)
    res = scan(lib, tmp_path, {"l.txt": LETTER}, policies=pol)
    assert "draft" in res.suggestions["J3"].reason and res.policies == ["Policy.txt (draft)"]


# ------------------------------------------------------------------ external sharing
def test_no_internal_names_in_outputs_or_screens(lib, tmp_path):
    import inspect
    from ropa_tool.core import config, exporters, readers
    from ropa_tool.core import scan as sc
    from ropa_tool.ui import main_window, widgets
    out = export_all(lib, Assessment(programme="P"), tmp_path / "o", None, which=("ropa", "report", "dpia"))
    text = "\n".join(str(c.value) for p in (out[0], out[2]) for ws in openpyxl.load_workbook(p) for r in ws.iter_rows() for c in r if c.value)
    d = Document(out[1])
    text += "\n".join(x.text for x in d.paragraphs) + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)
    text += "".join(inspect.getsource(m) for m in (config, engine, exporters, readers, sc, main_window, widgets))
    assert not re.search(r"(?i)internal only|confidential draft", text)


def test_self_check_mode(lib, qtbot, tmp_path, monkeypatch):
    """The mode used to test the finished .exe must itself work."""
    import fixtures
    from PySide6.QtWidgets import QApplication, QMessageBox
    from ropa_tool import selftest
    from ropa_tool.ui import main_window as mw
    for k in ("information", "critical", "warning", "question"):
        monkeypatch.setattr(QMessageBox, k, getattr(QMessageBox, k))
    monkeypatch.setattr(mw, "SETTINGS_FILE", tmp_path / "s.json")
    code = selftest.run(QApplication.instance(), str(fixtures.build(tmp_path / "docs")), str(tmp_path / "o"))
    rep = json.loads((tmp_path / "o" / "selftest.json").read_text(encoding="utf-8"))
    assert [c for c in rep["failed"] if "OCR" not in c["check"] and "scanned" not in c["check"]] == [] and (code == 0 or rep["failed"])


# ------------------------------------------------------------------------ blank templates
TEMPLATES = Path(__file__).resolve().parents[2] / "templates"


def _values(res):
    return {q: s.value for q, s in res.suggestions.items()}


def test_blank_templates_are_not_evidence(lib, tmp_path):
    import shutil
    import fixtures
    alone = tmp_path / "alone"
    alone.mkdir()
    for f in TEMPLATES.glob("*.*x"):
        shutil.copy(f, alone)
    res = Scanner(lib).scan(alone)
    assert len(res.docs) == 2 and not res.suggestions and not res.states
    assert any("Blank template" in d.note and d.doc_type == "DT99" for d in res.docs)
    prog = fixtures.build(tmp_path / "prog")
    before = Scanner(lib).scan(prog)
    for f in TEMPLATES.glob("*.*x"):
        shutil.copy(f, prog)
    after = Scanner(lib).scan(prog)
    assert _values(before) == _values(after)
    assert before.supplied == after.supplied and set(before.flags) == set(after.flags)


def test_filled_part_of_a_template_still_counts(lib, tmp_path):
    from docx import Document
    d = Document(next(TEMPLATES.glob("*Mapping*.docx")))
    p = next(x for x in d.paragraphs if x.text.startswith("[State who is"))
    p.text = "Records are stored on AWS and shared by WhatsApp in Rajasthan."
    d.save(tmp_path / "part filled.docx")
    res = Scanner(lib).scan(tmp_path)
    assert "AWS / Azure / Google Cloud" in res.suggestions["E1"].value and "Rajasthan" in res.states and "C9" not in res.suggestions
    assert "Blank template" not in res.docs[0].note


def test_bracketed_facts_are_kept(lib, tmp_path):
    from docx import Document
    d = Document()
    d.add_paragraph("Records are stored on AWS [Mumbai region] and shared by WhatsApp in Rajasthan [see clause 7.2].")
    d.save(tmp_path / "sop.docx")
    res = Scanner(lib).scan(tmp_path)
    assert "AWS / Azure / Google Cloud" in res.suggestions["E1"].value and "Rajasthan" in res.states


def test_public_templates(lib, tmp_path):
    import openpyxl
    x = next(TEMPLATES.glob("*Sheet*.xlsx"))
    ws = openpyxl.load_workbook(x)["Data Flow Sheet"]
    assert not [c.value for r in ws.iter_rows(min_row=3) for c in r if c.value]
    for f in TEMPLATES.glob("*.*x"):
        import zipfile
        with zipfile.ZipFile(f) as z:
            assert not any("webextension" in n or n.endswith("custom.xml") for n in z.namelist())
