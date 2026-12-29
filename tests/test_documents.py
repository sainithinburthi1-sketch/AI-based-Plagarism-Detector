from io import BytesIO
from docx import Document
from reportlab.pdfgen import canvas
import pytest

from document_parser import extract_text_from_file


def test_docx():
    buf = BytesIO()
    doc = Document()
    doc.add_paragraph("A readable DOCX paragraph.")
    doc.save(buf)
    assert extract_text_from_file(buf, "source.docx") == "A readable DOCX paragraph."


def test_pdf():
    buf = BytesIO()
    pdf = canvas.Canvas(buf)
    pdf.drawString(50, 750, "A readable PDF paragraph.")
    pdf.save()
    assert "A readable PDF paragraph." in extract_text_from_file(buf, "source.pdf")


@pytest.mark.parametrize("filename, data", [("bad.doc", b"legacy"), ("bad.exe", b"abc"), ("empty.txt", b""),
    ("null.txt", b"hello\x00"), ("bad.pdf", b"not pdf"), ("bad.docx", b"not zip")])
def test_reject_invalid(filename, data):
    with pytest.raises(ValueError):
        extract_text_from_file(BytesIO(data), filename)


def test_invalid_ocr_language():
    with pytest.raises(ValueError, match="OCR language"):
        extract_text_from_file(BytesIO(b"x"), "scan.png", "unsupported")
