"""Local OCR with bounded images, page count and execution time."""
import io
import os
import subprocess
import threading
from PIL import Image

PIXELS = 12_000_000
PDF_LOCK = threading.Lock()


def recognize(image, language=None):
    buffer = io.BytesIO()
    image.convert("RGB").save(buffer, format="PNG")
    try:
        output = subprocess.run(["tesseract", "stdin", "stdout", "-l", language or os.getenv("OCR_LANG", "eng")],
                                input=buffer.getvalue(), capture_output=True, timeout=10, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("OCR failed. Check Tesseract and the configured language packs or use selectable text.") from exc
    return output.stdout.decode("utf-8").strip()


def image_text(data, language=None):
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG"]) as image:
        if image.width * image.height > PIXELS:
            raise ValueError("Choose an image under 12 megapixels.")
        return recognize(image, language)


def pdf_text(data, pages, language=None):
    import pypdfium2 as pdfium
    if len(pages) > 8:
        raise ValueError("Split the PDF into sections with up to eight scanned pages each.")
    # PDFium is not thread safe, including across separate documents.
    with PDF_LOCK, pdfium.PdfDocument(data) as pdf:
        for number in pages:
            page = pdf[number]
            width, height = page.get_size()
            if min(width, height) <= 0 or max(width, height) > 5000:
                raise ValueError("Unsupported PDF page size.")
            scale = min(2.5, 3200 / max(width, height))
            yield recognize(page.render(scale=scale).to_pil(), language)
