"""Paths, resources, logging and OCR discovery. Works from source and from a PyInstaller build."""
from __future__ import annotations

import logging
import logging.handlers
import os
import re
import shutil
import sys
from pathlib import Path

APP_NAME = "ROPA Assistant"
APP_VERSION = "1.2.0"
ORG = "Piramal Foundation – BIDA"

DEFAULT_MAX_FILE_MB = 100
OCR_LANGS = "eng+hin"
OCR_MIN_CHARS = 30          # a page with fewer characters than this is treated as image-only
OCR_DPI = 200


def resource_dir() -> Path:
    """Folder holding bundled resources (rule library, template)."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return Path(base) / "resources"
    return Path(__file__).resolve().parent.parent / "resources"


def app_dir() -> Path:
    """Folder next to the .exe (or the package folder when run from source)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def data_dir() -> Path:
    """Per-user folder for autosaves, settings and logs."""
    if os.name == "nt":
        root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    d = root / "ROPA-Assistant"
    (d / "assessments").mkdir(parents=True, exist_ok=True)
    (d / "logs").mkdir(parents=True, exist_ok=True)
    return d


def default_rule_library() -> Path:
    return resource_dir() / "rule_library.xlsx"


def default_template() -> Path | None:
    """No template is bundled: the built-in 19-column layout is used unless the user picks a file on the Export page."""
    return None


def policy_store() -> Path:
    return data_dir() / "policy_pack.json"


def laptop_user() -> str:
    """Display name of the signed-in Windows user, else the login name."""
    if os.name == "nt":
        try:
            import ctypes
            size = ctypes.c_ulong(0)
            fn = ctypes.windll.secur32.GetUserNameExW
            fn(3, None, ctypes.byref(size))
            buf = ctypes.create_unicode_buffer(size.value + 1)
            if fn(3, buf, ctypes.byref(size)) and buf.value.strip():
                return buf.value.strip()
        except Exception:  # noqa: BLE001
            pass
    try:
        import getpass
        return re.sub(r"[._]+", " ", getpass.getuser()).strip().title()
    except Exception:  # noqa: BLE001
        return ""


def setup_logging() -> logging.Logger:
    log = logging.getLogger("ropa")
    if log.handlers:
        return log
    log.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(data_dir() / "logs" / "ropa_assistant.log",
                                              maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    log.addHandler(fh)
    return log


def find_tesseract(custom: str | None = None) -> str | None:
    """Return a usable tesseract executable path, or None. Bundled copy first."""
    candidates = []
    if custom:
        candidates.append(Path(custom))
    exe = "tesseract.exe" if os.name == "nt" else "tesseract"
    candidates += [app_dir() / "tesseract" / exe, resource_dir().parent / "tesseract" / exe]
    if os.name == "nt":
        for pf in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
            if pf:
                candidates.append(Path(pf) / "Tesseract-OCR" / exe)
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(Path(local) / "Programs" / "Tesseract-OCR" / exe)
    for c in candidates:
        if c and c.is_file():
            return str(c)
    w = shutil.which("tesseract")
    return w


def tessdata_dir(tesseract_path: str | None) -> str | None:
    if not tesseract_path:
        return None
    d = Path(tesseract_path).parent / "tessdata"
    return str(d) if d.is_dir() else None


def find_soffice() -> str | None:
    for name in ("soffice", "soffice.exe", "libreoffice"):
        w = shutil.which(name)
        if w:
            return w
    if os.name == "nt":
        for pf in (os.environ.get("ProgramFiles", r"C:\Program Files"), os.environ.get("ProgramFiles(x86)", "")):
            p = Path(pf) / "LibreOffice" / "program" / "soffice.exe"
            if pf and p.is_file():
                return str(p)
    return None
