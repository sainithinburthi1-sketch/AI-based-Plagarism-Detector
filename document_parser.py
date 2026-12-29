"""Bounded document extraction. Includes OCR for images and scanned pages."""
import io
import os
import re
import zipfile
from pathlib import Path

MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_TEXT_CHARS = 50_000
MAX_PDF_PAGES = 100
MAX_DOCX_EXPANDED = 32 * 1024 * 1024
ALLOWED_EXTENSIONS = {".png", ".jpg", ".jpeg", ".txt", ".pdf", ".docx"}


def clean_text(text):
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text.replace("\r\n", "\n").replace("\r", "\n"))).strip()


def validate_text(text):
    if not isinstance(text, str):
        raise ValueError("Text must be a string.")
    text = clean_text(text)
    if not text:
        raise ValueError("The document has no readable text.")
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError(f"Document text exceeds {MAX_TEXT_CHARS:,} characters. Split it into smaller sections.")
    if "\x00" in text:
        raise ValueError("Binary data is not a supported text document.")
    return text


def _read(file_obj):
    if isinstance(file_obj, (str, os.PathLike)):
        with open(file_obj, "rb") as f:
            data = f.read(MAX_UPLOAD_BYTES + 1)
    else:
        file_obj.seek(0)
        data = file_obj.read(MAX_UPLOAD_BYTES + 1)
        file_obj.seek(0)
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ValueError("File is empty or exceeds the 16 MB upload limit.")
    return data


def parse_txt(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252")


def parse_pdf(data, language=None):
    from pypdf import PdfReader
    if not data.startswith(b"%PDF-"):
        raise ValueError("The file is not a valid PDF.")
    reader = PdfReader(io.BytesIO(data))
    if reader.is_encrypted:
        raise ValueError("Password-protected PDF files are not supported.")
    if len(reader.pages) > MAX_PDF_PAGES:
        raise ValueError(f"PDF exceeds the {MAX_PDF_PAGES}-page limit.")
    parts, size = [], 0
    for page in reader.pages:
        text = page.extract_text() or ""
        size += len(text)
        if size > MAX_TEXT_CHARS:
            raise ValueError("Extracted PDF text is too long. Split the document.")
        parts.append(text)
    missing = [i for i, part in enumerate(parts) if not part.strip()]
    if missing:
        from ocr import pdf_text
        for i, content in zip(missing, pdf_text(data, missing, language), strict=True):
            parts[i] = content
    text = "\n".join(parts)
    if not text.strip():
        raise ValueError("This PDF has no selectable text. OCR found no readable text.")
    return text


def parse_docx(data):
    from docx import Document
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        if len(entries) > 2000 or sum(e.file_size for e in entries) > MAX_DOCX_EXPANDED:
            raise ValueError("The DOCX archive exceeds safe expansion limits.")
        if "word/document.xml" not in archive.namelist():
            raise ValueError("The file is not a valid DOCX document.")
    doc = Document(io.BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            parts.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(parts)


def extract_text_from_file(file_obj, filename=None, language=None):
    if language not in (None, "eng", "hin", "tel", "eng+hin+tel"):
        raise ValueError("Select an available OCR language.")
    name = filename or getattr(file_obj, "filename", None) or str(file_obj)
    ext = Path(name).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise ValueError("Only TXT, PDF, PNG, JPEG and DOCX are supported. Convert legacy DOC files to DOCX first.")
    data = _read(file_obj)
    try:
        if ext in {".png", ".jpg", ".jpeg"}:
            from ocr import image_text
            return validate_text(image_text(data, language))
        if ext == ".pdf":
            return validate_text(parse_pdf(data, language))
        text = {".txt": parse_txt, ".docx": parse_docx}[ext](data)
        return validate_text(text)
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError("The file could not be read. It may be damaged or have the wrong extension.") from exc
