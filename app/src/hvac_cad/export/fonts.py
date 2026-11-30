"""Cyrillic TrueType font discovery and registration for ReportLab & Pillow."""

from __future__ import annotations

from pathlib import Path

from PIL import ImageFont
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont

from hvac_cad.config import FONTS_DIR

FONT_REGULAR_NAME = "HVACSans"
FONT_BOLD_NAME = "HVACSans-Bold"

_REGULAR_CANDIDATES = [
    FONTS_DIR / "DejaVuSans.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path(r"C:\Windows\Fonts\arial.ttf"),
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
]

_BOLD_CANDIDATES = [
    FONTS_DIR / "DejaVuSans-Bold.ttf",
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path(r"C:\Windows\Fonts\arialbd.ttf"),
    Path(r"C:\Windows\Fonts\segoeuib.ttf"),
]

_registered = False


def find_font_path(bold: bool = False) -> Path | None:
    candidates = _BOLD_CANDIDATES if bold else _REGULAR_CANDIDATES
    for path in candidates:
        if path.is_file():
            return path
    return None


def register_cyrillic_fonts() -> tuple[str, str]:
    """Register regular and bold Cyrillic TrueType fonts with ReportLab."""
    global _registered
    if _registered:
        return (FONT_REGULAR_NAME, FONT_BOLD_NAME)

    reg_path = find_font_path(bold=False)
    bold_path = find_font_path(bold=True) or reg_path
    if reg_path is None:
        raise FileNotFoundError("Cyrillic TTF font not found in assets/fonts or system fonts.")

    if FONT_REGULAR_NAME not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT_REGULAR_NAME, str(reg_path)))
    if FONT_BOLD_NAME not in pdfmetrics.getRegisteredFontNames() and bold_path is not None:
        pdfmetrics.registerFont(TTFont(FONT_BOLD_NAME, str(bold_path)))

    _registered = True
    return (FONT_REGULAR_NAME, FONT_BOLD_NAME)


def get_pil_font(size_px: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Return a Pillow TrueType font supporting Cyrillic text."""
    path = find_font_path(bold=bold) or find_font_path(bold=False)
    if path is not None:
        return ImageFont.truetype(str(path), max(8, size_px))
    return ImageFont.load_default()
