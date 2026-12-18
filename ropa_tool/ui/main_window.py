"""Main window: Home · 1 Programme · 2 Documents · 3 Questionnaire · 4 Gaps · 5 Export."""
from __future__ import annotations

import json
import logging
import os
import traceback
from pathlib import Path

from PySide6.QtCore import QObject, QThread, QTimer, QUrl, Qt, Signal
from PySide6.QtGui import QDesktopServices, QAction
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog,
                               QFormLayout, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit,
                               QProgressBar, QPushButton, QScrollArea, QSpinBox, QSplitter, QStackedWidget,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from ..core import engine
from ..core.config import (APP_NAME, APP_VERSION, DEFAULT_MAX_FILE_MB, ORG, data_dir, default_rule_library,
                           default_template, find_tesseract)
from ..core.exporters import _based_on, export_all, stage_name
from ..core.model import Assessment
from ..core.rules import RuleLibrary, RuleLibraryError
from ..core.scan import Scanner
from .style import PILL, QSS, pill_style
from .widgets import EvidenceDialog, QuestionCard, button, card, label, pill

log = logging.getLogger("ropa.ui")
SETTINGS_FILE = data_dir() / "settings.json"
NAV = ["Home", "1  Programme", "2  Documents", "3  Questionnaire", "4  Gaps", "5  Export"]


def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_settings(s: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(s, indent=1), encoding="utf-8")
    except OSError as e:
        log.warning("Could not save settings: %s", e)


def page_widget() -> tuple[QWidget, QVBoxLayout]:
    w = QWidget()
    w.setObjectName("page")
    lay = QVBoxLayout(w)
    lay.setContentsMargins(28, 22, 28, 22)
    lay.setSpacing(14)
    return w, lay


class ScanWorker(QObject):
    progress = Signal(int, int, str)
    finished = Signal(object)
    failed = Signal(str)

    def __init__(self, scanner: Scanner, folder: str):
        super().__init__()
        self.scanner = scanner
        self.folder = folder
        self._cancel = False

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            res = self.scanner.scan(self.folder, lambda i, n, m: self.progress.emit(i, n, m), lambda: self._cancel)
            self.finished.emit(res)
        except Exception as e:  # noqa: BLE001
            log.exception("Scan failed")
            self.failed.emit(f"{e}\n\n{traceback.format_exc(limit=3)}")


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {APP_VERSION}")
        self.resize(1320, 860)
        self.setStyleSheet(QSS)
        self.settings = load_settings()
        self.lib: RuleLibrary | None = None
        self.lib_error = ""
        self.a: Assessment | None = None
        self.save_path: Path | None = None
        self.current_activity = ""
        self.thread: QThread | None = None
        self.worker: ScanWorker | None = None
        self._dirty = False
        self.autosave = QTimer(self)
        self.autosave.setSingleShot(True)
        self.autosave.setInterval(1200)
        self.autosave.timeout.connect(self.save_now)
        self._load_rules()
        self._build()
        self.goto(0)

    # ================================================================== infrastructure
    def _load_rules(self):
        path = Path(self.settings.get("rule_library") or default_rule_library())
        try:
            self.lib = RuleLibrary(path)
            self.lib_error = ""
        except RuleLibraryError as e:
            self.lib = None
            self.lib_error = "\n".join(e.problems[:15])
            if path != default_rule_library():
                try:
                    self.lib = RuleLibrary(default_rule_library())
                    self.lib_error = f"Custom rule library has problems, using the built-in one:\n{self.lib_error}"
                except RuleLibraryError:
                    pass

    def _build(self):
        root = QWidget()
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)
        side = QWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(220)
        sv = QVBoxLayout(side)
        sv.setContentsMargins(0, 0, 0, 12)
        b = QLabel(APP_NAME)
        b.setObjectName("brand")
        sv.addWidget(b)
        s = QLabel("DPDP data mapping, gaps and DPIA")
        s.setObjectName("brandsub")
        sv.addWidget(s)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        for n in NAV:
            self.nav.addItem(QListWidgetItem(n))
        self.nav.currentRowChanged.connect(self.goto)
        sv.addWidget(self.nav, 1)
        self.side_info = QLabel("")
        self.side_info.setStyleSheet("color:#C9D8E8; font-size:8.5pt; padding: 0 16px;")
        self.side_info.setWordWrap(True)
        sv.addWidget(self.side_info)
        sett = QPushButton("Settings")
        sett.setStyleSheet("color:white; background:transparent; border:1px solid rgba(255,255,255,0.4); margin: 8px 16px;")
        sett.clicked.connect(self.open_settings)
        sv.addWidget(sett)
        h.addWidget(side)
        self.stack = QStackedWidget()
        h.addWidget(self.stack, 1)
        self.setCentralWidget(root)
        self.pages = [self._home(), self._programme(), self._documents(), self._questionnaire(), self._gaps(), self._export()]
        for p in self.pages:
            self.stack.addWidget(p)
        self.statusBar().showMessage("Ready")
        m = self.menuBar().addMenu("Help")
        act = QAction("Open log folder", self)
        act.triggered.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(data_dir() / "logs"))))
        m.addAction(act)
        about = QAction("About", self)
        about.triggered.connect(lambda: QMessageBox.about(self, APP_NAME,
            f"<b>{APP_NAME} {APP_VERSION}</b><br>{ORG}<br><br>Runs fully offline. No data leaves this computer.<br>"
            f"Rule library: {self.lib.version if self.lib else 'not loaded'}<br><br>Output is a draft for review, not a legal opinion."))
        m.addAction(about)

    def goto(self, i: int):
        if i > 0 and self.a is None:
            if self.nav.currentRow() != 0:
                self.nav.blockSignals(True)
                self.nav.setCurrentRow(0)
                self.nav.blockSignals(False)
            QMessageBox.information(self, APP_NAME, "Start a new assessment or open a saved one first.")
            i = 0
        if i > 0 and self.lib is None:
            QMessageBox.critical(self, APP_NAME, "The rule library could not be loaded. Fix it in Settings.")
            i = 0
        self.nav.blockSignals(True)
        self.nav.setCurrentRow(i)
        self.nav.blockSignals(False)
        self.stack.setCurrentIndex(i)
        [self.refresh_home, self.refresh_programme, self.refresh_documents, self.refresh_questionnaire,
         self.refresh_gaps, self.refresh_export][i]()

    def touch(self):
        self._dirty = True
        self.statusBar().showMessage("Unsaved changes…")
        self.autosave.start()

    def save_now(self):
        if not self.a:
            return
        try:
            self.save_path = self.save_path or (data_dir() / "assessments" / f"{self.a.id}.json")
            self.a.rule_library = str(self.lib.path) if self.lib else ""
            self.a.save(self.save_path)
            self._dirty = False
            self.statusBar().showMessage(f"Saved automatically · {self.save_path.name}", 4000)
        except Exception as e:  # noqa: BLE001
            log.exception("Autosave failed")
            self.statusBar().showMessage(f"Could not save: {e}")
        self._side_info()

    def _side_info(self):
        if self.a:
            self.side_info.setText(f"<b>{self.a.programme or 'Untitled'}</b><br>{len(self.a.activities)} activit"
                                   f"{'y' if len(self.a.activities) == 1 else 'ies'}")
        else:
            self.side_info.setText("")

    def closeEvent(self, e):
        if self.worker:
            self.worker.cancel()
        if self.thread:
            self.thread.quit()
            self.thread.wait(3000)
        self.save_now()
        super().closeEvent(e)

    # ================================================================== HOME
    def _home(self):
        w, lay = page_widget()
        lay.addWidget(label("Welcome", "h1"))
        lay.addWidget(label("Create the ROPA (Pacta 19-column Data Flow Sheet) and the data flow mapping with risk identification "
                            "(Stop TB format) for a programme – fully offline. Answers save automatically.", "muted"))
        row = QHBoxLayout()
        new = button("New assessment", primary=True)
        new.clicked.connect(self.new_assessment)
        op = button("Open saved file…")
        op.clicked.connect(self.open_file)
        row.addWidget(new)
        row.addWidget(op)
        row.addStretch(1)
        lay.addLayout(row)
        c = card()
        cl = QVBoxLayout(c)
        cl.addWidget(label("Recent assessments", "h2"))
        self.recent = QListWidget()
        self.recent.itemDoubleClicked.connect(lambda it: self.open_path(Path(it.data(Qt.UserRole))))
        cl.addWidget(self.recent)
        ob = button("Open selected")
        ob.clicked.connect(lambda: self.recent.currentItem() and self.open_path(Path(self.recent.currentItem().data(Qt.UserRole))))
        cl.addWidget(ob, 0, Qt.AlignLeft)
        lay.addWidget(c, 1)
        self.status_card = card()
        sl = QVBoxLayout(self.status_card)
        sl.addWidget(label("System check", "h2"))
        self.status_lbl = label("")
        self.status_lbl.setTextFormat(Qt.RichText)
        sl.addWidget(self.status_lbl)
        lay.addWidget(self.status_card)
        return w

    def refresh_home(self):
        self.recent.clear()
        files = sorted((data_dir() / "assessments").glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for f in files[:30]:
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                it = QListWidgetItem(f"{d.get('programme') or 'Untitled'}   ·   updated {d.get('updated', '')[:16].replace('T', ' ')}")
                it.setData(Qt.UserRole, str(f))
                self.recent.addItem(it)
            except Exception:  # noqa: BLE001
                continue
        if not files:
            self.recent.addItem("No saved assessments yet.")
        tess = find_tesseract(self.settings.get("tesseract"))
        ok = "<span style='color:#046C4E'>●</span>"
        bad = "<span style='color:#9B1C1C'>●</span>"
        lines = []
        if self.lib:
            lines.append(f"{ok} Rule library: {self.lib.version or self.lib.path.name} – {len(self.lib.rules)} gap rules, "
                         f"{len(self.lib.questions)} questions")
        if self.lib_error:
            lines.append(f"{bad} Rule library problem: {self.lib_error.replace(chr(10), '<br>')}")
        lines.append(f"{ok if tess else bad} OCR for scanned documents: {'available' if tess else 'not found – scanned PDFs and images will not be read'}")
        lines.append(f"{ok} Data stays on this computer. Saved in: {data_dir()}")
        self.status_lbl.setText("<br>".join(lines))

    def new_assessment(self):
        if self.lib is None:
            QMessageBox.critical(self, APP_NAME, "The rule library could not be loaded. Fix it in Settings.")
            return
        name, ok = QInputDialog.getText(self, "New assessment", "Programme name:")
        if not ok:
            return
        self.save_now()
        self.a = Assessment(programme=name.strip())
        self.save_path = None
        self.current_activity = self.a.activities[0].id
        self.save_now()
        self.goto(1)

    def open_file(self):
        p, _ = QFileDialog.getOpenFileName(self, "Open assessment", str(data_dir() / "assessments"), "Assessment (*.json)")
        if p:
            self.open_path(Path(p))

    def open_path(self, p: Path):
        try:
            self.save_now()
            self.a = Assessment.load(p)
            self.save_path = p
            self.current_activity = self.a.activities[0].id
            self._side_info()
            self.goto(1)
        except Exception as e:  # noqa: BLE001
            log.exception("Open failed")
            QMessageBox.critical(self, APP_NAME, f"Could not open this file:\n{e}")

    # ================================================================== 1 PROGRAMME
    def _programme(self):
        w, lay = page_widget()
        lay.addWidget(label("1 · Programme", "h1"))
        c = card()
        f = QFormLayout(c)
        f.setContentsMargins(16, 14, 16, 14)
        self.f_prog = QLineEdit()
        self.f_func = QLineEdit()
        self.f_func.setPlaceholderText("e.g. Public Health – TB")
        self.f_by = QLineEdit()
        for wdg in (self.f_prog, self.f_func, self.f_by):
            wdg.textEdited.connect(self._prog_changed)
        f.addRow("Programme name", self.f_prog)
        f.addRow("Function", self.f_func)
        f.addRow("Prepared by", self.f_by)
        lay.addWidget(c)
        c2 = card()
        v = QVBoxLayout(c2)
        v.addWidget(label("Processing activities", "h2"))
        v.addWidget(label("Pacta asks for one row per distinct processing activity (for example: baseline survey, health camp, "
                          "reporting). Each activity has its own questionnaire and becomes one row in the ROPA.", "muted"))
        self.act_list = QListWidget()
        self.act_list.setMaximumHeight(170)
        v.addWidget(self.act_list)
        r = QHBoxLayout()
        for txt, fn in (("Add", self.add_activity), ("Duplicate (copy answers)", self.dup_activity),
                        ("Rename", self.rename_activity), ("Remove", self.remove_activity)):
            b = button(txt)
            b.clicked.connect(fn)
            r.addWidget(b)
        r.addStretch(1)
        v.addLayout(r)
        lay.addWidget(c2)
        nxt = button("Next: documents →", primary=True)
        nxt.clicked.connect(lambda: self.goto(2))
        lay.addWidget(nxt, 0, Qt.AlignRight)
        lay.addStretch(1)
        return w

    def refresh_programme(self):
        self.f_prog.setText(self.a.programme)
        self.f_func.setText(self.a.function)
        self.f_by.setText(self.a.prepared_by)
        self.act_list.clear()
        for a in self.a.activities:
            it = QListWidgetItem(a.name)
            it.setData(Qt.UserRole, a.id)
            self.act_list.addItem(it)
        self._side_info()

    def _prog_changed(self, *_):
        self.a.programme = self.f_prog.text().strip()
        self.a.function = self.f_func.text().strip()
        self.a.prepared_by = self.f_by.text().strip()
        self.touch()

    def _sel_activity(self):
        it = self.act_list.currentItem()
        return self.a.activity(it.data(Qt.UserRole)) if it else None

    def add_activity(self):
        n, ok = QInputDialog.getText(self, "Add activity", "Activity name (e.g. Health camp):")
        if ok and n.strip():
            act = self.a.add_activity(n.strip())
            if self.a.scan:
                engine.apply_suggestions(act, self.a.scan)
            self.touch()
            self.refresh_programme()

    def dup_activity(self):
        src = self._sel_activity()
        if not src:
            QMessageBox.information(self, APP_NAME, "Select an activity to duplicate.")
            return
        n, ok = QInputDialog.getText(self, "Duplicate activity", "New activity name:", text=f"{src.name} (copy)")
        if ok and n.strip():
            self.a.add_activity(n.strip(), copy_from=src)
            self.touch()
            self.refresh_programme()

    def rename_activity(self):
        a = self._sel_activity()
        if not a:
            return
        n, ok = QInputDialog.getText(self, "Rename activity", "Name:", text=a.name)
        if ok and n.strip():
            a.name = n.strip()
            self.touch()
            self.refresh_programme()

    def remove_activity(self):
        a = self._sel_activity()
        if not a:
            return
        if len(self.a.activities) == 1:
            QMessageBox.information(self, APP_NAME, "An assessment needs at least one activity.")
            return
        if QMessageBox.question(self, APP_NAME, f"Remove '{a.name}' and its answers?") == QMessageBox.Yes:
            self.a.activities = [x for x in self.a.activities if x.id != a.id]
            if self.current_activity == a.id:
                self.current_activity = self.a.activities[0].id
            self.touch()
            self.refresh_programme()

    # ================================================================== 2 DOCUMENTS
    def _documents(self):
        w, lay = page_widget()
        lay.addWidget(label("2 · Documents", "h1"))
        lay.addWidget(label("Select the programme folder (MoUs, agreements, approval letters, briefs, forms, SOPs…). Sub-folders, "
                            "e-mails (.eml) and ZIP files are included. Nothing is uploaded anywhere.", "muted"))
        r = QHBoxLayout()
        self.folder_edit = QLineEdit()
        self.folder_edit.setReadOnly(True)
        self.folder_edit.setPlaceholderText("No folder selected")
        r.addWidget(self.folder_edit, 1)
        b = button("Choose folder…")
        b.clicked.connect(self.choose_folder)
        r.addWidget(b)
        self.scan_btn = button("Scan documents", primary=True)
        self.scan_btn.clicked.connect(self.start_scan)
        r.addWidget(self.scan_btn)
        self.cancel_btn = button("Cancel")
        self.cancel_btn.clicked.connect(lambda: self.worker and self.worker.cancel())
        self.cancel_btn.setEnabled(False)
        r.addWidget(self.cancel_btn)
        lay.addLayout(r)
        self.scan_prog = QProgressBar()
        self.scan_prog.setVisible(False)
        lay.addWidget(self.scan_prog)
        self.scan_msg = label("", "muted")
        lay.addWidget(self.scan_msg)
        self.scan_summary = label("")
        self.scan_summary.setTextFormat(Qt.RichText)
        lay.addWidget(self.scan_summary)
        split = QSplitter(Qt.Vertical)
        self.doc_table = QTableWidget(0, 5)
        self.doc_table.setHorizontalHeaderLabels(["Document", "Type (change if wrong)", "Pages", "Status", "Note"])
        self.doc_table.verticalHeader().setVisible(False)
        self.doc_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        hh = self.doc_table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        hh.setSectionResizeMode(4, QHeaderView.Stretch)
        self.doc_table.setColumnWidth(1, 300)
        split.addWidget(self.doc_table)
        bottom = QWidget()
        bl = QHBoxLayout(bottom)
        bl.setContentsMargins(0, 0, 0, 0)
        sc = card()
        sv = QVBoxLayout(sc)
        sv.addWidget(label("States – tick the ones where the programme runs", "h2"))
        self.state_list = QListWidget()
        self.state_list.itemChanged.connect(self._state_changed)
        sv.addWidget(self.state_list)
        bl.addWidget(sc, 1)
        fc = card()
        fv = QVBoxLayout(fc)
        fv.addWidget(label("Findings to check", "h2"))
        self.flag_list = QListWidget()
        self.flag_list.itemDoubleClicked.connect(self._show_flag)
        fv.addWidget(self.flag_list)
        fv.addWidget(label("Double-click a finding to see the evidence.", "muted"))
        bl.addWidget(fc, 2)
        split.addWidget(bottom)
        split.setSizes([420, 260])
        lay.addWidget(split, 1)
        nxt = button("Next: questionnaire →", primary=True)
        nxt.clicked.connect(lambda: self.goto(3))
        lay.addWidget(nxt, 0, Qt.AlignRight)
        return w

    def choose_folder(self):
        p = QFileDialog.getExistingDirectory(self, "Choose the programme folder", self.a.folder or str(Path.home()))
        if p:
            self.a.folder = p
            self.folder_edit.setText(p)
            self.touch()

    def start_scan(self):
        if not self.a.folder or not Path(self.a.folder).is_dir():
            QMessageBox.information(self, APP_NAME, "Choose a folder first.")
            return
        if self.a.scan and QMessageBox.question(self, APP_NAME, "Scan again? Your answers are kept; suggestions are refreshed.") != QMessageBox.Yes:
            return
        scanner = Scanner(self.lib, self.settings.get("tesseract"), int(self.settings.get("max_mb", DEFAULT_MAX_FILE_MB)))
        self.thread = QThread(self)
        self.worker = ScanWorker(scanner, self.a.folder)
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.progress.connect(self._scan_progress)
        self.worker.finished.connect(self._scan_done)
        self.worker.failed.connect(self._scan_failed)
        self.worker.finished.connect(self.thread.quit)
        self.worker.failed.connect(self.thread.quit)
        self.scan_btn.setEnabled(False)
        self.cancel_btn.setEnabled(True)
        self.scan_prog.setVisible(True)
        self.scan_prog.setValue(0)
        self.thread.start()

    def _scan_progress(self, i, n, msg):
        self.scan_prog.setMaximum(max(n, 1))
        self.scan_prog.setValue(i)
        self.scan_msg.setText(msg)

    def _scan_done(self, res):
        self.scan_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.scan_prog.setVisible(False)
        self.scan_msg.setText(f"Scan finished at {res.scanned_at[11:16]}")
        self.a.scan = res
        if not self.a.selected_states:
            self.a.selected_states = list(res.entities.get("_suggested_states", []))
        n = sum(engine.apply_suggestions(act, res) for act in self.a.activities)
        self.touch()
        self.refresh_documents()
        if n:
            self.statusBar().showMessage(f"{n} answer(s) suggested from documents – confirm them in the questionnaire.", 8000)
        self.worker, self.thread = None, None

    def _scan_failed(self, msg):
        self.scan_btn.setEnabled(True)
        self.cancel_btn.setEnabled(False)
        self.scan_prog.setVisible(False)
        QMessageBox.critical(self, APP_NAME, f"The scan stopped because of an error. Details are in the log.\n\n{msg[:600]}")
        self.worker, self.thread = None, None

    def refresh_documents(self):
        self.folder_edit.setText(self.a.folder)
        s = self.a.scan
        self.doc_table.setRowCount(0)
        self.state_list.blockSignals(True)
        self.state_list.clear()
        self.flag_list.clear()
        if not s:
            self.scan_summary.setText("")
            self.state_list.blockSignals(False)
            return
        types = list(self.lib.doc_types.values())
        self.doc_table.setRowCount(len(s.docs))
        for i, d in enumerate(s.docs):
            self.doc_table.setItem(i, 0, QTableWidgetItem(d.name))
            if d.status in ("ok", "partial"):
                cb = QComboBox()
                for t in types:
                    cb.addItem(f"{t.name}", t.id)
                idx = max(0, [t.id for t in types].index(d.doc_type) if d.doc_type in [t.id for t in types] else len(types) - 1)
                cb.setCurrentIndex(idx)
                cb.currentIndexChanged.connect(lambda _=0, doc=d, c=cb: self._type_changed(doc, c.currentData()))
                self.doc_table.setCellWidget(i, 1, cb)
            else:
                self.doc_table.setItem(i, 1, QTableWidgetItem("—"))
            self.doc_table.setItem(i, 2, QTableWidgetItem(str(len(d.pages))))
            st = {"ok": "Read", "partial": "Partly read", "skipped": "Skipped", "duplicate": "Duplicate"}[d.status]
            self.doc_table.setItem(i, 3, QTableWidgetItem(st))
            note = d.note + (" · contains live personal data: values are never copied into outputs" if d.contains_live_pii else "")
            self.doc_table.setItem(i, 4, QTableWidgetItem(note))
        read = sum(1 for d in s.docs if d.status in ("ok", "partial"))
        skipped = sum(1 for d in s.docs if d.status == "skipped")
        miss = ", ".join(self.lib.doc_types[x].name for x in s.missing_inputs if x in self.lib.doc_types) or "none"
        warn = "<br>".join(f"⚠ {w}" for w in s.warnings)
        self.scan_summary.setText(f"<b>{read}</b> documents read · <b>{skipped}</b> skipped · OCR "
                                  f"{'on' if s.ocr_available else 'off'}<br>Missing required inputs: {miss}"
                                  + (f"<br>{warn}" if warn else ""))
        for st, docs in s.states.items():
            it = QListWidgetItem(f"{st}   ({len(docs)} document{'s' if len(docs) != 1 else ''})")
            it.setData(Qt.UserRole, st)
            it.setToolTip("\n".join(docs))
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked if st in self.a.selected_states else Qt.Unchecked)
            self.state_list.addItem(it)
        self.state_list.blockSignals(False)
        labels = {"state_conflict": "States differ between the filled sheet and the letters",
                  "entity_mismatch": "More than one Piramal entity named (PSMRI vs Piramal Foundation)",
                  "missing_inputs": "Required documents missing", "donor_clause_risk": "Donor agreement: ownership / access clauses",
                  "cross_border": "Organisations or places outside India mentioned", "retention_conflict": "Retention period set in a document",
                  "guideline_reference": "Letter refers to data guidelines not in the folder"}
        for k, hits in s.flags.items():
            it = QListWidgetItem(f"{labels.get(k, k)}  ({len(hits)})")
            it.setData(Qt.UserRole, k)
            self.flag_list.addItem(it)
        if not s.flags:
            self.flag_list.addItem("No findings.")

    def _type_changed(self, doc, new_type):
        doc.doc_type = new_type
        doc.type_locked = True
        scanner = Scanner(self.lib, self.settings.get("tesseract"))
        scanner.analyse(self.a.scan)
        for act in self.a.activities:
            engine.apply_suggestions(act, self.a.scan)
        self.touch()
        QTimer.singleShot(0, self.refresh_documents)

    def _state_changed(self, it):
        st = it.data(Qt.UserRole)
        sel = set(self.a.selected_states)
        if it.checkState() == Qt.Checked:
            sel.add(st)
        else:
            sel.discard(st)
        self.a.selected_states = sorted(sel)
        self.touch()

    def _show_flag(self, it):
        k = it.data(Qt.UserRole)
        if k and self.a.scan:
            EvidenceDialog(it.text(), self.a.scan.flags.get(k, []), parent=self).exec()

    # ================================================================== 3 QUESTIONNAIRE
    def _questionnaire(self):
        w, lay = page_widget()
        top = QHBoxLayout()
        top.addWidget(label("3 · Questionnaire", "h1"))
        top.addStretch(1)
        top.addWidget(QLabel("Activity:"))
        self.q_act = QComboBox()
        self.q_act.setMinimumWidth(240)
        self.q_act.currentIndexChanged.connect(self._q_act_changed)
        top.addWidget(self.q_act)
        lay.addLayout(top)
        self.q_progress = label("", "muted")
        lay.addWidget(self.q_progress)
        row = QHBoxLayout()
        self.sections = QListWidget()
        self.sections.setObjectName("sections")
        self.sections.setFixedWidth(230)
        self.sections.currentRowChanged.connect(self._show_section)
        row.addWidget(self.sections)
        self.q_scroll = QScrollArea()
        self.q_scroll.setWidgetResizable(True)
        row.addWidget(self.q_scroll, 1)
        lay.addLayout(row, 1)
        b = QHBoxLayout()
        acc = button("Confirm all suggestions in this section")
        acc.clicked.connect(self._confirm_section)
        b.addWidget(acc)
        b.addStretch(1)
        nx = button("Next: gaps →", primary=True)
        nx.clicked.connect(lambda: self.goto(4))
        b.addWidget(nx)
        lay.addLayout(b)
        return w

    def _fill_act_combo(self, combo: QComboBox):
        combo.blockSignals(True)
        combo.clear()
        for a in self.a.activities:
            combo.addItem(a.name, a.id)
        ids = [a.id for a in self.a.activities]
        if self.current_activity not in ids:
            self.current_activity = ids[0]
        combo.setCurrentIndex(ids.index(self.current_activity))
        combo.blockSignals(False)

    def refresh_questionnaire(self):
        self._fill_act_combo(self.q_act)
        cur = self.sections.currentRow()
        self.sections.blockSignals(True)
        self.sections.clear()
        self.sec_names = list(self.lib.questions_by_section().keys())
        act = self.a.activity(self.current_activity)
        for s in self.sec_names:
            qs = self.lib.questions_by_section()[s]
            done = sum(1 for q in qs if act.answers.get(q.id, {}).get("value") not in (None, "", []))
            self.sections.addItem(f"{s}   {done}/{len(qs)}")
        self.sections.blockSignals(False)
        self.sections.setCurrentRow(cur if 0 <= cur < len(self.sec_names) else 0)
        self._show_section(self.sections.currentRow())

    def _q_act_changed(self, i):
        self.current_activity = self.q_act.itemData(i)
        self.refresh_questionnaire()

    def _show_section(self, i):
        if i < 0 or not self.a:
            return
        act = self.a.activity(self.current_activity)
        sec = self.sec_names[i]
        box = QWidget()
        v = QVBoxLayout(box)
        v.setSpacing(10)
        sugg = self.a.scan.suggestions if self.a.scan else {}
        self.cards = []
        for q in self.lib.questions_by_section()[sec]:
            c = QuestionCard(q, act.answers.get(q.id), sugg.get(q.id))
            c.changed.connect(self._answer_changed)
            v.addWidget(c)
            self.cards.append(c)
        v.addStretch(1)
        self.q_scroll.setWidget(box)
        self._q_progress()

    def _answer_changed(self, qid, ans):
        act = self.a.activity(self.current_activity)
        if ans.get("value") in (None, "", []):
            act.answers.pop(qid, None)
        else:
            act.answers[qid] = ans
        self.touch()
        self._q_progress()
        i = self.sections.currentRow()
        if i >= 0:
            qs = self.lib.questions_by_section()[self.sec_names[i]]
            done = sum(1 for q in qs if act.answers.get(q.id, {}).get("value") not in (None, "", []))
            self.sections.item(i).setText(f"{self.sec_names[i]}   {done}/{len(qs)}")

    def _q_progress(self):
        act = self.a.activity(self.current_activity)
        done, sugg, total = engine.progress(self.lib, act)
        self.q_progress.setText(f"{done} of {total} answered · {sugg} suggestion(s) waiting for confirmation · "
                                f"'Don't know' is allowed – it shows as 'to confirm' in the gaps.")

    def _confirm_section(self):
        for c in getattr(self, "cards", []):
            if c.source == "suggested" and c.value() is not None:
                c._accept()

    # ================================================================== 4 GAPS
    def _gaps(self):
        w, lay = page_widget()
        top = QHBoxLayout()
        top.addWidget(label("4 · Gaps and recommendations", "h1"))
        top.addStretch(1)
        top.addWidget(QLabel("Activity:"))
        self.g_act = QComboBox()
        self.g_act.setMinimumWidth(240)
        self.g_act.currentIndexChanged.connect(self._g_act_changed)
        top.addWidget(self.g_act)
        top.addWidget(QLabel("Show:"))
        self.g_filter = QComboBox()
        self.g_filter.addItems(["Gaps and items to confirm", "Gaps only", "To confirm only", "All rules"])
        self.g_filter.currentIndexChanged.connect(lambda *_: self.refresh_gaps())
        top.addWidget(self.g_filter)
        lay.addLayout(top)
        self.g_summary = QHBoxLayout()
        lay.addLayout(self.g_summary)
        split = QSplitter(Qt.Horizontal)
        self.g_table = QTableWidget(0, 5)
        self.g_table.setHorizontalHeaderLabels(["Rule", "Stage", "Gap", "Result", "Risk"])
        self.g_table.verticalHeader().setVisible(False)
        self.g_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.g_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.g_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.g_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.g_table.itemSelectionChanged.connect(self._gap_selected)
        split.addWidget(self.g_table)
        det = card()
        dv = QVBoxLayout(det)
        self.g_title = label("Select a rule", "h2")
        dv.addWidget(self.g_title)
        self.g_detail = label("")
        self.g_detail.setTextFormat(Qt.RichText)
        dv.addWidget(self.g_detail)
        dv.addStretch(1)
        dv.addWidget(label("Reviewer decision (optional)", "h2"))
        orow = QHBoxLayout()
        self.g_override = QComboBox()
        self.g_override.addItems(["Use rule result", engine.FIRE, engine.CONFIRM, engine.PASS])
        orow.addWidget(self.g_override)
        self.g_note = QLineEdit()
        self.g_note.setPlaceholderText("Reason / note (shown in the report)")
        orow.addWidget(self.g_note, 1)
        sv = button("Save decision")
        sv.clicked.connect(self._save_override)
        orow.addWidget(sv)
        dv.addLayout(orow)
        split.addWidget(det)
        split.setSizes([700, 520])
        lay.addWidget(split, 1)
        nx = button("Next: export →", primary=True)
        nx.clicked.connect(lambda: self.goto(5))
        lay.addWidget(nx, 0, Qt.AlignRight)
        return w

    def _g_act_changed(self, i):
        self.current_activity = self.g_act.itemData(i)
        self.refresh_gaps()

    def refresh_gaps(self):
        self._fill_act_combo(self.g_act)
        act = self.a.activity(self.current_activity)
        self.g_results = engine.evaluate_rules(self.lib, act, self.a.scan)
        s = engine.summary(self.g_results)
        while self.g_summary.count():
            it = self.g_summary.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for k, txt in (("Severe", "Severe"), ("High", "High"), ("Medium", "Medium"), ("Low", "Low"),
                       (engine.CONFIRM, "To confirm"), (engine.PASS, "No risk")):
            p = pill(f"{txt}: {s.get(k, 0)}", "No risk" if k == engine.PASS else k)
            self.g_summary.addWidget(p)
        self.g_summary.addStretch(1)
        f = self.g_filter.currentIndex()
        show = [g for g in self.g_results if
                (f == 0 and g.status != engine.PASS) or (f == 1 and g.status == engine.FIRE) or
                (f == 2 and g.status == engine.CONFIRM) or f == 3]
        self.g_shown = show
        self.g_table.setRowCount(len(show))
        for i, g in enumerate(show):
            vals = [g.rule.id, stage_name(g.rule.stage), g.rule.title + ("  ✎" if g.overridden or g.note else ""), g.status,
                    g.rating if g.status == engine.FIRE else ("No risk" if g.status == engine.PASS else "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if c in (3, 4) and v:
                    from PySide6.QtGui import QColor
                    bg, fg = PILL.get(v, ("#FFFFFF", "#1F2937"))
                    it.setBackground(QColor(bg))
                    it.setForeground(QColor(fg))
                self.g_table.setItem(i, c, it)
        self.g_table.resizeColumnToContents(0)
        self.g_table.resizeColumnToContents(1)
        if show:
            self.g_table.selectRow(0)
        else:
            self.g_title.setText("Nothing to show")
            self.g_detail.setText("")

    def _gap_selected(self):
        rows = self.g_table.selectionModel().selectedRows()
        if not rows:
            return
        g = self.g_shown[rows[0].row()]
        self.g_title.setText(f"{g.rule.id} · {g.rule.title}")
        ev_txt = ""
        if self.a.scan and g.rule.logic_src and "flag(" in g.rule.logic_src + g.rule.confirm_src:
            import re
            for fl in re.findall(r'flag\("(\w+)"\)', g.rule.logic_src + g.rule.confirm_src):
                for h in self.a.scan.flags.get(fl, [])[:3]:
                    ev_txt += f"<br>• <i>{h.doc}, p.{h.page}</i>: {h.snippet[:220]}"
        self.g_detail.setText(
            f"<b>Result:</b> <span style='{pill_style(g.status)}'>{g.status}</span>"
            + (f" &nbsp; <span style='{pill_style(g.rating)}'>{g.rating}</span>" if g.status == engine.FIRE else "")
            + (" &nbsp; <i>(High raised to Severe: sensitive data is involved)</i>" if g.status == engine.FIRE and g.rating == "Severe" else "")
            + f"<br><br><b>Why:</b> {_based_on(self.lib, self.a.activity(self.current_activity), g) or g.reason}"
            + (f"<br><i>{g.reason}</i>" if g.status != engine.FIRE else "")
            + f"<br><b>Rule logic:</b> <span style='color:#6B7280'>{g.rule.trigger_text}</span>"
            + (f"<br><b>Document evidence:</b>{ev_txt}" if ev_txt else "")
            + f"<br><br><b>Recommendation:</b> {g.rule.recommendation}<br><b>DPDP reference:</b> {g.rule.dpdp}"
            + (f"<br><b>Reviewer note:</b> {g.note}" if g.note else ""))
        ov = self.a.activity(self.current_activity).overrides.get(g.rule.id, {})
        self.g_override.setCurrentText(ov.get("status") or "Use rule result")
        self.g_note.setText(ov.get("note", ""))

    def _save_override(self):
        rows = self.g_table.selectionModel().selectedRows()
        if not rows:
            return
        g = self.g_shown[rows[0].row()]
        act = self.a.activity(self.current_activity)
        st = self.g_override.currentText()
        note = self.g_note.text().strip()
        if st == "Use rule result" and not note:
            act.overrides.pop(g.rule.id, None)
        else:
            act.overrides[g.rule.id] = {"status": st if st != "Use rule result" else "", "note": note}
        self.touch()
        self.refresh_gaps()

    # ================================================================== 5 EXPORT
    def _export(self):
        w, lay = page_widget()
        lay.addWidget(label("5 · Export", "h1"))
        c = card()
        v = QVBoxLayout(c)
        self.x_ropa = QCheckBox("ROPA – Pacta 19-column Data Flow Sheet (Excel): one row per activity, with Sources and Open questions sheets")
        self.x_rep = QCheckBox("Data flow mapping (Word) in the Stop TB format, with risk identification")
        self.x_recs = QCheckBox("     Include recommendations and next steps (optional in phase 1)")
        self.x_dpia = QCheckBox("DPIA – later phase (draft, Excel)")
        for cb, on in ((self.x_ropa, True), (self.x_rep, True), (self.x_recs, True), (self.x_dpia, False)):
            cb.setChecked(on)
            v.addWidget(cb)
        self.x_rep.toggled.connect(self.x_recs.setEnabled)
        f = QFormLayout()
        tr = QHBoxLayout()
        self.x_tpl = QLineEdit()
        self.x_tpl.setPlaceholderText("Built-in Pacta template")
        tr.addWidget(self.x_tpl, 1)
        tb = button("Choose…")
        tb.clicked.connect(self._choose_tpl)
        tr.addWidget(tb)
        f.addRow("ROPA template", tr)
        orow = QHBoxLayout()
        self.x_out = QLineEdit()
        orow.addWidget(self.x_out, 1)
        ob = button("Choose…")
        ob.clicked.connect(self._choose_out)
        orow.addWidget(ob)
        f.addRow("Save to folder", orow)
        v.addLayout(f)
        lay.addWidget(c)
        self.x_check = label("")
        self.x_check.setTextFormat(Qt.RichText)
        lay.addWidget(self.x_check)
        eb = button("Export", primary=True)
        eb.clicked.connect(self.do_export)
        lay.addWidget(eb, 0, Qt.AlignLeft)
        self.x_results = QListWidget()
        self.x_results.itemDoubleClicked.connect(lambda it: QDesktopServices.openUrl(QUrl.fromLocalFile(it.data(Qt.UserRole))))
        lay.addWidget(self.x_results, 1)
        of = button("Open output folder")
        of.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.x_out.text())))
        lay.addWidget(of, 0, Qt.AlignLeft)
        return w

    def refresh_export(self):
        self.x_out.setText(self.settings.get("output_dir") or str(Path.home() / "Documents" / "ROPA Assistant"))
        self.x_tpl.setText(self.settings.get("template", ""))
        issues = []
        for act in self.a.activities:
            done, sugg, total = engine.progress(self.lib, act)
            if done < total:
                issues.append(f"'{act.name}': {total - done} question(s) not answered (they will show as 'To be confirmed')")
            if sugg:
                issues.append(f"'{act.name}': {sugg} suggestion(s) not yet confirmed")
        if not self.a.scan:
            issues.append("Documents have not been scanned")
        self.x_check.setText("<b>Before you export:</b><br>" + "<br>".join(f"• {i}" for i in issues) if issues
                             else "<span style='color:#046C4E'><b>Ready to export.</b></span>")

    def _choose_tpl(self):
        p, _ = QFileDialog.getOpenFileName(self, "Choose a Data Flow template", "", "Excel (*.xlsx)")
        if p:
            self.x_tpl.setText(p)
            self.settings["template"] = p
            save_settings(self.settings)

    def _choose_out(self):
        p = QFileDialog.getExistingDirectory(self, "Save outputs to", self.x_out.text())
        if p:
            self.x_out.setText(p)
            self.settings["output_dir"] = p
            save_settings(self.settings)

    def do_export(self):
        which = [k for k, cb in (("ropa", self.x_ropa), ("report", self.x_rep), ("dpia", self.x_dpia)) if cb.isChecked()]
        if not which:
            QMessageBox.information(self, APP_NAME, "Tick at least one output.")
            return
        out = Path(self.x_out.text() or (Path.home() / "Documents" / "ROPA Assistant"))
        tpl = Path(self.x_tpl.text()) if self.x_tpl.text().strip() else default_template()
        self.save_now()
        try:
            self.setCursor(Qt.WaitCursor)
            files = export_all(self.lib, self.a, out, tpl, which, recommendations=self.x_recs.isChecked())
        except Exception as e:  # noqa: BLE001
            log.exception("Export failed")
            QMessageBox.critical(self, APP_NAME, f"Export failed:\n{e}\n\nDetails are in the log.")
            return
        finally:
            self.unsetCursor()
        self.x_results.clear()
        for f in files:
            it = QListWidgetItem(f"✓ {f.name}   (double-click to open)")
            it.setData(Qt.UserRole, str(f))
            self.x_results.addItem(it)
        self.statusBar().showMessage(f"Exported {len(files)} file(s) to {out}", 8000)

    # ================================================================== SETTINGS
    def open_settings(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("Settings")
        dlg.resize(640, 260)
        f = QFormLayout(dlg)
        lib_e = QLineEdit(self.settings.get("rule_library", ""))
        lib_e.setPlaceholderText(f"Built-in ({default_rule_library().name})")
        lb = button("Choose…")
        lb.clicked.connect(lambda: lib_e.setText(QFileDialog.getOpenFileName(dlg, "Rule library", "", "Excel (*.xlsx)")[0] or lib_e.text()))
        r1 = QHBoxLayout()
        r1.addWidget(lib_e, 1)
        r1.addWidget(lb)
        f.addRow("Rule library", r1)
        tess_e = QLineEdit(self.settings.get("tesseract", ""))
        tess_e.setPlaceholderText(find_tesseract() or "Not found – install Tesseract OCR")
        tb = button("Choose…")
        tb.clicked.connect(lambda: tess_e.setText(QFileDialog.getOpenFileName(dlg, "tesseract executable")[0] or tess_e.text()))
        r2 = QHBoxLayout()
        r2.addWidget(tess_e, 1)
        r2.addWidget(tb)
        f.addRow("OCR (tesseract)", r2)
        mb = QSpinBox()
        mb.setRange(5, 2000)
        mb.setValue(int(self.settings.get("max_mb", DEFAULT_MAX_FILE_MB)))
        mb.setSuffix(" MB")
        f.addRow("Skip files larger than", mb)
        bb = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        f.addRow(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        new_lib = lib_e.text().strip()
        if new_lib:
            try:
                RuleLibrary(Path(new_lib))
            except RuleLibraryError as e:
                QMessageBox.critical(self, APP_NAME, "This rule library has problems and was not applied:\n\n" + "\n".join(e.problems[:15]))
                new_lib = self.settings.get("rule_library", "")
        self.settings.update({"rule_library": new_lib, "tesseract": tess_e.text().strip(), "max_mb": mb.value()})
        save_settings(self.settings)
        self._load_rules()
        self.goto(self.stack.currentIndex())
