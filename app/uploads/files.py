"""Opens a file someone sent us, safely: a photo, a screenshot or a PDF.

The name and type they claim don't matter; we look at the bytes. A PDF from an airline
holds real text, which is exact, so we take that. Only a scan or a photo needs a model
that can see.
"""

import io
from dataclasses import dataclass, field

import pdfplumber
from PIL import Image, ImageOps

MAX_BYTES = 10 * 1024 * 1024
MAX_PAGES = 3  # the flights are on the first page; the rest is terms and conditions
MAX_TEXT = 8000  # characters
MAX_SIDE = 1600  # pixels: enough to read small print, and cheaper to send
ENOUGH_TEXT = 80  # fewer characters than this means the PDF is really a scan

Image.MAX_IMAGE_PIXELS = 50_000_000  # a tiny file can unpack into a huge image and eat all memory


class UploadProblem(Exception):
    """We can't use this file. `key` is the text to show them, in app/phrases/."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


@dataclass
class OpenedFile:
    text: str | None = None  # exact text, from a digital PDF
    images: list[bytes] = field(default_factory=list)  # JPEGs, for everything else


def open_file(data: bytes) -> OpenedFile:
    if len(data) > MAX_BYTES:
        raise UploadProblem("file_too_big")
    try:
        return open_pdf(data) if data[:5] == b"%PDF-" else OpenedFile(images=[as_jpeg(Image.open(io.BytesIO(data)))])
    except Exception as e:  # broken file, password, not an image: these libraries raise many kinds
        raise UploadProblem("file_unreadable") from e


def open_pdf(data: bytes) -> OpenedFile:
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = pdf.pages[:MAX_PAGES]
        text = "\n".join(page.extract_text() or "" for page in pages).strip()
        if len(text) >= ENOUGH_TEXT:
            return OpenedFile(text=text[:MAX_TEXT])
        return OpenedFile(images=[as_jpeg(page.to_image(resolution=150).original) for page in pages])


def as_jpeg(image: Image.Image) -> bytes:
    """Upright and not too large. Saving it again also drops hidden data, such as the GPS
    position a phone stores in every photo."""
    image = ImageOps.exif_transpose(image).convert("RGB")
    image.thumbnail((MAX_SIDE, MAX_SIDE))
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()
