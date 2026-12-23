"""Runs the finished app end to end without a person: "ROPA Assistant.exe" --self-test <documents> <output> [policies].

Uses the real window and buttons, a separate data folder inside <output>, and writes selftest.json with every check."""
from __future__ import annotations

import json
import os
import re
import time
import traceback
from pathlib import Path


def run(app, docs: str, out: str, policies: str = "") -> int:
    from PySide6.QtWidgets import QMessageBox

    from .core import engine
    from .core.config import APP_VERSION
    from .core.model import Assessment
    from .ui.main_window import MainWindow

    root = Path(out)
    root.mkdir(parents=True, exist_ok=True)
    checks, messages, info = [], [], {"version": APP_VERSION}

    def ok(name, cond, detail=""):
        checks.append({"check": name, "ok": bool(cond), "detail": str(detail)[:400]})

    for kind in ("information", "critical", "warning"):
        setattr(QMessageBox, kind, staticmethod(lambda *a, _k=kind, **k: messages.append((_k, str(a[2])[:300]))))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.Yes)

    def shot(name):
        app.processEvents()
        app.processEvents()
        w.grab().save(str(root / f"{name}.png"))

    try:
        w = MainWindow()
        w.resize(1366, 768)
        w.show()
        ok("rule library loads", w.lib and not w.lib_error, w.lib.version if w.lib else w.lib_error)
        shot("0-home")
        w.new_assessment()
        w.start_scan()
        ok("reading without a selection is refused politely", messages and "Choose a folder" in messages[-1][1])
        w.add_sources([docs])
        t = time.time()
        w.start_scan()
        while w.worker and time.time() - t < 1800:
            app.processEvents()
            time.sleep(0.01)
        s = w.a.scan
        info["seconds"] = round(time.time() - t, 1)
        ok("documents read", s and s.readable() > 0, f"{s.readable() if s else 0} read")
        ok("OCR available", s.ocr_available)
        ok("scanned pages were read", any(p.ocr for d in s.docs for p in d.pages) or not any(d.ext in (".jpg", ".jpeg", ".png") for d in s.docs))
        ok("skipped files carry a reason", all(d.note for d in s.docs if d.status == "skipped"))
        info["documents"] = [[d.name, d.doc_type, d.status, len(d.pages), d.note] for d in s.docs]
        info["suggestions"] = {k: [v.value, v.hits[0].doc if v.hits else ""] for k, v in s.suggestions.items()}
        for q, v in s.suggestions.items():
            opts = w.lib.questions[q].options
            vals = v.value if isinstance(v.value, list) else [v.value]
            ok(f"suggestion {q} is a valid answer", not opts or all(x in opts for x in vals), vals)
        shot("1-documents")
        if policies:
            before = {k: v.value for k, v in s.suggestions.items()}
            w.load_policy_folder(policies)
            ok("policies add support without changing document answers",
               all(w.a.scan.suggestions.get(k) and w.a.scan.suggestions[k].value == v for k, v in before.items()), w.a.scan.policies)
        w.goto(2)
        info["programme"] = [w.a.programme, w.a.function, w.a.prepared_by, w.a.selected_states]
        ok("programme details filled", w.a.programme and w.a.prepared_by, info["programme"])
        shot("2-programme")
        w.f_prog.setText("Typed name")
        w._prog_changed("programme")
        engine.fill_programme(w.a, w.a.scan, "x")
        ok("typed programme name is kept", w.a.programme == "Typed name")
        w.a.programme = info["programme"][0]
        act = w.a.activities[0]
        for i in range(len(w.lib.questions_by_section())):
            w.goto(3)
            w.sections.setCurrentRow(i)
            app.processEvents()
        w.sections.setCurrentRow(0)
        shot("3-questionnaire")
        res = engine.evaluate_rules(w.lib, act, w.a.scan)
        info["before confirming"] = engine.summary(res)
        ok("nothing unconfirmed is shown as no risk", not [g.rule.id for g in res if g.status == engine.PASS and g.rule.questions
                                                          and not any(act.answers.get(q, {}).get("source") == "user" for q in g.rule.questions)])
        other = next(c for c in w.cards if c.q.id == "A2")
        next(b for b in other.inputs if b.text().startswith("Others")).setChecked(True)
        ok("'Others' asks for the name", other.status.text() == "Please specify")
        other.other.setText("Sample Entity")
        ok("'Others' text reaches the ROPA", "Sample Entity" in engine.grouped_partners(act, []))
        for i in range(len(w.sec_names)):
            w.sections.setCurrentRow(i)
            w._confirm_section()
        ok("all suggestions can be confirmed", engine.progress(w.lib, act)[1] == 0)
        w.goto(4)
        info["after confirming"] = engine.summary(w.g_results)
        shot("4-gaps")
        gid = w.g_shown[0].rule.id
        w.g_override.setCurrentText(engine.PASS)
        w.g_note.setText("Self-test note")
        w._save_override()
        ok("reviewer decision is applied", next(g for g in w.g_results if g.rule.id == gid).status == engine.PASS, gid)
        w.open_question("I1")
        ok("a gap opens its question", w.stack.currentIndex() == 3 and any(c.q.id == "I1" for c in w.cards))
        w.goto(5)
        w.x_out.setText(str(root / "exports"))
        w.x_dpia.setChecked(True)
        w.do_export()
        shot("5-export")
        files = sorted((root / "exports").glob("*"))
        ok("three files exported", w.x_results.count() == 3, [f.name for f in files])
        import docx
        import openpyxl
        text = ""
        for f in files:
            if f.suffix == ".xlsx":
                wb = openpyxl.load_workbook(f)
                for ws in wb:
                    for r in ws.iter_rows():
                        for c in r:
                            if c.value is not None:
                                text += f"{c.value}\n"
                if "Sources" in wb.sheetnames:
                    row = [c.value for c in wb.worksheets[0][3]][:19]
                    ok("no blank cell in the ROPA row", len(row) == 19 and all(str(x or "").strip() for x in row))
                    ok("every ROPA value has a source", all(r[4] for r in wb["Sources"].iter_rows(min_row=2, values_only=True)))
            elif f.suffix == ".docx":
                d = docx.Document(f)
                body = "\n".join(p.text for p in d.paragraphs) + "\n".join(c.text for t_ in d.tables for r in t_.rows for c in r.cells)
                text += body
                ok("report sections present", all(x in body for x in ("1. Scoping", "2. Consent Mechanism", "3. Purpose of Data Collection", "Data Collected",
                                                                     "Who has access to the Data?", "Risks and Recommendations", "Next Steps and Actionables")))
        ok("no phone or Aadhaar number in the outputs", not re.search(r"(?<!\d)(?:[6-9]\d{9}|\d{4} \d{4} \d{4})(?!\d)", text))
        w.save_now()
        b = Assessment.load(w.save_path)
        ok("saved file reopens unchanged", b.activities[0].answers == act.answers and b.activities[0].overrides == act.overrides)
        w.open_path(w.save_path)
        ok("saved file opens in the app", w.stack.currentIndex() == 2 and w.a.programme == b.programme)
        ok("no error message was shown", not [m for m in messages if m[0] == "critical"], messages)
    except Exception:  # noqa: BLE001
        ok("no unexpected error", False, traceback.format_exc()[-400:])
    info["messages"] = messages
    bad = [c for c in checks if not c["ok"]]
    (root / "selftest.json").write_text(json.dumps({"passed": len(checks) - len(bad), "failed": bad, "checks": checks, "info": info},
                                                   ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 1 if bad else 0


def isolate(out: str) -> None:
    """Keep the user's own assessments and settings untouched."""
    p = Path(out) / "data"
    p.mkdir(parents=True, exist_ok=True)
    os.environ["APPDATA" if os.name == "nt" else "XDG_DATA_HOME"] = str(p)
