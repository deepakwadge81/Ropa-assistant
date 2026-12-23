"""Static checks on the rule library: everything a reviewer could break in Excel is caught at load time."""
import ast
import shutil

import openpyxl
import pytest

from ropa_tool.core.rules import ALLOWED_FUNCS, RuleLibrary, RuleLibraryError


def test_counts(lib):
    assert len(lib.rules) == 40
    assert len(lib.questions) == 62
    risks = [r.risk for r in lib.rules.values()]
    assert (risks.count("High"), risks.count("Medium")) == (15, 21)
    assert len(lib.doc_types) >= 14 and "DT99" in lib.doc_types


def _calls(tree):
    for n in ast.walk(tree):
        if isinstance(n, ast.Call):
            yield n.func.id, [a.value for a in n.args]


@pytest.mark.parametrize("attr", ["logic", "confirm", "downgrade", "likely", "ask_dpo"])
def test_every_literal_is_a_real_option(lib, attr):
    """A typo in a rule ('Head of household' vs 'Head of household only') would silently never fire."""
    problems = []
    for r in lib.rules.values():
        tree = getattr(r, attr)
        if tree is None:
            continue
        for fn, args in _calls(tree):
            if fn in ("doc",):
                assert args[0] in lib.doc_types, f"{r.id}: unknown doc type {args[0]}"
                continue
            if fn == "flag":
                continue
            q, vals = args[0], args[1:]
            if q not in lib.questions:
                problems.append(f"{r.id}: unknown question {q}")
                continue
            opts = lib.questions[q].options
            for v in vals:
                ok = any(o.startswith(v) for o in opts) if fn == "starts" else v in opts
                if not ok:
                    problems.append(f"{r.id}.{attr}: {fn}({q!r}, {v!r}) – not an option of {q}: {opts}")
    assert not problems, "\n".join(problems)


def test_every_rule_has_recommendation_and_reference(lib):
    for r in lib.rules.values():
        assert r.recommendation.strip(), r.id
        assert r.dpdp.strip(), r.id
        assert r.risk in ("High", "Medium", "Low", "Info"), r.id


def test_flags_used_by_rules_are_produced_by_scanner(lib):
    import inspect
    from ropa_tool.core import scan
    src = inspect.getsource(scan)
    for r in lib.rules.values():
        for t in (r.logic, r.confirm):
            for fn, args in _calls(t):
                if fn == "flag":
                    assert f'"{args[0]}"' in src, f"{r.id}: flag {args[0]} is never raised by the scanner"


def test_suggestions_target_real_options(lib):
    """Scanner suggestions must be valid answers or they would be rejected by the questionnaire."""
    import inspect, re
    from ropa_tool.core import suggest
    src = inspect.getsource(suggest)
    for q in set(re.findall(r'"([A-L]\d{1,2})"', src)):
        assert q in lib.questions, q
    for q, value, _, _ in suggest.CONTROLS:
        assert value in lib.questions[q].options, (q, value)
    for q, terms in (("B1", suggest.B1_TERMS), ("D1", suggest.D1_TERMS), ("C2", suggest.NOTICE_PARTS)):
        assert {t[0] for t in terms} <= set(lib.questions[q].options), q
    assert set(suggest.DEMOGRAPHICS) <= set(lib.questions["B5"].options)
    assert set(suggest.B7_MAP.values()) <= set(lib.questions["B7"].options)
    labels = {t.label for t in lib.terms_in("Sensitive")}
    assert set(suggest.B7_MAP) <= labels


def test_entities_match_the_answer_options(lib):
    names = [t.label for t in lib.terms_in("Implementing entities")]
    assert names == ["Piramal Foundation", "PSMRI", "Kaivalya Education Foundation", "Piramal School of Leadership", "Sangam Collaborative"]
    assert lib.questions["A2"].options == names + ["Others (please specify)", "Don't know"]


def test_no_internal_names_in_the_library(lib):
    import re
    wb = openpyxl.load_workbook(lib.path)
    for ws in wb:
        for row in ws.iter_rows(values_only=True):
            for v in row:
                assert not (isinstance(v, str) and re.search(r"(?i)internal only|confidential draft", v)), v


@pytest.fixture
def lib_copy(tmp_path):
    from ropa_tool.core.config import default_rule_library
    p = tmp_path / "rules.xlsx"
    shutil.copy(default_rule_library(), p)
    return p


def _set_logic(path, rule_id, expr, col_name="Logic (app)"):
    wb = openpyxl.load_workbook(path)
    ws = wb["4_Gap_Rules"]
    hdr_row = next(r for r in range(1, 5) if ws.cell(r, 1).value == "Rule ID")
    col = next(c for c in range(1, ws.max_column + 1) if ws.cell(hdr_row, c).value == col_name)
    for r in range(hdr_row + 1, ws.max_row + 1):
        if ws.cell(r, 1).value == rule_id:
            ws.cell(r, col).value = expr
    wb.save(path)


@pytest.mark.parametrize("expr", [
    '__import__("os").system("calc")',
    'open("x")',
    'is_("C1","None").__class__',
    'lambda: 1',
    'is_(C1, "None")',
    'is_("C1", 1)',
    'is_("C1","None") +',
    '[x for x in ()]',
    'exec("1")',
])
def test_dsl_rejects_unsafe_or_invalid(lib_copy, expr):
    _set_logic(lib_copy, "G01", expr)
    with pytest.raises(RuleLibraryError) as e:
        RuleLibrary(lib_copy)
    assert any("G01" in p for p in e.value.problems)


def test_unknown_question_reference_reported(lib_copy):
    _set_logic(lib_copy, "G01", 'is_("Z99","x")')
    with pytest.raises(RuleLibraryError) as e:
        RuleLibrary(lib_copy)
    assert "Z99" in " ".join(e.value.problems)


def test_missing_sheet_reported(lib_copy):
    wb = openpyxl.load_workbook(lib_copy)
    del wb["3_Questionnaire"]
    wb.save(lib_copy)
    with pytest.raises(RuleLibraryError) as e:
        RuleLibrary(lib_copy)
    assert "3_Questionnaire" in " ".join(e.value.problems)


def test_not_an_excel_file(tmp_path):
    p = tmp_path / "bad.xlsx"
    p.write_text("hello")
    with pytest.raises(RuleLibraryError):
        RuleLibrary(p)


def test_allowed_funcs_are_exactly_the_context_api():
    from ropa_tool.core.engine import Context
    for f in ALLOWED_FUNCS:
        assert hasattr(Context, f), f


def test_risk_scale_loaded(lib):
    names = [lv.level for lv in lib.risk_levels]
    assert names[:4] == ["Severe", "High", "Medium", "Low"] and names[4].startswith("No risk")
    assert lib.colour("High") == "BF4E14" and lib.colour("Medium") == "F1A984" and lib.colour("Low") == "FAE2D6"
    assert lib.severe_if is not None


def test_severe_condition_uses_real_options(lib):
    for fn, args in _calls(lib.severe_if):
        q, vals = args[0], args[1:]
        for v in vals:
            assert v in lib.questions[q].options, (q, v)


def test_base_ratings(lib):
    """Agreed base ratings must not change by accident."""
    expect = {"G12": "Medium", "G17": "Medium", "G26": "Medium", "G35": "Medium", "G30": "High", "G31": "High",
              "G05": "High", "G14": "High", "G16": "High", "G33": "High", "G11": "Medium", "G25": "Medium"}
    for rid, risk in expect.items():
        assert lib.rules[rid].risk == risk, rid


def test_bad_severe_expression_reported(lib_copy):
    wb = openpyxl.load_workbook(lib_copy)
    ws = wb["11_Risk_Scale"]
    hdr = next(r for r in range(1, 5) if ws.cell(r, 1).value == "Level")
    ws.cell(hdr + 1, 5).value = '__import__("os")'
    wb.save(lib_copy)
    with pytest.raises(RuleLibraryError) as e:
        RuleLibrary(lib_copy)
    assert "11_Risk_Scale" in " ".join(e.value.problems)


def test_old_library_without_risk_scale_still_loads(lib_copy):
    wb = openpyxl.load_workbook(lib_copy)
    del wb["11_Risk_Scale"]
    wb.save(lib_copy)
    lib2 = RuleLibrary(lib_copy)
    assert lib2.severe_if is None and lib2.risk_levels[0].level == "Severe"
