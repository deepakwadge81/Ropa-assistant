"""Readers, evidence and scanner on a synthetic folder with every edge case (E01–E26, TC19, TC20)."""
import pytest

from ropa_tool.core import evidence as ev
from ropa_tool.core.config import find_tesseract
from ropa_tool.core.model import Doc, Page
from ropa_tool.core.scan import Scanner

import fixtures

HAS_OCR = bool(find_tesseract())


@pytest.fixture(scope="module")
def folder(tmp_path_factory):
    return fixtures.build(tmp_path_factory.mktemp("prog") / "SampleProgramme")


@pytest.fixture(scope="module")
def result(lib, folder):
    return Scanner(lib).scan(folder)


def by_name(res, part):
    m = [d for d in res.docs if part in d.name]
    assert m, f"{part} not found in {[d.name for d in res.docs]}"
    return m[0]


# ------------------------------------------------------------------ evidence
def test_mask_phone_and_aadhaar():
    s = ev.mask("Call +91 9876543210 or 9123456789; Aadhaar 2345 6789 0123 and 234567890123. Year 2026, PIN 302001.")
    assert "9876543210" not in s and "9123456789" not in s and "2345 6789 0123" not in s and "234567890123" not in s
    assert "2026" in s and "302001" in s


def test_tc20_negation_detected():
    d = Doc("x", "mou.pdf", ".pdf", pages=[Page("1", "Personal data will not be shared with the donor.")])
    h = ev.find(d, ["shared with the donor"], "k", "c")
    assert h and h[0].negated


def test_negation_does_not_cross_sentences():
    d = Doc("x", "a", ".pdf", pages=[Page("1", "This is not optional. Data is shared with the donor.")])
    assert not ev.find(d, ["shared with the donor"], "k", "c")[0].negated


def test_proposed_practice_marked():
    d = Doc("x", "a", ".pdf", pages=[Page("1", "A grievance mechanism is proposed and will be set up by March.")])
    assert ev.find(d, ["grievance mechanism"], "k", "c")[0].proposed


def test_word_boundaries_and_acronyms():
    assert not ev.pattern("art").search("the party agreed")
    assert ev.pattern("data sharing").search("Data\n sharing agreement")
    assert ev.pattern("WHO").search("WHO guidelines") and not ev.pattern("WHO").search("who will")
    assert ev.pattern("UNOPS").search("by UNOPS.")


def test_devanagari_matching():
    assert ev.pattern("बिहार").search("पटना, बिहार।")
    assert not ev.pattern("बिहार").search("बिहारी")


def test_live_pii_density():
    d = Doc("x", "a", ".xlsx", pages=[Page("1", " ".join(f"98765{i:05d}" for i in range(20)))])
    assert ev.live_pii_density(d) == 20


# ------------------------------------------------------------------ readers / edge cases
@pytest.mark.parametrize("name,reason", [
    ("locked.pdf", "assword"), ("corrupt.pdf", ""), ("fake.docx", "damaged"), ("empty.txt", "Empty"),
    ("program.exe", "not supported"), ("~$MoU_draft.docx", "temporary"), ("Thumbs.db", "System"),
])
def test_tc19_bad_files_are_skipped_with_reason(result, name, reason):
    d = by_name(result, name)
    assert d.status == "skipped"
    assert reason.lower() in d.note.lower()


def test_hidden_folders_ignored(result):
    assert not [d for d in result.docs if ".git" in d.name]


def test_duplicate_detected(result):
    a, b = by_name(result, "MoU_NHM_Rajasthan"), by_name(result, "MoU_copy")
    assert {a.status, b.status} == {"ok", "duplicate"}


def test_every_format_read(result):
    for n in ("Vendor_Service_Agreement.docx", "Screening_form.docx", "line_list_export.xlsx", "Programme_overview.pptx",
              "notes.html", "utf16.txt", "policy.rtf", "mail.eml", "Bihar_letter_hindi.txt"):
        d = by_name(result, n)
        assert d.status in ("ok", "partial") and d.text.strip(), n
    assert "alert(1)" not in by_name(result, "notes.html").text
    assert "deleted after 2 years" in by_name(result, "utf16.txt").text
    assert "Purpose" in by_name(result, "Screening_form.docx").text      # tables read
    assert "Confidential" in by_name(result, "Vendor_Service_Agreement.docx").text   # headers read


def test_email_attachment_read(result):
    att = by_name(result, "attached_vendor.docx")
    assert att.parent and "processor" in att.text.lower()


def test_zip_members(result):
    names = [d.name for d in result.docs]
    assert any("readme.txt" in n for n in names)
    assert any("deep.txt" in n for n in names)          # nested zip
    assert by_name(result, "secret.txt").status == "skipped"
    evil = by_name(result, "evil.txt")
    assert evil.status == "skipped" and "Unsafe" in evil.note
    assert not (result and __import__("pathlib").Path(result.folder).parent.joinpath("evil.txt").exists())


@pytest.mark.skipif(not HAS_OCR, reason="Tesseract not installed")
def test_ocr_scanned_pdf_and_image(result):
    pdf = by_name(result, "Nashik_permission_letter.pdf")
    assert pdf.status == "ok" and "permission" in pdf.text.lower() and pdf.pages[0].ocr
    img = by_name(result, "Jharkhand_letter.jpg")
    assert "jharkhand" in img.text.lower()


def test_live_personal_data_flagged(result):
    assert by_name(result, "line_list_export.xlsx").contains_live_pii


def test_snippets_never_contain_raw_numbers(result):
    import re
    for h in result.hits + [x for v in result.flags.values() for x in v]:
        assert not re.search(r"(?<!\d)[6-9]\d{9}(?!\d)", h.snippet), h.snippet


# ------------------------------------------------------------------ classification & analysis
@pytest.mark.parametrize("name,dt", [
    ("MoU_NHM_Rajasthan", "DT02"), ("Grant_Support_Agreement", "DT03"), ("Vendor_Service_Agreement", "DT04"),
    ("Screening_form", "DT07"),
])
def test_classifier(result, name, dt):
    d = by_name(result, name)
    if d.status == "duplicate":                     # Windows sorts names case-insensitively, so the copy may be read first
        d = by_name(result, "MoU_copy")
    assert d.doc_type == dt


@pytest.mark.skipif(not HAS_OCR, reason="Tesseract not installed")
def test_letter_classified(result):
    assert by_name(result, "Nashik_permission_letter").doc_type == "DT05"


def test_flags(result):
    assert result.flags.get("donor_clause_risk")
    assert result.flags.get("retention_conflict")
    assert result.flags.get("entity_mismatch")
    assert result.flags.get("cross_border")


def test_states_found(result):
    assert "Rajasthan" in result.states
    assert "Bihar" in result.states        # from Hindi text


def test_suggestions_are_valid_answers(lib, result):
    assert result.suggestions
    for q, s in result.suggestions.items():
        qq = lib.questions[q]
        for v in (s.value if isinstance(s.value, list) else [s.value]):
            assert not qq.options or v in qq.options, (q, v)


def test_g3_whatsapp_suggested(result):
    assert "WhatsApp" in result.suggestions["G3"].value


def test_clause_check_for_vendor(result):
    vend = [c for c in result.clause_checks if "Vendor" in c.get("doc", "")]
    assert vend and any(c["status"].startswith("Found") for c in vend)


def test_reclassify_and_reanalyse(lib, result):
    sc = Scanner(lib)
    d = by_name(result, "Grant_Support_Agreement")
    d.doc_type, d.type_locked = "DT99", True
    sc.analyse(result)
    assert d.doc_type == "DT99"
    d.doc_type, d.type_locked = "DT03", False
    sc.analyse(result)
    assert d.doc_type == "DT03"


def test_cancel(lib, folder):
    calls = {"n": 0}
    def cancel():
        calls["n"] += 1
        return calls["n"] > 2
    res = Scanner(lib).scan(folder, cancel=cancel)
    assert any("cancelled" in w for w in res.warnings)


def test_missing_and_empty_folder(lib, tmp_path):
    assert "Folder not found." in Scanner(lib).scan(tmp_path / "nope").warnings
    (tmp_path / "e").mkdir()
    r = Scanner(lib).scan(tmp_path / "e")
    assert any("empty" in w for w in r.warnings) and not r.docs


def test_size_limit(lib, folder):
    r = Scanner(lib, max_mb=0).scan(folder)
    assert all(d.status == "skipped" for d in r.docs if d.size)


# ------------------------------------------------------------------ v1.1 evidence fixes
def _term(lib, label):
    return next(t for t in lib.terms_in("Indian states") if t.label == label)


def test_state_in_postal_address_ignored(lib):
    d = Doc("x", "letter.pdf", ".pdf", pages=[Page("1", "PSMRI, Bamunimaidam, Guwahati – 781 021 Assam, INDIA. Mobile …")])
    assert not Scanner._state_mentioned(d, _term(lib, "Assam"))
    d = Doc("x", "letter.pdf", ".pdf", pages=[Page("1", "Implementation in tribal districts of Assam and Odisha.")])
    assert Scanner._state_mentioned(d, _term(lib, "Assam"))


def test_new_delhi_is_not_delhi(lib):
    d = Doc("x", "l.pdf", ".pdf", pages=[Page("1", "Central TB Division, Nirman Bhawan, New Delhi")])
    assert not Scanner._state_mentioned(d, _term(lib, "Delhi"))


def test_pacta_header_words_are_not_evidence(lib, tmp_path):
    import openpyxl
    from ropa_tool.core.config import default_template
    wb = openpyxl.load_workbook(default_template())
    ws = wb.active
    for r in range(3, ws.max_row + 1):                    # keep only the header row: an empty Pacta sheet
        for c in range(1, ws.max_column + 1):
            ws.cell(r, c).value = None
    (tmp_path / "f").mkdir()
    wb.save(tmp_path / "f" / "Data Flow.xlsx")
    res = Scanner(lib).scan(tmp_path / "f")
    assert res.docs[0].doc_type == "DT13"
    for q in ("D2", "G3", "B3", "E1"):                    # 'Google Form', 'WhatsApp', 'Child', 'laptop' appear only in headers
        assert q not in res.suggestions, q


def test_inform_is_not_google_forms(lib, tmp_path):
    (tmp_path / "g").mkdir()
    (tmp_path / "g" / "note.txt").write_text("We inform the district. Daily data is kept on Google Drive.", encoding="utf-8")
    res = Scanner(lib).scan(tmp_path / "g")
    assert "Google Forms" not in (res.suggestions.get("D2").value if res.suggestions.get("D2") else [])
    (tmp_path / "g" / "note2.txt").write_text("Line lists are collected in Google Forms every day.", encoding="utf-8")
    res = Scanner(lib).scan(tmp_path / "g")
    assert "Google Forms" in res.suggestions["D2"].value


def test_purpose_and_people_suggested(lib, tmp_path):
    (tmp_path / "p").mkdir()
    (tmp_path / "p" / "Grant Support Agreement.txt").write_text(
        "GRANT SUPPORT AGREEMENT between the Funding Source and the Grantee. The purpose of this project is to screen tribal "
        "households for TB and link patients to treatment. The field team and ASHA workers record data. Disbursement and budget.",
        encoding="utf-8")
    res = Scanner(lib).scan(tmp_path / "p")
    assert "screen tribal households" in res.suggestions["A1"].value
    assert {"Beneficiaries / patients", "Household members"} <= set(res.suggestions["B1"].value)
    assert {"PF staff", "Government staff"} <= set(res.suggestions["D1"].value)
