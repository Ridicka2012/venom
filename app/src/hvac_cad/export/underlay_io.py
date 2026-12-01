"""Architectural floor-plan underlay loader (PDF via pypdfium2 + raster PNG/JPG) & blob encoder."""
from __future__ import annotations

import io
from pathlib import Path

from PIL import Image


def count_pdf_pages(pdf_path: str | Path) -> int:
    """Return total page count of a PDF file using pypdfium2."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        return len(doc)
    finally:
        doc.close()


def render_pdf_page_to_png_bytes(
    pdf_path: str | Path,
    page_index: int = 0,
    target_dpi: int = 200,
    max_px: int = 5600,
) -> tuple[bytes, int, int]:
    """Render a PDF architectural sheet page to PNG bytes + (width_px, height_px)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(str(pdf_path))
    try:
        if len(doc) == 0:
            raise ValueError("PDF-файл не содержит страниц.")
        idx = max(0, min(int(page_index), len(doc) - 1))
        page = doc[idx]
        w_pt, h_pt = page.get_size()
        scale = max(0.5, float(target_dpi) / 72.0)
        est_max = max(w_pt * scale, h_pt * scale)
        if est_max > max_px and est_max > 0:
            scale *= max_px / est_max
        bitmap = page.render(scale=scale, rotation=0)
        pil_img = bitmap.to_pil().convert("RGBA")
        # Flatten onto white background if PDF has transparent page background
        bg = Image.new("RGBA", pil_img.size, (255, 255, 255, 255))
        bg.alpha_composite(pil_img)
        rgb = bg.convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), rgb.width, rgb.height
    finally:
        doc.close()


def load_underlay_file(
    file_path: str | Path,
    page_index: int = 0,
    target_dpi: int = 200,
    max_px: int = 5600,
) -> tuple[bytes, int, int]:
    """Load either a PDF page or a raster image (.png/.jpg/.bmp) into embedded PNG bytes.

    Returns:
        (png_bytes, width_px, height_px)
    """
    p = Path(file_path)
    if not p.is_file():
        raise FileNotFoundError(f"Файл подложки не найден: {p}")
    if p.suffix.lower() == ".pdf":
        return render_pdf_page_to_png_bytes(
            p, page_index=page_index, target_dpi=target_dpi, max_px=max_px
        )

    with Image.open(p) as im:
        im_conv = im.convert("RGBA") if im.mode in ("RGBA", "LA", "P") else im.convert("RGB")
        w, h = im_conv.size
        if max(w, h) > max_px:
            ratio = max_px / float(max(w, h))
            im_conv = im_conv.resize(
                (max(1, int(round(w * ratio))), max(1, int(round(h * ratio)))),
                Image.Resampling.LANCZOS,
            )
            w, h = im_conv.size
        buf = io.BytesIO()
        im_conv.save(buf, format="PNG", optimize=True)
        return buf.getvalue(), w, h
