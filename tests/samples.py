"""Small documents built in memory."""

import io

import numpy as np
from pdf2image import convert_from_bytes
from PIL import Image
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen.canvas import Canvas

from core.config import get_settings

INVOICE_LINES = [
    (40, 60, "Sharma Textiles Pvt Ltd", 16),
    (40, 80, "GSTIN: 27AAPFU0939F1ZV", 10),
    (40, 94, "14 MG Road, Pune 411001", 10),
    (380, 60, "TAX INVOICE", 14),
    (380, 80, "Invoice No: ST/2026/0042", 10),
    (380, 94, "Date: 05 Nov 2026", 10),
    (380, 108, "Due Date: 05 Dec 2026", 10),
    (40, 160, "Description", 10),
    (300, 160, "Qty", 10),
    (380, 160, "Rate", 10),
    (470, 160, "Amount", 10),
    (40, 180, "Cotton fabric roll", 10),
    (300, 180, "10", 10),
    (380, 180, "1,250.00", 10),
    (470, 180, "12,500.00", 10),
    (40, 196, "Polyester thread box", 10),
    (300, 196, "5", 10),
    (380, 196, "500.00", 10),
    (470, 196, "2,500.00", 10),
    (380, 230, "Subtotal", 10),
    (470, 230, "15,000.00", 10),
    (380, 246, "GST 18%", 10),
    (470, 246, "2,700.00", 10),
    (380, 262, "Total INR", 10),
    (470, 262, "17,700.00", 10),
]


def invoice_pdf(lines: list[tuple[int, int, str, int]] | None = None, pages: int = 1) -> bytes:
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True)
    for page in range(1, pages + 1):
        for x, y, text, size in lines if lines is not None else INVOICE_LINES:
            canvas.setFont("Helvetica", size)
            canvas.drawString(x, A4[1] - y, text)
        if pages > 1:
            canvas.drawString(40, 40, f"Page {page} of {pages}")
        canvas.showPage()
    canvas.save()
    return buffer.getvalue()


def scan(pdf: bytes, angle: float = 0.6, noise: float = 6.0) -> Image.Image:
    """Rasterize the first page, tilt it and add sensor noise."""
    page = convert_from_bytes(pdf, dpi=200, poppler_path=get_settings().resolve_poppler())[0]
    page = page.rotate(angle, fillcolor="white", resample=Image.Resampling.BICUBIC)
    pixels = np.asarray(page, dtype=np.float32)
    pixels = pixels + np.random.default_rng(0).normal(0, noise, pixels.shape)
    return Image.fromarray(pixels.clip(0, 255).astype(np.uint8))


def scan_bytes(pdf: bytes, fmt: str = "PNG") -> bytes:
    """A scanned page as PNG or JPEG, or as an image-only PDF."""
    buffer = io.BytesIO()
    scan(pdf).save(buffer, fmt, resolution=200)
    return buffer.getvalue()
