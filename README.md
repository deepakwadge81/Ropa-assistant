# ROPA Assistant

Offline desktop tool that helps programme and compliance teams prepare DPDP Act records for a programme:

- **ROPA** – 19-column data flow sheet (Excel), one row per processing activity, with *Sources*, *Gap register*, *Open questions* and *Documents to request* sheets.
- **Data flow mapping** – Word report: scoping, consent mechanism, purpose, data flow, risks and recommendations by stage, next steps and sign-off.
- **DPIA** – optional draft workbook for the DPO.

It reads the programme's documents (PDF incl. scanned, Word, Excel, PowerPoint, e-mail, ZIP; English and Hindi OCR), pre-fills the programme details and a 62-question questionnaire, and applies fixed DPDP rules from an Excel rule library. **No AI and no internet.** Every output is a draft for review.

## Download and run (Windows)

1. Open **[Releases](../../releases/latest)** and download `2026-12-24-ROPA-Assistant-Windows-v1.2.zip`.
2. Right-click › **Extract All**, open the `ROPA Assistant` folder and double-click **`ROPA Assistant.exe`**.
3. If Windows shows a blue SmartScreen warning: **More info › Run anyway** (the app is not code-signed yet).

Nothing to install; OCR (Tesseract, English + Hindi) is bundled. The one-page guide is in the zip and at [`docs/QUICK-GUIDE.txt`](docs/QUICK-GUIDE.txt).

## How it works

| Step | What happens |
|---|---|
| 1 Documents | Folder, single files or drag and drop. Check document types and states; see what is still missing |
| 2 Programme | Name, function and prepared by are filled from the documents and stay editable; one activity per data flow |
| 3 Questionnaire | Suggested answers show their source and wait for confirmation; "Don't know" is allowed |
| 4 Gaps | 40 checks give Gap / Likely gap / Please verify / Ask DPO / No gap. Reviewers can override with a note |
| 5 Export | ROPA (Excel), data flow mapping (Word), optional DPIA draft |

An unanswered or unconfirmed answer is never shown as compliant. Order of trust for evidence: the programme's row in a filled data flow sheet, the programme's own documents, then organisation policies. A national brief never decides how the programme collects or shares data.

## Templates

Blank templates are in [`templates/`](templates) and on the release page. They are optional; the app makes both outputs without them.

| Template | Use |
|---|---|
| [`Data-Flow-Sheet-Template.xlsx`](templates/2026-12-24-Data-Flow-Sheet-Template.xlsx) | Fill one row per activity (from row 3) and put it in the programme folder: the app reads the matching row first. Or choose it as **ROPA template** on the Export page |
| [`Data-Flow-Mapping-Template.docx`](templates/2026-12-24-Data-Flow-Mapping-Template.docx) | Write a data flow mapping by hand. The app's Word report follows the same section order |

Instructions in square brackets are ignored when a template is read, so a blank one is never taken as evidence.

## Rule library

All rules, questions, keywords, risk levels and recommendations live in [`ropa_tool/resources/rule_library.xlsx`](ropa_tool/resources/rule_library.xlsx) (v0.4). The compliance team can edit it in Excel and load it from **Settings › Rule library**; the app validates every rule on load and refuses a library with errors. Rule logic uses a small safe expression language (no code execution).

## Build from source

Requirements: Windows 10/11, Python 3.10+ on PATH.

```bat
build_windows.bat
```

The script creates `.venv`, installs `requirements-dev.txt`, runs the tests, builds with PyInstaller (`ROPA_Assistant.spec`), bundles Tesseract from `_deps\tesseract_runtime` or `C:\Program Files\Tesseract-OCR` if present, and writes `dist\ROPA-Assistant-Windows.zip`.

Run from source: `pip install -r requirements.txt` then `python run.py`.

## Tests

```bash
pip install -r requirements-dev.txt
QT_QPA_PLATFORM=offscreen pytest ropa_tool/tests      # Windows: set QT_QPA_PLATFORM=offscreen
```

229 tests: rule-library validation (every literal is a real option, unsafe expressions rejected), each rule can fire and pass, risk levels, readers and edge cases (password, corrupt, empty, duplicate, nested ZIP, zip-slip, e-mail attachments, OCR, Hindi), evidence masking and negation, exports (no blank ROPA cells, sources, report sections) and an end-to-end GUI test.

## Project layout

```
ropa_tool/
  app.py              entry point (light theme, error handler)
  core/               rules loader, readers, scanner, evidence, suggestions, engine, exporters, model
  ui/                 PySide6 main window, widgets, style
  resources/          rule_library.xlsx, icons
  tests/              pytest suite (synthetic documents only)
docs/QUICK-GUIDE.txt  one-page guide for the team
build_windows.bat     build script; ROPA_Assistant.spec PyInstaller spec
```

## Data protection

Do **not** commit programme documents, filled ROPAs, assessments (`*.json`) or exported outputs to this repository; `.gitignore` excludes them. The app stores assessments in `%APPDATA%\ROPA-Assistant` on each laptop.

Contact: BIDA team – Deepak Wadge.
