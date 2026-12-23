"""End-to-end GUI test (offscreen): new assessment → documents → programme → questionnaire → gaps → override → export → reopen."""
import json
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMessageBox, QRadioButton

import fixtures
from ropa_tool.core import engine
from ropa_tool.ui import main_window as mw
from ropa_tool.ui.widgets import QuestionCard


@pytest.fixture
def win(qtbot, tmp_path, monkeypatch):
    monkeypatch.setattr(mw, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(mw, "data_dir", lambda: _dd(tmp_path))
    monkeypatch.setattr(mw, "policy_store", lambda: _dd(tmp_path) / "policy_pack.json")
    msgs = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: msgs.append(("info", a[2])))
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: msgs.append(("critical", a[2])))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    w = mw.MainWindow()
    w.msgs = msgs
    qtbot.addWidget(w)
    w.show()
    return w


def _dd(tmp):
    d = tmp / "data"
    (d / "assessments").mkdir(parents=True, exist_ok=True)
    (d / "logs").mkdir(parents=True, exist_ok=True)
    return d


def test_guarded_navigation(win):
    win.goto(3)
    assert win.stack.currentIndex() == 0
    assert win.msgs and "Start a new assessment" in win.msgs[-1][1]


def test_full_flow(win, qtbot, tmp_path, monkeypatch):
    win.new_assessment()
    assert win.stack.currentIndex() == 1 and win.a.programme == ""       # documents come first; no name is asked

    # documents: a folder plus one single file
    folder = fixtures.build(tmp_path / "docs")
    extra = tmp_path / "Extra note.txt"
    extra.write_text("Programme: “Community Health Mission Programme”. The field team records data in the mobile application.", encoding="utf-8")
    win.add_sources([str(folder), str(extra)])
    win.start_scan()
    qtbot.waitUntil(lambda: win.worker is None, timeout=180000)
    assert win.a.scan and win.doc_table.rowCount() == len(win.a.scan.docs)
    assert any("Extra note" in d.name for d in win.a.scan.docs)
    assert win.a.programme and win.a.filled["programme"] == "documents"     # filled from the documents
    assert win.a.prepared_by

    # untick a state
    it = win.state_list.item(0)
    st = it.data(Qt.UserRole)
    it.setCheckState(Qt.Checked)
    assert st in win.a.selected_states
    it.setCheckState(Qt.Unchecked)
    assert st not in win.a.selected_states

    # change a document type
    row = next(i for i, d in enumerate(win.a.scan.docs) if win.doc_table.cellWidget(i, 1))
    cb = win.doc_table.cellWidget(row, 1)
    cb.setCurrentIndex((cb.currentIndex() + 1) % cb.count())
    assert win.a.scan.docs[row].type_locked
    qtbot.wait(50)

    # programme: a typed name is kept, also after reading the documents again
    win.goto(2)
    win.f_prog.clear()
    qtbot.keyClicks(win.f_prog, "Pilot programme")
    assert win.a.programme == "Pilot programme" and win.a.filled["programme"] == "user"
    win.f_by.clear()
    qtbot.keyClicks(win.f_by, "Deepak")
    qtbot.waitUntil(lambda: win.save_path and win.save_path.exists() and "Deepak" in win.save_path.read_text(encoding="utf-8"), timeout=5000)
    engine.fill_programme(win.a, win.a.scan, "Someone Else")
    assert win.a.programme == "Pilot programme" and win.a.prepared_by == "Deepak"

    # activities
    monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("Health camp", True))
    win.add_activity()
    assert [a.name for a in win.a.activities] == ["Main activity", "Health camp"]
    assert all(act.answers for act in win.a.activities)                   # suggestions applied to every activity

    # questionnaire: answer C1 = None on the main activity
    win.current_activity = win.a.activities[0].id
    win.goto(3)
    sec = next(i for i, s in enumerate(win.sec_names) if s.startswith("C"))
    win.sections.setCurrentRow(sec)
    card = next(c for c in win.cards if c.q.id == "C1")
    btn = next(b for b in card.inputs if b.text() == "None")
    win.q_scroll.ensureWidgetVisible(card)
    assert btn.isVisible(), "radio not visible"
    from PySide6.QtCore import QPoint
    qtbot.mouseClick(btn, Qt.LeftButton, pos=QPoint(8, btn.height() // 2))   # on the radio indicator
    assert win.a.activities[0].answers["C1"] == {"value": "None", "source": "user", "note": ""}

    # confirm all suggestions in a section
    win._confirm_section()
    assert not any(v["source"] == "suggested" for q, v in win.a.activities[0].answers.items() if q.startswith("C"))

    # gaps
    win.goto(4)
    win.g_filter.setCurrentIndex(3)
    ids = [g.rule.id for g in win.g_shown]
    win.g_table.selectRow(ids.index("G01"))
    assert "G01" in win.g_title.text()
    assert next(g for g in win.g_results if g.rule.id == "G01").status == engine.FIRE
    win.g_override.setCurrentText(engine.PASS)
    win.g_note.setText("Notice shown in app")
    win._save_override()
    assert next(g for g in win.g_results if g.rule.id == "G01").status == engine.PASS

    # export
    win.goto(5)
    out = tmp_path / "out"
    win.x_out.setText(str(out))
    win.do_export()
    files = sorted(p.name for p in out.iterdir())
    assert len(files) == 2 and win.x_results.count() == 2      # DPIA is a later phase: off by default
    assert any(f.endswith("Data-Flow-Mapping.docx") for f in files)

    # reopen from disk
    win.save_now()
    path = win.save_path
    win.a = None
    win.open_path(path)
    assert win.a.programme == "Pilot programme" and win.a.activities[0].overrides["G01"]["status"] == engine.PASS


def test_remove_last_activity_blocked(win, monkeypatch):
    win.new_assessment()
    win.goto(2)
    win.act_list.setCurrentRow(0)
    win.remove_activity()
    assert len(win.a.activities) == 1 and "at least one" in win.msgs[-1][1]


def test_suggestion_card_confirm(qtbot, lib):
    from ropa_tool.core.model import Suggestion
    q = lib.questions["G3"]
    c = QuestionCard(q, {"value": ["WhatsApp"], "source": "suggested", "note": ""}, Suggestion(["WhatsApp"], "found in form"))
    qtbot.addWidget(c)
    got = []
    c.changed.connect(lambda qid, a: got.append(a))
    assert c.status.text() == "Suggested" and not c.accept_btn.isHidden()
    c.note.setText("checked with field team")
    assert got[-1]["source"] == "suggested"           # a note alone does not confirm
    c._accept()
    assert got[-1]["source"] == "user" and c.status.text() == "Answered"
    c.clear()
    assert got[-1]["value"] is None


def test_other_needs_text(qtbot, lib):
    c = QuestionCard(lib.questions["A2"], None, None)
    qtbot.addWidget(c)
    got = []
    c.changed.connect(lambda qid, a: got.append(a))
    assert [b.text() for b in c.inputs][:6] == ["Piramal Foundation", "PSMRI", "Kaivalya Education Foundation", "Piramal School of Leadership",
                                                "Sangam Collaborative", "Others (please specify)"]
    next(b for b in c.inputs if b.text().startswith("Others")).setChecked(True)
    assert c.status.text() == "Please specify" and not c.other.isHidden()
    c.other.setText("Enable Health Society")
    assert got[-1]["other"] == "Enable Health Society" and c.status.text() == "Answered"
    again = QuestionCard(lib.questions["A2"], got[-1], None)              # reopened from a saved file
    qtbot.addWidget(again)
    assert again.other.text() == "Enable Health Society" and again.status.text() == "Answered"
    next(b for b in c.inputs if b.text() == "PSMRI").setChecked(True)
    assert c.other.isHidden() and "other" not in got[-1]


def test_enter_by_hand_without_documents(win, tmp_path):
    win.new_assessment()
    win.goto(2)
    assert "type it" in win.f_src["programme"].text()
    for i in (3, 4, 5):
        win.goto(i)
    win.x_out.setText(str(tmp_path / "hand"))
    win.x_dpia.setChecked(True)
    win.do_export()
    assert len(list((tmp_path / "hand").iterdir())) == 3 and not [m for m in win.msgs if m[0] == "critical"]


def test_gap_opens_its_question(win):
    win.new_assessment()
    win.goto(4)
    win.open_question("I1")
    assert win.stack.currentIndex() == 3 and any(c.q.id == "I1" for c in win.cards)


def test_moved_folder_and_nothing_selected(win, tmp_path):
    win.new_assessment()
    win.start_scan()
    assert "Choose a folder or add files" in win.msgs[-1][1]
    win.a.folder = str(tmp_path / "gone")
    win.start_scan()
    assert "could not be found" in win.msgs[-1][1] and win.worker is None


def test_policy_pack_supports_every_programme(win, tmp_path):
    p = tmp_path / "pol"
    p.mkdir()
    (p / "Breach procedure.txt").write_text("Data Breach Management Procedure. Version : 1.0. The Data Privacy Officer keeps a breach register.", encoding="utf-8")
    d = tmp_path / "prog"
    d.mkdir()
    (d / "letter.txt").write_text("The field team records data in the mobile application in Bihar.", encoding="utf-8")
    win.new_assessment()
    win.a.scan = win._scanner().scan(d)
    assert "I1" not in win.a.scan.suggestions
    win.load_policy_folder(str(p))
    assert win.a.scan.suggestions["I1"].value == "Yes" and "Confirm that this programme follows it" in win.a.scan.suggestions["I1"].reason
    g = next(x for x in engine.evaluate_rules(win.lib, win.a.activities[0], win.a.scan) if x.rule.id == "G33")
    assert g.status == engine.VERIFY                                       # a policy alone never closes a gap
    assert len(win._load_policies()) == 1                                  # kept for the next programme


def test_bad_custom_rule_library_falls_back(win, tmp_path):
    bad = tmp_path / "bad.xlsx"
    bad.write_text("x")
    win.settings["rule_library"] = str(bad)
    win._load_rules()
    assert win.lib is not None and "built-in" in win.lib_error


def test_corrupt_saved_file(win, tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{")
    win.open_path(p)
    assert win.a is None and win.msgs[-1][0] == "critical"
