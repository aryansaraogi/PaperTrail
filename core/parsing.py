"""Turn a PDF or image into pages of text plus word boxes, with OCR where needed.

Coordinates are PDF points with the origin at the top left of the visible page.
"""

import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median
from typing import Any

import pdfplumber
import pytesseract
from pdf2image import convert_from_path
from PIL import Image, ImageOps

from core.config import get_settings

MIN_TEXT_LAYER_CHARS = 20
OCR_DPI = 300
PREVIEW_DPI = 130
# Smaller images are enlarged first; Tesseract needs capitals roughly 20 px tall.
MIN_OCR_PIXELS = 2000

Word = dict[str, Any]

# One thread per page is faster than four for single pages, and the worker already runs
# documents in parallel.
os.environ.setdefault("OMP_THREAD_LIMIT", "1")


class ParseError(Exception):
    """The file cannot be read at all."""


class OcrError(Exception):
    """OCR is unavailable or failed for a page."""


@dataclass
class ParsedPage:
    page_number: int
    has_text_layer: bool
    ocr_used: bool
    width: float
    height: float
    image: Image.Image
    words: list[Word] = field(default_factory=list)
    text: str = ""
    ocr_error: str | None = None


def order_words(words: list[Word]) -> tuple[list[Word], str]:
    """Group words into visual lines. Returns them in reading order with the page text.

    Walking left to right and comparing each word with the previous word on a line
    (not with the line's average) keeps lines whole on slightly tilted scans.
    """
    if not words:
        return [], ""
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w["x0"], w["y0"])):
        center, height = (word["y0"] + word["y1"]) / 2, word["y1"] - word["y0"]
        best: list[Word] | None = None
        best_distance = float("inf")
        for line in lines:
            last = line[-1]
            distance = abs((last["y0"] + last["y1"]) / 2 - center)
            limit = 0.5 * max(1.0, min(height, last["y1"] - last["y0"]))
            overlaps = word["x0"] < last["x1"] - 0.3 * (last["x1"] - last["x0"])
            if distance <= limit and distance < best_distance and not overlaps:
                best, best_distance = line, distance
        if best is None:
            lines.append([word])
        else:
            best.append(word)

    lines.sort(key=lambda line: median((w["y0"] + w["y1"]) / 2 for w in line))
    rendered = []
    for line in lines:
        parts = [line[0]["text"]]
        for previous, word in pairwise(line):
            # A wide gap is a column break; show it so table cells stay apart.
            wide = word["x0"] - previous["x1"] > 1.5 * (word["y1"] - word["y0"])
            parts += ["   " if wide else " ", word["text"]]
        rendered.append("".join(parts))
    return [word for line in lines for word in line], "\n".join(rendered)


def ocr_image(image: Image.Image, points_per_pixel: float) -> list[Word]:
    command = get_settings().resolve_tesseract()
    if command is None:
        raise OcrError("Tesseract is not installed")
    pytesseract.pytesseract.tesseract_cmd = command

    scale = max(1.0, MIN_OCR_PIXELS / max(image.size))
    if scale > 1:
        image = image.resize((round(image.width * scale), round(image.height * scale)))
    try:
        data = pytesseract.image_to_data(
            ImageOps.grayscale(image),
            # 6 = one uniform block. Automatic layout drops sparse table columns.
            config="--psm 6",
            output_type=pytesseract.Output.DICT,
            timeout=120,
        )
    except (pytesseract.TesseractError, RuntimeError, OSError) as exc:
        raise OcrError(str(exc)) from exc

    factor = points_per_pixel / scale
    words: list[Word] = []
    for i, raw in enumerate(data["text"]):
        text = raw.strip()
        if not text or float(data["conf"][i]) < 0:
            continue
        # Table rules come back as tokens made only of line characters.
        if not any(c.isalnum() for c in text) and set(text) <= set("|_-—–=[]{}~.'`‘’\"“”"):
            continue
        left, top = data["left"][i] * factor, data["top"][i] * factor
        words.append(
            {
                "text": text,
                "x0": round(left, 2),
                "y0": round(top, 2),
                "x1": round(left + data["width"][i] * factor, 2),
                "y1": round(top + data["height"][i] * factor, 2),
            }
        )
    return words


def parse_file(path: Path, mime_type: str, skip: frozenset[int]) -> Iterator[ParsedPage]:
    """Yield parsed pages, leaving out page numbers in `skip`."""
    if mime_type == "application/pdf":
        yield from _parse_pdf(path, skip)
    elif 1 not in skip:
        yield _parse_image(path)


def count_pages(path: Path, mime_type: str) -> int:
    if mime_type != "application/pdf":
        return 1
    with _open_pdf(path) as pdf:
        return len(pdf.pages)


def _open_pdf(path: Path) -> Any:
    try:
        return pdfplumber.open(path)
    except Exception as exc:
        reason = "it is password protected" if "assword" in repr(exc) else "it may be damaged"
        raise ParseError(f"This PDF could not be opened: {reason}") from exc


def _parse_pdf(path: Path, skip: frozenset[int]) -> Iterator[ParsedPage]:
    with _open_pdf(path) as pdf:
        for number, page in enumerate(pdf.pages, start=1):
            if number in skip:
                continue
            try:
                # Viewers show the crop box, so measure from its corner.
                left, top, right, bottom = page.cropbox
                words = [
                    {
                        "text": w["text"],
                        "x0": round(float(w["x0"] - left), 2),
                        "y0": round(float(w["top"] - top), 2),
                        "x1": round(float(w["x1"] - left), 2),
                        "y1": round(float(w["bottom"] - top), 2),
                    }
                    for w in page.extract_words()
                ]
            except Exception as exc:
                raise ParseError(f"Page {number} could not be read") from exc
            has_text = sum(len(w["text"]) for w in words) >= MIN_TEXT_LAYER_CHARS
            parsed = ParsedPage(
                page_number=number,
                has_text_layer=has_text,
                ocr_used=not has_text,
                width=float(right - left),
                height=float(bottom - top),
                image=_render(path, number, PREVIEW_DPI if has_text else OCR_DPI),
            )
            if not has_text:
                try:
                    words = ocr_image(parsed.image, parsed.width / parsed.image.width)
                except OcrError as exc:
                    parsed.ocr_error = str(exc)
            parsed.words, parsed.text = order_words(words)
            yield parsed
            page.close()


def _parse_image(path: Path) -> ParsedPage:
    try:
        with Image.open(path) as opened:
            image = ImageOps.exif_transpose(opened).convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ParseError("This image could not be opened") from exc
    # Images have no physical size. Treat the width as A4 so boxes use familiar units.
    points_per_pixel = 595 / image.width
    parsed = ParsedPage(
        page_number=1,
        has_text_layer=False,
        ocr_used=True,
        width=595.0,
        height=round(image.height * points_per_pixel, 2),
        image=image,
    )
    try:
        parsed.words, parsed.text = order_words(ocr_image(image, points_per_pixel))
    except OcrError as exc:
        parsed.ocr_error = str(exc)
    return parsed


def _render(path: Path, page_number: int, dpi: int) -> Image.Image:
    try:
        images: list[Image.Image] = convert_from_path(
            path,
            dpi=dpi,
            first_page=page_number,
            last_page=page_number,
            use_cropbox=True,
            poppler_path=get_settings().resolve_poppler(),
        )
    except Exception as exc:
        raise ParseError(f"Page {page_number} could not be rendered: {exc}") from exc
    if not images:
        raise ParseError(f"Page {page_number} could not be rendered")
    return images[0]


def save_preview(image: Image.Image, path: Path) -> None:
    """Write the page image used for review snippets, at most 1600 px on a side."""
    path.parent.mkdir(parents=True, exist_ok=True)
    preview = image.copy()
    preview.thumbnail((1600, 1600))
    preview.save(path, "JPEG", quality=82)
