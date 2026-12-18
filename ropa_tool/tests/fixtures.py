"""Builds a synthetic programme folder covering every reader path and edge case."""
import zipfile
from email.message import EmailMessage
from pathlib import Path

import fitz
import openpyxl
from docx import Document
from PIL import Image, ImageDraw, ImageFont
from pptx import Presentation

MOU = ("MEMORANDUM OF UNDERSTANDING between the National Health Mission, Government of Rajasthan and Piramal Foundation. "
       "Purpose: TB screening of tribal households. Data collected will not be shared with any third party without approval. "
       "All records shall be retained for seven (7) years after the end of the project. The Department of Health and Family "
       "Welfare is the owner of the data. Confidentiality shall be maintained by both parties.")
GRANT = ("GRANT SUPPORT AGREEMENT between the Funding Source and Piramal Swasthya Management and Research Institute (PSMRI). "
         "All data, reports and deliverables shall be the sole property of the Funding Source. UNOPS shall have the right of "
         "access to all records. The Grantee shall keep records for seven years. Disbursement schedule and budget in Annex D.")
LETTER = ("Office of the District Collector, Nashik, Maharashtra. Ref No. DHS/TB/2026/114. Date: 03/09/2026. To, The Programme "
          "Lead, Piramal Foundation. Subject: Permission for the community health programme. Permission is granted subject to strict "
          "adherence to data security, confidentiality and data sharing guidelines.")
VENDOR = ("SERVICE AGREEMENT. The Vendor (processor) shall process personal data only on documented instructions of Piramal "
          "Foundation, implement reasonable security safeguards, notify any personal data breach within 24 hours, and delete "
          "data at the end of the contract. Sub-processors require prior written approval.")
FORM = ("Household screening form. Name of beneficiary, Age, Sex, Mobile number, Aadhaar number, Address / village, "
        "Household members, Occupation, Monthly income. Consent: obtained verbally from head of household. "
        "Share line list on WhatsApp group daily.")


def font(size=36):
    for f in ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/arial.ttf"):
        try:
            return ImageFont.truetype(f, size)
        except OSError:
            pass
    return ImageFont.load_default()


def text_image(text: str, path: Path, width=1700):
    img = Image.new("RGB", (width, 900), "white")
    d = ImageDraw.Draw(img)
    words, line, y = text.split(), "", 40
    for w in words:
        if d.textlength(line + " " + w, font=font()) > width - 80:
            d.text((40, y), line, fill="black", font=font())
            y, line = y + 50, w
        else:
            line = (line + " " + w).strip()
    d.text((40, y), line, fill="black", font=font())
    img.save(path)
    return path


def pdf_text(path: Path, text: str, pages=1, password=None):
    doc = fitz.open()
    for i in range(pages):
        p = doc.new_page()
        p.insert_textbox(fitz.Rect(50, 50, 550, 800), text if i == 0 else f"Page {i+1}. " + text, fontsize=10)
    if password:
        doc.save(path, encryption=fitz.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
    else:
        doc.save(path)


def pdf_scanned(path: Path, text: str, tmp: Path):
    img = text_image(text, tmp / "scan.png")
    doc = fitz.open()
    p = doc.new_page(width=850, height=450)
    p.insert_image(p.rect, filename=str(img))
    doc.save(path)


def docx(path: Path, text: str, table=None):
    d = Document()
    for para in text.split(". "):
        d.add_paragraph(para)
    if table:
        t = d.add_table(rows=len(table), cols=len(table[0]))
        for i, row in enumerate(table):
            for j, v in enumerate(row):
                t.cell(i, j).text = v
    d.sections[0].header.paragraphs[0].text = "Piramal Foundation – Confidential"
    d.save(path)


def _mark_encrypted(path: Path, name: bytes):
    """Set the 'encrypted' flag bit on one member (local header and central directory), as a real encrypted ZIP has."""
    b = bytearray(path.read_bytes())
    i = 0
    while (i := b.find(b"PK\x03\x04", i)) >= 0:
        n = int.from_bytes(b[i + 26:i + 28], "little")
        if b[i + 30:i + 30 + n] == name:
            b[i + 6] |= 1
        i += 4
    i = 0
    while (i := b.find(b"PK\x01\x02", i)) >= 0:
        n = int.from_bytes(b[i + 28:i + 30], "little")
        if b[i + 46:i + 46 + n] == name:
            b[i + 8] |= 1
        i += 4
    path.write_bytes(bytes(b))


def build(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    tmp = root.parent / "build_tmp"
    tmp.mkdir(exist_ok=True)
    (root / "Agreements").mkdir()
    (root / "Letters").mkdir()
    (root / "Forms").mkdir()
    (root / ".git").mkdir()
    pdf_text(root / "Agreements" / "MoU_NHM_Rajasthan.pdf", MOU, pages=3)
    pdf_text(root / "Agreements" / "Grant_Support_Agreement.pdf", GRANT, pages=6)
    docx(root / "Agreements" / "Vendor_Service_Agreement.docx", VENDOR)
    pdf_scanned(root / "Letters" / "Nashik_permission_letter.pdf", LETTER, tmp)
    text_image(LETTER.replace("Nashik", "Ranchi").replace("Maharashtra", "Jharkhand"), root / "Letters" / "Jharkhand_letter.jpg")
    (root / "Letters" / "Bihar_letter_hindi.txt").write_text(
        "कार्यालय सिविल सर्जन, पटना, बिहार। विषय: टीबी मुक्त जनजाति अभियान हेतु अनुमति। डेटा किसी के साथ साझा नहीं किया जाएगा।", encoding="utf-8")
    docx(root / "Forms" / "Screening_form.docx", FORM, table=[["Field", "Purpose"], ["Monthly income", ""], ["Aadhaar", "ID"]])
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Line list"
    ws.append(["Name", "Mobile", "Aadhaar", "Village", "State"])
    for i in range(30):
        ws.append([f"Person {i}", f"98765{i:05d}", f"2345 6789 {i:04d}", "Peth", "Maharashtra"])
    wb.save(root / "Forms" / "line_list_export.xlsx")
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Community Health Programme – overview"
    s.placeholders[1].text = "Screening in 8 states: Andhra Pradesh, Gujarat, Jharkhand, Maharashtra, Odisha, Rajasthan."
    prs.save(root / "Programme_overview.pptx")
    (root / "notes.html").write_text("<html><body><h1>SOP</h1><p>Data will be stored on AWS servers in Mumbai.</p>"
                                     "<script>alert(1)</script></body></html>", encoding="utf-8")
    (root / "utf16.txt").write_text("Retention: data will be deleted after 2 years.", encoding="utf-16")
    (root / "policy.rtf").write_text(r"{\rtf1\ansi Data retention policy: \b two years\b0 .}", encoding="ascii")
    # e-mail with a docx attachment
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = "Revised MoU draft", "a@pf.org", "b@pf.org"
    m.set_content("Please find the MoU attached. Phone 9876543210.")
    docx(tmp / "att.docx", "Data processing addendum. The processor shall delete data on request")
    m.add_attachment((tmp / "att.docx").read_bytes(), maintype="application",
                     subtype="vnd.openxmlformats-officedocument.wordprocessingml.document", filename="attached_vendor.docx")
    (root / "mail.eml").write_bytes(bytes(m))
    # zip with nested zip, zip-slip and an 'encrypted' member
    inner = tmp / "inner.zip"
    with zipfile.ZipFile(inner, "w") as z:
        z.writestr("deep.txt", "inner text about consent forms")
    with zipfile.ZipFile(root / "bundle.zip", "w") as z:
        z.writestr("readme.txt", "Bundle of SOP documents. Consent form in Hindi and English.")
        z.write(inner, "inner.zip")
        z.writestr("../../evil.txt", "should never be extracted")
        z.writestr("secret.txt", "x")
    _mark_encrypted(root / "bundle.zip", b"secret.txt")
    # edge cases
    pdf_text(root / "locked.pdf", "secret", password="pw123")
    (root / "corrupt.pdf").write_bytes(b"%PDF-1.4 garbage \x00\x01\x02 not a pdf")
    (root / "fake.docx").write_text("this is not a zip")
    (root / "empty.txt").write_bytes(b"")
    (root / "program.exe").write_bytes(b"MZ\x00\x00")
    (root / "~$MoU_draft.docx").write_bytes(b"lock")
    (root / "Thumbs.db").write_bytes(b"\x00")
    (root / ".git" / "config").write_text("hidden")
    (root / "Agreements" / "MoU_copy.pdf").write_bytes((root / "Agreements" / "MoU_NHM_Rajasthan.pdf").read_bytes())
    return root
