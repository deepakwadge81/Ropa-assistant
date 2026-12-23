"""Data model and JSON persistence (autosave / resume)."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from dataclasses import fields as dataclass_fields
from datetime import datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 2


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class Page:
    label: str            # "1", "2"… for PDFs, sheet name, "Part 3", "Slide 2"
    text: str
    ocr: bool = False
    unread: bool = False  # image-only page that could not be read


@dataclass
class Doc:
    path: str
    name: str
    ext: str
    size: int = 0
    sha1: str = ""
    pages: list[Page] = field(default_factory=list)
    status: str = "ok"            # ok | partial | skipped | duplicate
    note: str = ""
    doc_type: str = "DT99"
    type_score: float = 0.0
    type_locked: bool = False     # user changed the type
    contains_live_pii: bool = False
    parent: str = ""              # for e-mail attachments / zip members
    rows: list[list[str]] = field(default_factory=list)   # data rows of a filled 19-column data flow sheet

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)


@dataclass
class Hit:
    key: str              # what was searched (term key)
    category: str
    doc: str              # doc display name
    page: str
    snippet: str
    negated: bool = False
    proposed: bool = False


@dataclass
class Suggestion:
    value: Any
    reason: str
    hits: list[Hit] = field(default_factory=list)


@dataclass
class ScanResult:
    folder: str = ""
    scanned_at: str = ""
    docs: list[Doc] = field(default_factory=list)
    flags: dict[str, list[Hit]] = field(default_factory=dict)   # flag name -> supporting hits
    states: dict[str, list[str]] = field(default_factory=dict)  # state -> docs mentioning it
    entities: dict[str, list[str]] = field(default_factory=dict)
    missing_inputs: list[str] = field(default_factory=list)     # doc type IDs
    suggestions: dict[str, Suggestion] = field(default_factory=dict)  # qid -> suggestion
    clause_checks: list[dict] = field(default_factory=list)
    hits: list[Hit] = field(default_factory=list)
    ocr_available: bool = False
    warnings: list[str] = field(default_factory=list)
    state_hits: dict[str, list[Hit]] = field(default_factory=dict)      # state -> where it was found
    programme: dict[str, list[Suggestion]] = field(default_factory=dict)  # "programme" / "function" -> best first
    policies: list[str] = field(default_factory=list)                    # organisation policies used as evidence

    supplied: list[str] = field(default_factory=list)                    # document requests already met by a document or approved policy

    def readable(self) -> int:
        return sum(1 for d in self.docs if d.status in ("ok", "partial"))

    def doc_types_present(self) -> set[str]:
        return {d.doc_type for d in self.docs if d.status in ("ok", "partial")}


@dataclass
class Activity:
    id: str
    name: str
    answers: dict[str, dict] = field(default_factory=dict)   # qid -> {"value", "source", "note", "other"}
    overrides: dict[str, dict] = field(default_factory=dict)  # rule id -> {"status", "note"}


def _migrate(a: Activity) -> None:
    """Assessments saved by v1.0 / v1.1 keep working."""
    v = a.answers.get("A2")
    if v and v.get("value") == "Other (specify)":
        v["value"], v["other"] = "Others (please specify)", v.get("other") or v.get("note", "")
    for q in ("B1", "B5", "E1"):
        v = a.answers.get(q)
        if v and isinstance(v.get("value"), list):
            v["value"] = ["Other (please specify)" if x == "Other" else x for x in v["value"]]
    for o in a.overrides.values():
        if o.get("status") == "To confirm":
            o["status"] = "Please verify"


@dataclass
class Assessment:
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    programme: str = ""
    function: str = ""
    prepared_by: str = ""
    folder: str = ""
    files: list[str] = field(default_factory=list)            # single files added to (or instead of) the folder
    filled: dict[str, str] = field(default_factory=dict)      # programme field -> where its value came from
    created: str = field(default_factory=now_iso)
    updated: str = field(default_factory=now_iso)
    activities: list[Activity] = field(default_factory=list)
    selected_states: list[str] = field(default_factory=list)
    scan: ScanResult | None = None
    rule_library: str = ""
    schema: int = SCHEMA_VERSION

    def __post_init__(self):
        if not self.activities:
            self.activities.append(Activity(id=uuid.uuid4().hex[:8], name="Main activity"))

    def activity(self, aid: str) -> Activity:
        for a in self.activities:
            if a.id == aid:
                return a
        raise KeyError(aid)

    def add_activity(self, name: str, copy_from: Activity | None = None) -> Activity:
        a = Activity(id=uuid.uuid4().hex[:8], name=name)
        if copy_from:
            a.answers = json.loads(json.dumps(copy_from.answers))
        self.activities.append(a)
        return a

    # ------------------------------------------------------------------ persistence
    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, indent=1)

    @classmethod
    def from_dict(cls, d: dict) -> "Assessment":
        scan = d.get("scan")
        sr = None
        if scan:
            known = {f.name for f in dataclass_fields(Doc)}
            docs = [Doc(**{**{k: v for k, v in x.items() if k in known}, "pages": [Page(**p) for p in x.get("pages", [])]}) for x in scan.get("docs", [])]
            flags = {k: [Hit(**h) for h in v] for k, v in scan.get("flags", {}).items()}
            def sug(v):
                return Suggestion(value=v["value"], reason=v["reason"], hits=[Hit(**h) for h in v.get("hits", [])])
            sugg = {k: sug(v) for k, v in scan.get("suggestions", {}).items()}
            sr = ScanResult(folder=scan.get("folder", ""), scanned_at=scan.get("scanned_at", ""), docs=docs, flags=flags,
                            states=scan.get("states", {}), entities=scan.get("entities", {}),
                            missing_inputs=scan.get("missing_inputs", []), suggestions=sugg,
                            clause_checks=scan.get("clause_checks", []), hits=[Hit(**h) for h in scan.get("hits", [])],
                            ocr_available=scan.get("ocr_available", False), warnings=scan.get("warnings", []),
                            state_hits={k: [Hit(**h) for h in v] for k, v in scan.get("state_hits", {}).items()},
                            programme={k: [sug(x) for x in v] for k, v in scan.get("programme", {}).items()},
                            policies=scan.get("policies", []), supplied=scan.get("supplied", []))
        acts = [Activity(id=a.get("id") or uuid.uuid4().hex[:8], name=a.get("name") or "Main activity",
                         answers=a.get("answers") or {}, overrides=a.get("overrides") or {}) for a in d.get("activities", [])]
        for a in acts:
            _migrate(a)
        a = cls(id=d.get("id", uuid.uuid4().hex[:12]), programme=d.get("programme", ""), function=d.get("function", ""),
                prepared_by=d.get("prepared_by", ""), folder=d.get("folder", ""), files=d.get("files", []),
                filled=d.get("filled", {}), created=d.get("created", now_iso()),
                updated=d.get("updated", now_iso()), activities=acts, selected_states=d.get("selected_states", []),
                scan=sr, rule_library=d.get("rule_library", ""), schema=SCHEMA_VERSION)
        return a

    def save(self, path: Path) -> None:
        """Atomic write so a crash never leaves a half-written file."""
        self.updated = now_iso()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.to_json())
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> "Assessment":
        with open(path, encoding="utf-8") as f:
            return cls.from_dict(json.load(f))
