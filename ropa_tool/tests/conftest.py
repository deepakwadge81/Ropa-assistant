import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ropa_tool.core.config import default_rule_library  # noqa: E402
from ropa_tool.core.model import Activity  # noqa: E402
from ropa_tool.core.rules import RuleLibrary  # noqa: E402



@pytest.fixture(scope="session")
def lib():
    return RuleLibrary(default_rule_library())


@pytest.fixture(autouse=True)
def _isolated_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "appdata"))


def make_activity(lib, answers: dict, source="user") -> Activity:
    """answers: {qid: value}. Every value is checked against the question's options so tests cannot drift from the library."""
    act = Activity(id="t", name="Test")
    for q, v in answers.items():
        assert q in lib.questions, f"unknown question {q}"
        qq = lib.questions[q]
        if qq.kind in ("single", "multi") and qq.options:
            for x in (v if isinstance(v, list) else [v]):
                assert x in qq.options, f"{q}: '{x}' not in options {qq.options}"
        act.answers[q] = {"value": v, "source": source, "note": ""}
    return act


def status_of(results, rid):
    return next(r.status for r in results if r.rule.id == rid)
