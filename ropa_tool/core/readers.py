"""Reads every supported file type into pages of text. Never raises for a bad file: it returns a Doc
with status 'skipped' and a plain-language reason."""
from __future__ import annotations

import email
import email.policy
import hashlib
import html
import io
import logging
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from .config import OCR_DPI, OCR_LANGS, OCR_MIN_CHARS, find_soffice, tessdata_dir
from .model import Doc, Page

log = logging.getLogger("ropa.readers")

TEXT_EXT = {".txt", ".csv", ".md", ".tsv", ".log", ".json"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
OFFICE_LEGACY = {".doc", ".xls", ".ppt"}
SUPPORTED = {".pdf", ".docx", ".xlsx", ".xlsm", ".pptx", ".eml", ".msg", ".zip", ".rtf", ".html", ".htm",
             ".odt"} | TEXT_EXT | IMAGE_EXT | OFFICE_LEGACY
IGNORE_NAMES = {"thumbs.db", "desktop.ini", ".ds_store"}
CHUNK = 3000
MAX_ZIP_TOTAL = 500 * 1024 * 1024
MAX_DEPTH = 2


class OCR:
    def __init__(self, tesseract: str | None):
        self.path = tesseract
        self.available = False
        self.langs = "eng"
        self.error = ""
        if tesseract:
            try:
                import pytesseract
                pytesseract.pytesseract.tesseract_cmd = tesseract
                td = tessdata_dir(tesseract)
                if td:
                    os.environ.setdefault("TESSDATA_PREFIX", td)
                have = set(pytesseract.get_languages(config=""))
                want = [l for l in OCR_LANGS.split("+") if l in have]
                self.langs = "+".join(want) if want else "eng"
                self.available = "eng" in have or bool(want)
                if "hin" not in have:
                    self.error = "Hindi OCR data not installed; Hindi scans will be read poorly."
            except Exception as e:  # noqa: BLE001
                self.error = f"OCR not available: {e}"
                self.available = False

    def image_to_text(self, img) -> str:
        import pytesseract
        return pytesseract.image_to_string(img, lang=self.langs, config="--psm 3")


def sha1_of(path: Path) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _chunks(text: str, prefix: str = "Part") -> list[Page]:
    text = text or ""
    if len(text) <= CHUNK:
        return [Page(label=f"{prefix} 1", text=text)]
    pages, start, n = [], 0, 1
    while start < len(text):
        end = min(len(text), start + CHUNK)
        cut = text.rfind("\n", start, end)
        if cut <= start + CHUNK // 2:
            cut = end
        pages.append(Page(label=f"{prefix} {n}", text=text[start:cut]))
        start, n = cut, n + 1
    return pages


def _strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s)
    s = re.sub(r"(?s)<br\s*/?>|</p>|</div>|</tr>", "\n", s)
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    return re.sub(r"[ \t]+", " ", html.unescape(s))


# ------------------------------------------------------------------------- readers
def read_pdf(path: Path, ocr: OCR, cancel=lambda: False) -> tuple[list[Page], str]:
    import pymupdf
    pages: list[Page] = []
    note = ""
    with pymupdf.open(path) as d:
        if d.needs_pass:
            raise PermissionError("Password-protected PDF")
        unread = 0
        for i, p in enumerate(d):
            if cancel():
                break
            t = p.get_text() or ""
            if len(t.strip()) < OCR_MIN_CHARS:
                if ocr.available:
                    try:
                        pix = p.get_pixmap(dpi=OCR_DPI)
                        from PIL import Image
                        img = Image.open(io.BytesIO(pix.tobytes("png")))
                        t2 = ocr.image_to_text(img)
                        pages.append(Page(label=str(i + 1), text=t2, ocr=True, unread=len(t2.strip()) < OCR_MIN_CHARS))
                        if len(t2.strip()) < OCR_MIN_CHARS:
                            unread += 1
                        continue
                    except Exception as e:  # noqa: BLE001
                        log.warning("OCR failed on %s p%s: %s", path.name, i + 1, e)
                pages.append(Page(label=str(i + 1), text=t, unread=True))
                unread += 1
            else:
                pages.append(Page(label=str(i + 1), text=t))
        if unread:
            note = f"{unread} page(s) are images that could not be read" + ("" if ocr.available else " (OCR not available)")
    return pages, note


def read_docx(path: Path) -> list[Page]:
    import docx
    d = docx.Document(str(path))
    parts = [p.text for p in d.paragraphs]
    for t in d.tables:
        for row in t.rows:
            parts.append(" | ".join(c.text.strip() for c in row.cells))
    for s in d.sections:
        for p in s.header.paragraphs + s.footer.paragraphs:
            if p.text.strip():
                parts.append(p.text)
    return _chunks("\n".join(parts))


def read_xlsx(path: Path) -> list[Page]:
    from openpyxl import load_workbook
    wb = load_workbook(path, read_only=True, data_only=True)
    pages = []
    try:
        for ws in wb.worksheets:
            lines = []
            for i, row in enumerate(ws.iter_rows(values_only=True)):
                if i > 5000:
                    lines.append("… (sheet truncated after 5000 rows)")
                    break
                vals = [str(v) for v in row if v not in (None, "")]
                if vals:
                    lines.append(" | ".join(vals))
            pages.append(Page(label=f"Sheet '{ws.title}'", text="\n".join(lines)))
    finally:
        wb.close()
    return pages


def read_pptx(path: Path) -> list[Page]:
    from pptx import Presentation
    pr = Presentation(str(path))
    pages = []
    for i, s in enumerate(pr.slides, 1):
        txt = []
        for sh in s.shapes:
            if sh.has_text_frame:
                txt.append(sh.text_frame.text)
            if getattr(sh, "has_table", False) and sh.has_table:
                for r in sh.table.rows:
                    txt.append(" | ".join(c.text for c in r.cells))
        pages.append(Page(label=f"Slide {i}", text="\n".join(txt)))
    return pages


def read_text(path: Path) -> list[Page]:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            return _chunks(raw.decode(enc))
        except UnicodeDecodeError:
            continue
    return _chunks(raw.decode("utf-8", errors="ignore"))


def read_rtf(path: Path) -> list[Page]:
    try:
        from striprtf.striprtf import rtf_to_text
        return _chunks(rtf_to_text(path.read_text(errors="ignore")))
    except ImportError:
        txt = re.sub(r"\\[a-z]+-?\d* ?|[{}]", " ", path.read_text(errors="ignore"))
        return _chunks(txt)


def read_html(path: Path) -> list[Page]:
    return _chunks(_strip_html(path.read_text(errors="ignore")))


def read_odt(path: Path) -> list[Page]:
    with zipfile.ZipFile(path) as z:
        xml = z.read("content.xml").decode("utf-8", errors="ignore")
    return _chunks(_strip_html(xml))


def read_image(path: Path, ocr: OCR) -> tuple[list[Page], str]:
    if not ocr.available:
        return [Page(label="1", text="", unread=True)], "Image could not be read (OCR not available)"
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        frames = []
        try:
            n = getattr(im, "n_frames", 1)
        except Exception:  # noqa: BLE001
            n = 1
        for i in range(min(n, 50)):
            im.seek(i)
            frame = ImageOps.exif_transpose(im.convert("RGB"))
            t = ocr.image_to_text(frame)
            frames.append(Page(label=str(i + 1), text=t, ocr=True, unread=len(t.strip()) < OCR_MIN_CHARS))
    note = "Read with OCR" + ("; some text could not be read" if any(p.unread for p in frames) else "")
    return frames, note


def convert_legacy(path: Path, workdir: Path) -> Path | None:
    soffice = find_soffice()
    if not soffice:
        return None
    target = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx"}[path.suffix.lower()]
    try:
        subprocess.run([soffice, "--headless", "--convert-to", target, "--outdir", str(workdir), str(path)],
                       check=True, timeout=120, capture_output=True,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        out = workdir / (path.stem + "." + target)
        return out if out.is_file() else None
    except Exception as e:  # noqa: BLE001
        log.warning("Legacy conversion failed for %s: %s", path, e)
        return None


# ------------------------------------------------------------------------- dispatcher
def read_file(path: Path, ocr: OCR, max_mb: int, workdir: Path, display: str | None = None,
              depth: int = 0, cancel=lambda: False) -> list[Doc]:
    """Returns one Doc for the file plus any Docs for attachments / zip members."""
    display = display or path.name
    ext = path.suffix.lower()
    doc = Doc(path=str(path), name=display, ext=ext)
    out = [doc]
    try:
        doc.size = path.stat().st_size
    except OSError as e:
        doc.status, doc.note = "skipped", f"Cannot access file: {e.strerror}"
        return out
    if path.name.lower() in IGNORE_NAMES or path.name.startswith("~$"):
        doc.status, doc.note = "skipped", "System or temporary file"
        return out
    if ext not in SUPPORTED:
        doc.status, doc.note = "skipped", f"File type '{ext or 'none'}' is not supported"
        return out
    if doc.size == 0:
        doc.status, doc.note = "skipped", "Empty file"
        return out
    if doc.size > max_mb * 1024 * 1024:
        doc.status, doc.note = "skipped", f"Larger than {max_mb} MB limit (change in Settings)"
        return out
    try:
        doc.sha1 = sha1_of(path)
        if ext == ".pdf":
            doc.pages, doc.note = read_pdf(path, ocr, cancel)
        elif ext == ".docx":
            doc.pages = read_docx(path)
        elif ext in (".xlsx", ".xlsm"):
            doc.pages = read_xlsx(path)
        elif ext == ".pptx":
            doc.pages = read_pptx(path)
        elif ext in TEXT_EXT:
            doc.pages = read_text(path)
        elif ext == ".rtf":
            doc.pages = read_rtf(path)
        elif ext in (".html", ".htm"):
            doc.pages = read_html(path)
        elif ext == ".odt":
            doc.pages = read_odt(path)
        elif ext in IMAGE_EXT:
            doc.pages, doc.note = read_image(path, ocr)
        elif ext in OFFICE_LEGACY:
            conv = convert_legacy(path, workdir)
            if not conv:
                doc.status = "skipped"
                doc.note = "Old Office format: please save it as .docx / .xlsx / .pptx and scan again"
                return out
            sub = read_file(conv, ocr, max_mb, workdir, display, depth, cancel)[0]
            doc.pages, doc.note = sub.pages, "Converted from old Office format"
        elif ext == ".eml":
            out += _read_eml(path, doc, ocr, max_mb, workdir, depth, cancel)
        elif ext == ".msg":
            out += _read_msg(path, doc, ocr, max_mb, workdir, depth, cancel)
        elif ext == ".zip":
            out += _read_zip(path, doc, ocr, max_mb, workdir, depth, cancel)
        if doc.status == "ok" and doc.pages and all(p.unread for p in doc.pages):
            doc.status = "partial"
        elif doc.status == "ok" and any(p.unread for p in doc.pages):
            doc.status = "partial"
    except PermissionError as e:
        doc.status, doc.note, doc.pages = "skipped", str(e) or "Permission denied or file locked", []
    except zipfile.BadZipFile:
        doc.status, doc.note, doc.pages = "skipped", "File is damaged or not a valid Office/ZIP file", []
    except Exception as e:  # noqa: BLE001
        log.exception("Failed to read %s", path)
        msg = str(e)
        if "package not found" in msg.lower() or "not a zip" in msg.lower():
            doc.status, doc.note, doc.pages = "skipped", "File is damaged or not a valid Office/ZIP file", []
            return out
        if "password" in msg.lower() or "encrypted" in msg.lower():
            msg = "Password-protected file"
        doc.status, doc.note, doc.pages = "skipped", f"Could not read file ({msg[:120]})", []
    return out


def _save_part(workdir: Path, name: str, data: bytes) -> Path:
    safe = re.sub(r"[^\w.\- ]", "_", name)[:120] or "attachment"
    d = Path(tempfile.mkdtemp(dir=workdir))
    p = d / safe
    p.write_bytes(data)
    return p


def _read_eml(path: Path, doc: Doc, ocr, max_mb, workdir, depth, cancel) -> list[Doc]:
    with open(path, "rb") as f:
        msg = email.message_from_binary_file(f, policy=email.policy.default)
    head = f"Subject: {msg.get('subject', '')}\nFrom: {msg.get('from', '')}\nTo: {msg.get('to', '')}\nDate: {msg.get('date', '')}\n\n"
    body = ""
    extra: list[Doc] = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        fn = part.get_filename()
        ctype = part.get_content_type()
        if fn and depth < MAX_DEPTH:
            data = part.get_payload(decode=True) or b""
            p = _save_part(workdir, fn, data)
            extra += read_file(p, ocr, max_mb, workdir, f"{doc.name} › {fn}", depth + 1, cancel)
            for e in extra:
                e.parent = doc.name
        elif ctype == "text/plain":
            body += part.get_content() + "\n"
        elif ctype == "text/html" and not body:
            body += _strip_html(part.get_content()) + "\n"
    doc.pages = _chunks(head + body, "Part")
    if extra:
        doc.note = f"E-mail with {len(extra)} attachment item(s)"
    return extra


def _read_msg(path: Path, doc: Doc, ocr, max_mb, workdir, depth, cancel) -> list[Doc]:
    try:
        import extract_msg
    except ImportError:
        doc.status, doc.note = "skipped", "Outlook .msg support not installed; save the e-mail as .eml or PDF"
        return []
    m = extract_msg.Message(str(path))
    try:
        head = f"Subject: {m.subject}\nFrom: {m.sender}\nTo: {m.to}\nDate: {m.date}\n\n"
        doc.pages = _chunks(head + (m.body or ""))
        extra = []
        if depth < MAX_DEPTH:
            for a in m.attachments:
                name = getattr(a, "longFilename", None) or getattr(a, "shortFilename", None) or "attachment"
                data = getattr(a, "data", None)
                if isinstance(data, bytes):
                    p = _save_part(workdir, name, data)
                    sub = read_file(p, ocr, max_mb, workdir, f"{doc.name} › {name}", depth + 1, cancel)
                    for s in sub:
                        s.parent = doc.name
                    extra += sub
        return extra
    finally:
        m.close()


def _read_zip(path: Path, doc: Doc, ocr, max_mb, workdir, depth, cancel) -> list[Doc]:
    extra: list[Doc] = []
    with zipfile.ZipFile(path) as z:
        total = sum(i.file_size for i in z.infolist())
        if total > MAX_ZIP_TOTAL:
            doc.status, doc.note = "skipped", "ZIP is too large to unpack safely"
            return []
        if depth >= MAX_DEPTH:
            doc.status, doc.note = "skipped", "ZIP inside ZIP is too deep; unzip it first"
            return []
        target = Path(tempfile.mkdtemp(dir=workdir))
        for info in z.infolist():
            if info.is_dir():
                continue
            if info.flag_bits & 0x1:
                extra.append(Doc(path=str(path), name=f"{doc.name} › {info.filename}", ext=Path(info.filename).suffix.lower(),
                                 status="skipped", note="Password-protected ZIP member", parent=doc.name))
                continue
            dest = (target / info.filename).resolve()
            root = target.resolve()
            if os.path.commonpath([str(dest), str(root)]) != str(root):   # zip-slip guard
                extra.append(Doc(path=str(path), name=f"{doc.name} › {info.filename}", ext=Path(info.filename).suffix.lower(),
                                 status="skipped", note="Unsafe path inside ZIP – not extracted", parent=doc.name))
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
            sub = read_file(dest, ocr, max_mb, workdir, f"{doc.name} › {info.filename}", depth + 1, cancel)
            for s in sub:
                s.parent = doc.name
            extra += sub
    doc.pages = [Page(label="1", text=f"ZIP archive with {len(extra)} item(s)")]
    doc.note = f"ZIP archive: {len(extra)} item(s) unpacked"
    return extra
