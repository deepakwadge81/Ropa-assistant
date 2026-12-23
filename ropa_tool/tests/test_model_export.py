"""Persistence and the three exports (ROPA with and without a template, Word report, DPIA workbook)."""
import json
import subprocess
import sys
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from ropa_tool.core.exporters import DISCLAIMER, export_all, safe_name, writable
from ropa_tool.core.model import Assessment
from ropa_tool.core.scan import Scanner

import fixtures
from conftest import make_activity
from test_engine import SAMPLE


@pytest.fixture(scope="module")
def assessment(lib, tmp_path_factory):
    folder = fixtures.build(tmp_path_factory.mktemp("p") / "prog")
    a = Assessment(programme="Sample Programme / Phase: One*", function="Public Health", prepared_by="QA")
    a.folder = str(folder)
    a.scan = Scanner(lib).scan(folder)
    a.activities[0].name = "Screening"
    a.activities[0].answers = make_activity(lib, SAMPLE).answers
    a.add_activity("Reporting", copy_from=a.activities[0])
    a.selected_states = ["Rajasthan", "Maharashtra"]
    return a


def test_roundtrip(tmp_path, assessment):
    p = tmp_path / "a.json"
    assessment.save(p)
    b = Assessment.load(p)
    assert b.to_json() == assessment.to_json()
    assert b.scan.docs[0].pages[0].text == assessment.scan.docs[0].pages[0].text
    assert not list(tmp_path.glob("*.tmp"))


def test_copy_is_deep(assessment):
    a, b = assessment.activities
    b.answers["C1"]["value"] = "Written"
    assert a.answers["C1"]["value"] == "Verbal script"
    b.answers["C1"]["value"] = "Verbal script"


def test_corrupt_file_raises(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{not json")
    with pytest.raises(Exception):
        Assessment.load(p)


def test_unicode_and_old_fields(tmp_path):
    a = Assessment(programme="टीबी मुक्त")
    p = tmp_path / "u.json"
    a.save(p)
    d = json.loads(p.read_text(encoding="utf-8"))
    d["unknown_future_field"] = 1
    p.write_text(json.dumps(d), encoding="utf-8")
    assert Assessment.load(p).programme == "टीबी मुक्त"


def test_safe_name():
    n = safe_name('Sample Programme / Phase: One*?<>|"')
    assert not any(c in n for c in '/\\:*?"<>|')


def test_writable_avoids_locked(tmp_path):
    p = tmp_path / "x.xlsx"
    p.write_text("x")
    import os
    if sys.platform != "win32" and os.geteuid() != 0:
        p.chmod(0o444)
        q = writable(p)
        assert q != p and "(2)" in q.name


@pytest.fixture(scope="module")
def outputs(lib, assessment, tmp_path_factory):
    return export_all(lib, assessment, tmp_path_factory.mktemp("out"), None, which=("ropa", "report", "dpia"))


def test_default_export_is_ropa_and_mapping(lib, assessment, tmp_path):
    out = export_all(lib, assessment, tmp_path, None)
    names = sorted(p.name for p in out)
    assert len(names) == 2 and names[0].endswith("Data-Flow-Mapping.docx") and names[1].endswith("ROPA-Data-Flow.xlsx")


def test_three_files(outputs):
    assert len(outputs) == 3 and all(p.exists() and p.stat().st_size > 0 for p in outputs)
    for p in outputs:
        assert all(c.isalnum() or c in " .-_()" for c in p.name), p.name


def make_template(lib, path, sample=True):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "My sheet"
    ws["A1"] = "Our own title"
    for f in lib.ropa:
        ws.cell(2, f.col).value = f.header
    if sample:
        ws["A3"], ws["B3"] = "Sample row", "to be removed"
    wb.save(path)
    return path


def test_ropa_in_own_template(lib, assessment, tmp_path):
    t = make_template(lib, tmp_path / "tpl.xlsx")
    p = export_all(lib, assessment, tmp_path / "o", t, which=("ropa",))[0]
    wb = openpyxl.load_workbook(p)
    ws = wb["My sheet"]
    assert ws["A1"].value == "Our own title" and [c.value for c in ws[2]][:19] == [f.header for f in lib.ropa]
    rows = [r for r in ws.iter_rows(min_row=3, values_only=True) if any(r)]
    assert len(rows) == 2 and "Screening" in str(rows[0][0]) and "Reporting" in str(rows[1][0])
    for n in ("Sources", "Gap register", "Open questions", "Documents to request", "Documents reviewed"):
        assert n in wb.sheetnames
    flat = " ".join(str(c) for r in rows for c in r if c)
    import re
    assert not re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", flat)               # no live numbers leak into the ROPA


def test_ropa_fallback_without_template(lib, assessment, tmp_path):
    out = export_all(lib, assessment, tmp_path, tmp_path / "missing.xlsx", which=("ropa",))
    wb = openpyxl.load_workbook(out[0])
    assert wb.active.max_row >= 3


def test_ropa_with_unrelated_template(lib, assessment, tmp_path):
    t = tmp_path / "t.xlsx"
    wb = openpyxl.Workbook()
    wb.active.append(["Just", "a", "sheet"])
    wb.save(t)
    out = export_all(lib, assessment, tmp_path, t, which=("ropa",))
    assert "Template notes" in openpyxl.load_workbook(out[0]).sheetnames or openpyxl.load_workbook(out[0]).active.max_row >= 3


def _doc_text(p):
    d = Document(p)
    return "\n".join(x.text for x in d.paragraphs) + "\n" + "\n".join(c.text for t in d.tables for r in t.rows for c in r.cells)


def test_report(outputs):
    p = next(x for x in outputs if x.name.endswith("Data-Flow-Mapping.docx"))
    text = _doc_text(p)
    assert DISCLAIMER[:40] in text
    for must in ("DATA FLOW MAPPING", "1. Scoping", "2. Consent Mechanism", "3. Purpose of Data Collection", "Data Collected",
                 "Who Collects the Data?", "Where is the Data Stored?", "Who is the Data Shared with?", "Who has access to the Data?",
                 "Risks and Recommendations", "Data Collection", "Data Processing and Sharing", "[Severe]", "Recommendation",
                 "Next Steps and Actionables", "Review and sign-off", "Data Protection Officer", "Screening", "Reporting",
                 "13 May 2027", "Evidence:"):
        assert must in text, must
    import re
    assert not re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", text)


def test_report_without_recommendations(lib, assessment, tmp_path):
    out = export_all(lib, assessment, tmp_path, None, which=("report",), recommendations=False)
    text = _doc_text(out[0])
    assert "Next Steps and Actionables" not in text and "Recommendation" not in text and "[Severe]" in text


def test_report_severe_cells_are_dark(outputs):
    from docx.oxml.ns import qn
    p = next(x for x in outputs if x.name.endswith("Data-Flow-Mapping.docx"))
    fills = {c._tc.tcPr.find(qn("w:shd")).get(qn("w:fill")) for t in Document(p).tables for r in t.rows for c in r.cells
             if c._tc.tcPr is not None and c._tc.tcPr.find(qn("w:shd")) is not None}
    assert {"7F1D1D", "F1A984"} <= fills


def test_ropa_sources_sheet_and_no_blanks(outputs):
    p = next(x for x in outputs if x.name.endswith("ROPA-Data-Flow.xlsx"))
    wb = openpyxl.load_workbook(p)
    ws = wb[wb.sheetnames[0]]
    for r in ws.iter_rows(min_row=3, max_row=4, max_col=19, values_only=True):
        assert all(c not in (None, "") for c in r)
    src = wb["Sources"]
    rows = list(src.iter_rows(min_row=2, values_only=True))
    assert len(rows) == 38 and all(r[4] for r in rows)


def test_dpia_formulas_compute(outputs):
    p = next(x for x in outputs if x.name.endswith("DPIA.xlsx"))
    wb = openpyxl.load_workbook(p)
    assert any("Threshold" in s for s in wb.sheetnames) and any("Full" in s or "DPIA" in s for s in wb.sheetnames)
    recalc = Path("/root/.claude/skills/synced").glob("*/xlsx/scripts/recalc.py")
    script = next(iter(recalc), None)
    if not script:
        pytest.skip("recalc script not available")
    r = subprocess.run([sys.executable, str(script), str(p), "60"], capture_output=True, text=True)
    res = json.loads(r.stdout)
    assert res.get("status") == "success", res
