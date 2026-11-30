"""GOST R 21.101-2020 (Form 3) sheet geometry, frame, and title block renderer."""

from __future__ import annotations

from dataclasses import dataclass

from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.pdfgen.canvas import Canvas

from hvac_cad.domain.enums import SheetFormat
from hvac_cad.domain.project_models import ProjectMeta

# Landscape sheet dimensions in mm
SHEET_DIMENSIONS_MM: dict[SheetFormat, tuple[float, float]] = {
    SheetFormat.A3: (420.0, 297.0),
    SheetFormat.A2: (594.0, 420.0),
    SheetFormat.A1: (841.0, 594.0),
}

FRAME_LEFT_MM = 20.0
FRAME_MARGIN_MM = 5.0
STAMP_WIDTH_MM = 185.0
STAMP_HEIGHT_MM = 55.0


@dataclass(slots=True)
class SheetFrameGeometry:
    """Usable drawing box and GOST stamp coordinates (in mm, origin at bottom-left)."""

    sheet_w_mm: float
    sheet_h_mm: float
    frame_left_mm: float
    frame_bottom_mm: float
    frame_right_mm: float
    frame_top_mm: float
    stamp_left_mm: float
    stamp_bottom_mm: float

    @property
    def frame_width_mm(self) -> float:
        return self.frame_right_mm - self.frame_left_mm

    @property
    def frame_height_mm(self) -> float:
        return self.frame_top_mm - self.frame_bottom_mm


def get_sheet_frame_geometry(sheet_format: SheetFormat) -> SheetFrameGeometry:
    w, h = SHEET_DIMENSIONS_MM[sheet_format]
    f_left = FRAME_LEFT_MM
    f_bottom = FRAME_MARGIN_MM
    f_right = w - FRAME_MARGIN_MM
    f_top = h - FRAME_MARGIN_MM
    return SheetFrameGeometry(
        sheet_w_mm=w,
        sheet_h_mm=h,
        frame_left_mm=f_left,
        frame_bottom_mm=f_bottom,
        frame_right_mm=f_right,
        frame_top_mm=f_top,
        stamp_left_mm=f_right - STAMP_WIDTH_MM,
        stamp_bottom_mm=f_bottom,
    )


def draw_gost_frame_and_stamp_pdf(
    c: Canvas,
    meta: ProjectMeta,
    geom: SheetFrameGeometry,
    font_reg: str,
    font_bold: str,
    sheet_number: int = 1,
    total_sheets: int = 1,
    sheet_title: str = "План систем вентиляции",
) -> None:
    """Draw GOST R 21.101-2020 outer border, inner frame, and Form 3 title block."""
    c.saveState()

    # Outer sheet border (thin)
    c.setStrokeColor(colors.Color(0.75, 0.75, 0.75))
    c.setLineWidth(0.3 * mm)
    c.rect(0, 0, geom.sheet_w_mm * mm, geom.sheet_h_mm * mm)

    # Inner GOST drawing frame (thick 0.7 mm)
    c.setStrokeColor(colors.black)
    c.setLineWidth(0.7 * mm)
    c.rect(
        geom.frame_left_mm * mm,
        geom.frame_bottom_mm * mm,
        geom.frame_width_mm * mm,
        geom.frame_height_mm * mm,
    )

    # Title block outer box (185 x 55 mm in bottom-right corner)
    sx = geom.stamp_left_mm
    sy = geom.stamp_bottom_mm
    c.rect(sx * mm, sy * mm, STAMP_WIDTH_MM * mm, STAMP_HEIGHT_MM * mm)

    # Left signature column widths: 7, 10, 23, 15, 10 = 65 mm -> x_sep = sx + 65
    # Remaining right block: 120 mm (from sx+65 to sx+185)
    col_x = [sx, sx + 7, sx + 17, sx + 40, sx + 55, sx + 65]
    # Horizontal lines in left 65 mm block (every 5 mm -> 11 rows = 55 mm)
    c.setLineWidth(0.35 * mm)
    for i in range(1, 11):
        y = sy + i * 5.0
        c.line(sx * mm, y * mm, (sx + 65.0) * mm, y * mm)

    # Vertical lines in left 65 mm block
    for x in col_x[1:]:
        c.line(x * mm, sy * mm, x * mm, (sy + STAMP_HEIGHT_MM) * mm)
    c.setLineWidth(0.6 * mm)
    c.line((sx + 65.0) * mm, sy * mm, (sx + 65.0) * mm, (sy + STAMP_HEIGHT_MM) * mm)

    # Right 120 mm block horizontal divisions:
    # Bottom 15 mm: Стадия (15) | Лист (15) | Листов (20) | Организация (70)
    # Wait: top rows:
    # y+40 .. y+55 (15 mm): Шифр проекта (project_code)
    # y+25 .. y+40 (15 mm): Наименование объекта (project_name / object_address)
    # y+15 .. y+25 (10 mm) or y+0..20? Standard Form 3:
    # Let's use clean standard proportions totaling 55 mm:
    # Top 10 mm (y+45..55): Шифр / Обозначение
    # Next 15 mm (y+30..45): Наименование предприятия/объекта
    # Next 15 mm (y+15..30): Наименование чертежа / здания
    # Bottom 15 mm (y+0..15): Стадия (sx+65..80), Лист (sx+80..100), Листов (sx+100..120), Организация (sx+120..185)
    c.setLineWidth(0.5 * mm)
    c.line((sx + 65.0) * mm, (sy + 45.0) * mm, (sx + STAMP_WIDTH_MM) * mm, (sy + 45.0) * mm)
    c.line((sx + 65.0) * mm, (sy + 30.0) * mm, (sx + STAMP_WIDTH_MM) * mm, (sy + 30.0) * mm)
    c.line((sx + 65.0) * mm, (sy + 15.0) * mm, (sx + STAMP_WIDTH_MM) * mm, (sy + 15.0) * mm)
    # Header row for Стадия / Лист / Листов at y+10 (5 mm header + 10 mm value)
    c.setLineWidth(0.35 * mm)
    c.line((sx + 65.0) * mm, (sy + 10.0) * mm, (sx + 120.0) * mm, (sy + 10.0) * mm)
    c.line((sx + 80.0) * mm, sy * mm, (sx + 80.0) * mm, (sy + 15.0) * mm)
    c.line((sx + 100.0) * mm, sy * mm, (sx + 100.0) * mm, (sy + 15.0) * mm)
    c.line((sx + 120.0) * mm, sy * mm, (sx + 120.0) * mm, (sy + 15.0) * mm)

    # Left block headers (at row index 5 -> y = sy + 25..30)
    c.setFillColor(colors.black)
    c.setFont(font_reg, 6.5)
    c.drawCentredString((sx + 3.5) * mm, (sy + 26.5) * mm, "Изм.")
    c.drawCentredString((sx + 12.0) * mm, (sy + 26.5) * mm, "Кол.уч.")
    c.drawCentredString((sx + 28.5) * mm, (sy + 26.5) * mm, "Лист № док.")
    c.drawCentredString((sx + 47.5) * mm, (sy + 26.5) * mm, "Подп.")
    c.drawCentredString((sx + 60.0) * mm, (sy + 26.5) * mm, "Дата")

    # Left block role labels (rows below y+25)
    roles = [
        (4, "Разраб.", meta.designer),
        (3, "Пров.", meta.checker),
        (2, "Т.контр.", ""),
        (1, "Н.контр.", ""),
        (0, "Утв.", ""),
    ]
    for row_idx, role_title, person_name in roles:
        y_txt = (sy + row_idx * 5.0 + 1.5) * mm
        c.setFont(font_reg, 6.5)
        c.drawString((sx + 1.2) * mm, y_txt, role_title)
        if person_name:
            c.drawString((sx + 18.0) * mm, y_txt, person_name[:14])

    # Right block text
    c.setFont(font_bold, 11)
    c.drawCentredString((sx + 125.0) * mm, (sy + 48.0) * mm, meta.project_code or "01-2026-ОВ")

    c.setFont(font_bold, 9)
    c.drawCentredString((sx + 125.0) * mm, (sy + 36.5) * mm, (meta.project_name or "Проект вентиляции")[:42])
    c.setFont(font_reg, 7.5)
    c.drawCentredString((sx + 125.0) * mm, (sy + 31.8) * mm, (meta.object_address or "")[:50])

    c.setFont(font_reg, 8.5)
    c.drawCentredString((sx + 125.0) * mm, (sy + 21.0) * mm, sheet_title[:45])
    c.setFont(font_reg, 7.5)
    c.drawCentredString((sx + 125.0) * mm, (sy + 16.5) * mm, f"Масштаб {meta.sheet_scale_text}")

    # Стадия / Лист / Листов headers and values
    c.setFont(font_reg, 6.5)
    c.drawCentredString((sx + 72.5) * mm, (sy + 11.5) * mm, "Стадия")
    c.drawCentredString((sx + 90.0) * mm, (sy + 11.5) * mm, "Лист")
    c.drawCentredString((sx + 110.0) * mm, (sy + 11.5) * mm, "Листов")

    c.setFont(font_bold, 9.5)
    c.drawCentredString((sx + 72.5) * mm, (sy + 3.5) * mm, meta.stage or "Р")
    c.drawCentredString((sx + 90.0) * mm, (sy + 3.5) * mm, str(sheet_number))
    c.drawCentredString((sx + 110.0) * mm, (sy + 3.5) * mm, str(total_sheets))

    c.setFont(font_bold, 8.0)
    c.drawCentredString((sx + 152.5) * mm, (sy + 6.0) * mm, (meta.organization or "ООО «ПроектОВиК»")[:24])

    c.restoreState()
