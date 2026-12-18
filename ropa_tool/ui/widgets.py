"""Reusable widgets: cards, pills, question cards and the evidence dialog."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QButtonGroup, QCheckBox, QDialog, QDialogButtonBox, QFrame, QHBoxLayout, QLabel,
                               QLineEdit, QPlainTextEdit, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget, QHeaderView, QGridLayout)

from ..core.model import Hit, Suggestion
from ..core.rules import Question
from .style import pill_style


def card(parent=None) -> QFrame:
    f = QFrame(parent)
    f.setObjectName("card")
    return f


def label(text: str, kind: str = "", wrap: bool = True) -> QLabel:
    l = QLabel(text)
    if kind:
        l.setObjectName(kind)
    l.setWordWrap(wrap)
    l.setTextInteractionFlags(Qt.TextSelectableByMouse)
    return l


def pill(text: str, kind: str | None = None) -> QLabel:
    l = QLabel(text)
    l.setStyleSheet(pill_style(kind or text))
    l.setAlignment(Qt.AlignCenter)
    return l


def button(text: str, primary: bool = False, link: bool = False) -> QPushButton:
    b = QPushButton(text)
    if primary:
        b.setObjectName("primary")
    if link:
        b.setObjectName("link")
    b.setCursor(Qt.PointingHandCursor)
    return b


class EvidenceDialog(QDialog):
    def __init__(self, title: str, hits: list[Hit], reason: str = "", parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"Evidence – {title}")
        self.resize(900, 460)
        lay = QVBoxLayout(self)
        if reason:
            lay.addWidget(label(reason, "muted"))
        lay.addWidget(label("Evidence supports an answer but never decides it. 'Negated' means a word like 'not' is close by; "
                            "'Proposed' means the text describes a plan, not current practice.", "muted"))
        t = QTableWidget(len(hits), 4)
        t.setHorizontalHeaderLabels(["Document", "Page", "Text found", "Flags"])
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QTableWidget.NoEditTriggers)
        t.setWordWrap(True)
        for i, h in enumerate(hits):
            flags = ", ".join(x for x, y in (("Negated", h.negated), ("Proposed", h.proposed)) if y)
            for c, v in enumerate([h.doc, h.page, h.snippet, flags]):
                it = QTableWidgetItem(v)
                it.setToolTip(v)
                t.setItem(i, c, it)
        hh = t.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Interactive)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        t.setColumnWidth(0, 230)
        t.setColumnWidth(1, 70)
        t.resizeRowsToContents()
        lay.addWidget(t)
        bb = QDialogButtonBox(QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)


class QuestionCard(QFrame):
    """One question. Emits changed(qid, answer_dict) whenever the user edits it."""
    changed = Signal(str, dict)

    def __init__(self, q: Question, answer: dict | None, suggestion: Suggestion | None, parent=None):
        super().__init__(parent)
        self.q = q
        self.suggestion = suggestion
        self.setObjectName("qcard")
        self._building = True
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 12, 14, 12)
        top = QHBoxLayout()
        title = label(f"<b>{q.id}</b> · {q.text}")
        title.setTextFormat(Qt.RichText)
        top.addWidget(title, 1)
        self.status = pill("Unanswered")
        top.addWidget(self.status, 0, Qt.AlignTop)
        lay.addLayout(top)

        self.inputs: list = []
        if q.kind == "text":
            self.text = QPlainTextEdit()
            self.text.setPlaceholderText("Type the answer…")
            self.text.setFixedHeight(70)
            self.text.textChanged.connect(self._emit)
            lay.addWidget(self.text)
        else:
            grid = QGridLayout()
            grid.setHorizontalSpacing(18)
            cols = 2 if len(q.options) > 4 else 1
            if q.kind == "single":
                self.group = QButtonGroup(self)
                self.group.setExclusive(True)
            for i, opt in enumerate(q.options):
                w = QRadioButton(opt) if q.kind == "single" else QCheckBox(opt)
                if q.kind == "single":
                    self.group.addButton(w)
                w.toggled.connect(self._emit)
                self.inputs.append(w)
                grid.addWidget(w, i // cols if cols > 1 else i, i % cols if cols > 1 else 0)
            lay.addLayout(grid)

        bottom = QHBoxLayout()
        self.ev_btn = button("", link=True)
        self.ev_btn.clicked.connect(self._show_evidence)
        bottom.addWidget(self.ev_btn)
        self.accept_btn = button("Confirm suggestion")
        self.accept_btn.clicked.connect(self._accept)
        bottom.addWidget(self.accept_btn)
        bottom.addStretch(1)
        self.note = QLineEdit()
        self.note.setPlaceholderText("Note (optional)")
        self.note.setMaximumWidth(320)
        self.note.textChanged.connect(lambda *_: self._emit(force=True))   # a note does not confirm a suggestion
        bottom.addWidget(self.note)
        clear = button("Clear", link=True)
        clear.clicked.connect(self.clear)
        bottom.addWidget(clear)
        lay.addLayout(bottom)

        self.source = (answer or {}).get("source", "")
        self.set_value((answer or {}).get("value"))
        self.note.setText((answer or {}).get("note", "") if self.source != "suggested" else "")
        self._building = False
        self._refresh()

    # ------------------------------------------------------------- value handling
    def value(self):
        if self.q.kind == "text":
            t = self.text.toPlainText().strip()
            return t or None
        sel = [w.text() for w in self.inputs if w.isChecked()]
        if self.q.kind == "single":
            return sel[0] if sel else None
        return sel or None

    def set_value(self, v):
        self._building = True
        if self.q.kind == "text":
            self.text.setPlainText(v if isinstance(v, str) else "")
        else:
            vals = v if isinstance(v, list) else ([v] if v else [])
            if self.q.kind == "single":
                self.group.setExclusive(False)
            for w in self.inputs:
                w.setChecked(w.text() in vals)
            if self.q.kind == "single":
                self.group.setExclusive(True)
        self._building = False

    def clear(self):
        self.source = ""
        self.set_value(None)
        self.note.clear()
        self._emit(force=True)

    def _accept(self):
        self.source = "user"
        self._emit(force=True)

    def _emit(self, *args, force: bool = False):
        if self._building and not force:
            return
        if not force:
            self.source = "user"
        v = self.value()
        ans = {"value": v, "source": self.source if v is not None else "", "note": self.note.text().strip()}
        self._refresh()
        self.changed.emit(self.q.id, ans)

    def _refresh(self):
        v = self.value()
        if v is None:
            state, text = "unanswered", "Unanswered"
        elif self.source == "suggested":
            state, text = "suggested", "Suggested"
        else:
            state, text = "answered", "Answered"
        self.status.setText(text)
        self.status.setStyleSheet(pill_style(text))
        self.setProperty("state", state)
        self.style().unpolish(self)
        self.style().polish(self)
        n = len(self.suggestion.hits) if self.suggestion else 0
        self.ev_btn.setVisible(bool(self.suggestion))
        self.ev_btn.setText(f"Evidence ({n})" if n else "Why suggested")
        self.accept_btn.setVisible(self.source == "suggested" and v is not None)

    def _show_evidence(self):
        if self.suggestion:
            EvidenceDialog(self.q.id, self.suggestion.hits, self.suggestion.reason, self).exec()
