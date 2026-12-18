# ROPA Assistant

Offline desktop tool that helps the compliance team prepare DPDP Act records for a programme:

- **ROPA** – Pacta's 19-column Data Flow Sheet (Excel), one row per processing activity, with a *Sources* sheet (document and page for every value) and an *Open questions* sheet.
- **Data flow mapping** – Word report in the Stop TB data-sheet format: scoping, consent mechanism, purpose, data flow, risks by stage (Severe / High / Medium / Low) and optional recommendations, next steps and sign-off.
- **DPIA** – later phase; optional draft workbook.

It reads the programme's documents (PDF incl. scanned, Word, Excel, PowerPoint, e-mail, ZIP; English and Hindi OCR), asks a 62-question questionnaire and applies fixed DPDP rules from an Excel rule library. **No AI and no internet:** nothing leaves the laptop. Every output is a draft for review by the compliance manager, working-group member and DPO.

> Internal use – Piramal Foundation / BIDA. Private repository.

## Download and run (Windows)

1. Open **[Releases](../../releases/latest)** and download `2026-12-18-ROPA-Assistant-Windows-v1.1.zip`.
2. Right-click › **Extract All**, open the `ROPA Assistant` folder and double-click **`ROPA Assistant.exe`**.
3. If Windows shows a blue SmartScreen warning: **More info › Run anyway** (the app is not code-signed yet).

Nothing to install; OCR (Tesseract, English + Hindi) is bundled. The one-page guide is in the zip and at [`docs/QUICK-GUIDE.txt`](docs/QUICK-GUIDE.txt).

## How it works

| Step | What happens |
|---|---|
| 1 Programme | Name the programme; add one activity per data flow |
| 2 Documents | Scan the programme folder; check document types and states |
| 3 Questionnaire | Answers suggested from documents are shown in yellow for confirmation; "Don't know" is allowed |
| 4 Gaps | 40 rules give Gap / To confirm / No risk, with reason, evidence and DPDP reference; reviewers can override with a note |
| 5 Export | ROPA (Excel), data flow mapping (Word), optional DPIA |

Risk levels: **Severe** (a High gap involving health, ID, financial, caste or children's data – shown as High in Pacta's 4-level scale), **High**, **Medium**, **Low**, **To confirm** (never treated as compliant), **No risk**.

## Rule library

All rules, questions, keywords, risk levels and recommendations live in [`ropa_tool/resources/rule_library.xlsx`](ropa_tool/resources/rule_library.xlsx) (v0.3). The compliance team can edit it in Excel and load it from **Settings › Rule library**; the app validates every rule on load and refuses a library with errors. Rule logic uses a small safe expression language (no code execution).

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

165 tests: rule-library validation (every literal is a real option, unsafe expressions rejected), each rule can fire and pass, risk levels, readers and edge cases (password, corrupt, empty, duplicate, nested ZIP, zip-slip, e-mail attachments, OCR, Hindi), evidence masking and negation, exports (no blank ROPA cells, sources, report sections) and an end-to-end GUI test.

## Project layout

```
ropa_tool/
  app.py              entry point (light theme, error handler)
  core/               rules loader, readers, scanner, evidence, engine, exporters, model
  ui/                 PySide6 main window, widgets, style
  resources/          rule_library.xlsx, Pacta Data Flow template, icon
  tests/              pytest suite (synthetic documents only)
docs/QUICK-GUIDE.txt  one-page guide for the team
build_windows.bat     build script; ROPA_Assistant.spec PyInstaller spec
```

## Data protection

Do **not** commit programme documents, filled ROPAs, assessments (`*.json`) or exported outputs to this repository; `.gitignore` excludes them. The app stores assessments in `%APPDATA%\ROPA-Assistant` on each laptop.

Contact: BIDA team – Deepak Wadge.
