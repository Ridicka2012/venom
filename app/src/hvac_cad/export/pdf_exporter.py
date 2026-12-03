"""Vector PDF (ReportLab) and high-resolution PNG (Pillow) project sheet exporter."""

from __future__ import annotations

import io
import math
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageOps
from reportlab.lib import colors
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

from hvac_cad.calc.network_automation import build_systems_schedule

from hvac_cad.config import EXHAUST_COLOR_HEX, SUPPLY_COLOR_HEX
from hvac_cad.gui.scene.geometry import damper_half_length_mm
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.enums import BOX_NODE_TYPES, DuctRenderMode, NodeType, SystemType, TerminalKind
from hvac_cad.domain.project_models import NetworkNode, ProjectData, VentSystem
from hvac_cad.export.callouts import (
    PlacedCallout,
    box_obstacle_rects,
    build_callout_specs,
    find_system_root_ids,
    is_auto_end_elbow_90,
    place_callouts,
)
from hvac_cad.export.duct_layout import (
    DuctLayout,
    build_box_layout,
    build_damper_layout,
    build_duct_layouts,
    build_fitting_geometries,
    build_reducer_geometries,
)
from hvac_cad.export.fonts import get_pil_font, register_cyrillic_fonts
from hvac_cad.export.gost_stamp import (
    STAMP_HEIGHT_MM,
    STAMP_WIDTH_MM,
    SheetFrameGeometry,
    draw_gost_frame_and_stamp_pdf,
    get_sheet_frame_geometry,
)
from hvac_cad.export.silencers import SilencerGeometry, build_silencer_geometry
from hvac_cad.export.specification import (
    build_equipment_specification,
    build_room_explication,
)
from hvac_cad.gui.scene.box_geometry import box_rect, box_size
from hvac_cad.gui.scene.fitting_geometry import FittingGeometry
from hvac_cad.gui.scene.reducer_geometry import (
    ReducerGeometry,
    reducer_callout_points,
)

# Нижний предел ширины воздуховода на листе, мм. Всё, что шире, рисуется в реальный размер
# (Ø160, Ø125, Ø100 различаются); предел нужен только чтобы совсем тонкая труба не пропала.
MIN_DUCT_SHEET_WIDTH_MM = 0.35

# Прозрачность архитектурной подложки (совпадает с PlanScene.load_underlay: setOpacity(0.85))
UNDERLAY_OPACITY = 0.85

# Цвет ПВУ (как на экране); коллектор и приточная установка берут цвет своей системы.
ERV_COLOR_HEX = "#3A3A3A"

# Сноска перехода на листе: длина наклонной линии и запас полки, мм.
CALLOUT_LEADER_SHEET_MM = 5.0
CALLOUT_SHELF_PAD_SHEET_MM = 1.0

# Толщина контура стенок трубы и перехода в PDF, мм.
WALL_LINE_SHEET_MM = 0.2

# Толщина линий стыков тройника/крестовины на листе, мм.
FITTING_JOINT_SHEET_MM = 0.24

# Наименьшая полудлина чёрточки стыка в однолинейном режиме на листе, мм.
FITTING_TICK_MIN_SHEET_MM = 1.0


@dataclass(slots=True)
class _PlanTransform:
    world_min_x: float
    world_min_y: float
    world_w: float
    world_h: float
    box_left_mm: float
    box_bottom_mm: float
    box_w_mm: float
    box_h_mm: float
    scale_mm_per_world_mm: float

    def _offsets(self) -> tuple[float, float]:
        drawn_w = self.world_w * self.scale_mm_per_world_mm
        drawn_h = self.world_h * self.scale_mm_per_world_mm
        offset_x = self.box_left_mm + (self.box_w_mm - drawn_w) / 2.0
        offset_top = self.box_bottom_mm + self.box_h_mm - (self.box_h_mm - drawn_h) / 2.0
        return offset_x, offset_top

    def to_sheet_mm(self, wx: float, wy: float) -> tuple[float, float]:
        """Convert world mm (Y-down) to ReportLab sheet mm (Y-up)."""
        offset_x, offset_top = self._offsets()
        sx = offset_x + (wx - self.world_min_x) * self.scale_mm_per_world_mm
        sy = offset_top - (wy - self.world_min_y) * self.scale_mm_per_world_mm
        return (sx, sy)

    def from_sheet_mm(self, sx: float, sy: float) -> tuple[float, float]:
        """Обратное преобразование: лист (мм, Y вверх) -> мир (мм, Y вниз)."""
        offset_x, offset_top = self._offsets()
        wx = (sx - offset_x) / self.scale_mm_per_world_mm + self.world_min_x
        wy = (offset_top - sy) / self.scale_mm_per_world_mm + self.world_min_y
        return (wx, wy)


def _open_underlay_image_and_bounds(
    u,
) -> tuple[Image.Image | None, float, float, tuple[float, float, float, float] | None]:
    """Открыть изображение подложки (с мягкостью 85% как в редакторе) и найти её непустые границы в мм."""
    img_source = None
    if getattr(u, "image_blob", None):
        img_source = io.BytesIO(u.image_blob)
    elif u.image_path and Path(u.image_path).is_file():
        img_source = u.image_path

    mm_per_px = max(float(getattr(u, "mm_per_px", 10.0) or 10.0), 1e-6)
    if img_source is None:
        if u.image_width_px > 0 and u.image_height_px > 0:
            ww = u.image_width_px * mm_per_px
            wh = u.image_height_px * mm_per_px
            return None, ww, wh, (0.0, 0.0, ww, wh)
        return None, 0.0, 0.0, None

    try:
        raw_rgba = Image.open(img_source).convert("RGBA")
        white_bg = Image.new("RGBA", raw_rgba.size, (255, 255, 255, 255))
        flat_rgb = Image.alpha_composite(white_bg, raw_rgba).convert("RGB")
        white_rgb = Image.new("RGB", flat_rgb.size, (255, 255, 255))
        soft_rgb = Image.blend(white_rgb, flat_rgb, UNDERLAY_OPACITY)

        w_px = u.image_width_px or raw_rgba.width
        h_px = u.image_height_px or raw_rgba.height
        ww = w_px * mm_per_px
        wh = h_px * mm_per_px

        # Находим реальную область чертежа подложки без пустых белых полей листа PDF
        thumb = flat_rgb.copy()
        thumb.thumbnail((1024, 1024), Image.Resampling.BILINEAR)
        inv = ImageOps.invert(thumb.convert("L")).point(lambda v: 255 if v > 10 else 0)
        bb = inv.getbbox()
        if bb is not None and thumb.width > 0 and thumb.height > 0:
            kx = ww / thumb.width
            ky = wh / thumb.height
            content_box = (bb[0] * kx, bb[1] * ky, bb[2] * kx, bb[3] * ky)
        else:
            content_box = (0.0, 0.0, ww, wh)
        return soft_rgb.convert("RGBA"), ww, wh, content_box
    except Exception:
        if u.image_width_px > 0 and u.image_height_px > 0:
            ww = u.image_width_px * mm_per_px
            wh = u.image_height_px * mm_per_px
            return None, ww, wh, (0.0, 0.0, ww, wh)
        return None, 0.0, 0.0, None


def _compute_world_bounds(
    project: ProjectData,
    sil_geo: SilencerGeometry,
) -> tuple[float, float, float, float]:
    """Границы чертежа по трассе И архитектурной подложке (чтобы стены и помещения не обрезались)."""
    xs: list[float] = []
    ys: list[float] = []
    for n in project.nodes:
        xs.append(n.x_mm)
        ys.append(n.y_mm)
        if n.node_type == NodeType.SILENCER:
            for px, py in sil_geo.corners(n):
                xs.append(px)
                ys.append(py)
        elif n.node_type in BOX_NODE_TYPES:
            bx0, by0, bx1, by1 = box_rect(n)
            xs.extend([bx0, bx1])
            ys.extend([by0 - 300.0, by1])

    has_underlay_bounds = False
    u_xs: list[float] = []
    u_ys: list[float] = []
    for u in project.underlays:
        _img, _ww, _wh, cbox = _open_underlay_image_and_bounds(u)
        if cbox is not None and (cbox[2] - cbox[0] > 1.0) and (cbox[3] - cbox[1] > 1.0):
            u_xs.extend([cbox[0], cbox[2]])
            u_ys.extend([cbox[1], cbox[3]])
            has_underlay_bounds = True

    if xs and ys and has_underlay_bounds:
        d_min_x, d_max_x = min(xs), max(xs)
        d_min_y, d_max_y = min(ys), max(ys)
        d_span_x = max(1000.0, d_max_x - d_min_x)
        d_span_y = max(1000.0, d_max_y - d_min_y)
        u_min_x, u_max_x = min(u_xs), max(u_xs)
        u_min_y, u_max_y = min(u_ys), max(u_ys)
        u_span_x = u_max_x - u_min_x
        u_span_y = u_max_y - u_min_y
        # Для всех обычных поэтажных планов включаем подложку целиком; для гигантских генпланов — окрестность трассы
        if u_span_x <= max(d_span_x * 3.5, 36000.0) and u_span_y <= max(d_span_y * 3.5, 28000.0):
            xs.extend([u_min_x, u_max_x])
            ys.extend([u_min_y, u_max_y])
        else:
            reach_x = max(4000.0, d_span_x * 1.1)
            reach_y = max(3500.0, d_span_y * 1.1)
            xs.extend([max(u_min_x, d_min_x - reach_x), min(u_max_x, d_max_x + reach_x)])
            ys.extend([max(u_min_y, d_min_y - reach_y), min(u_max_y, d_max_y + reach_y)])
    elif not xs or not ys:
        xs.extend(u_xs)
        ys.extend(u_ys)

    if not xs or not ys:
        return (0.0, 0.0, 10000.0, 8000.0)
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    if has_underlay_bounds:
        pad_x = max(380.0, (max_x - min_x) * 0.035)
        pad_y = max(340.0, (max_y - min_y) * 0.035)
    else:
        pad_x = max(750.0, (max_x - min_x) * 0.08)
        pad_y = max(650.0, (max_y - min_y) * 0.075)
    w = max(1000.0, (max_x - min_x) + 2 * pad_x)
    h = max(1000.0, (max_y - min_y) + 2 * pad_y)
    return (min_x - pad_x, min_y - pad_y, w, h)


def _build_plan_transform(
    project: ProjectData,
    geom: SheetFrameGeometry,
    reserve_right_col_mm: float,
    sil_geo: SilencerGeometry,
) -> _PlanTransform:
    wx0, wy0, ww, wh = _compute_world_bounds(project, sil_geo)
    if reserve_right_col_mm > 0.0:
        box_left = geom.frame_left_mm + 4.0
        box_bottom = geom.frame_bottom_mm + 4.0
        box_w = max(80.0, geom.frame_width_mm - reserve_right_col_mm - 10.0)
        box_h = geom.frame_height_mm - 10.0
        scale = min(box_w / ww, box_h / wh)
    else:
        # Таблицы вынесены на Лист 2: выбираем наибольший масштаб без наезда на основной штамп ГОСТ (185×55 мм)
        box_left = geom.frame_left_mm + 4.0
        w_above = max(80.0, geom.frame_width_mm - 8.0)
        h_above = max(80.0, geom.frame_height_mm - STAMP_HEIGHT_MM - 8.0)
        scale_above = min(w_above / ww, h_above / wh)

        w_side = max(80.0, geom.frame_width_mm - STAMP_WIDTH_MM - 10.0)
        h_side = max(80.0, geom.frame_height_mm - 8.0)
        scale_side = min(w_side / ww, h_side / wh)

        if scale_above >= scale_side:
            box_bottom = geom.frame_bottom_mm + STAMP_HEIGHT_MM + 3.0
            box_w, box_h, scale = w_above, h_above, scale_above
        else:
            box_bottom = geom.frame_bottom_mm + 4.0
            box_w, box_h, scale = w_side, h_side, scale_side

    return _PlanTransform(
        world_min_x=wx0,
        world_min_y=wy0,
        world_w=ww,
        world_h=wh,
        box_left_mm=box_left,
        box_bottom_mm=box_bottom,
        box_w_mm=box_w,
        box_h_mm=box_h,
        scale_mm_per_world_mm=scale,
    )


def _should_overflow_tables_to_sheet2(
    project: ProjectData,
    geom: SheetFrameGeometry,
    sil_geo: SilencerGeometry,
    needed_h_mm: float,
    available_table_h_mm: float,
    has_tables: bool,
) -> bool:
    """Нужно ли вынести таблицы ГОСТ на отдельный лист / расширенное поле, чтобы не сжимать план."""
    if not project.meta.allow_table_overflow_sheet or not has_tables:
        return False
    if needed_h_mm > available_table_h_mm:
        return True
    # На формате А3 (420×297) правая колонка 185 мм съедает почти половину ширины листа:
    # если без таблиц масштаб плана вырастает >= чем на 25%, выносим таблицы на Лист 2.
    if geom.sheet_w_mm <= 430.0:
        tf_with_col = _build_plan_transform(project, geom, STAMP_WIDTH_MM + 4.0, sil_geo)
        tf_full = _build_plan_transform(project, geom, 0.0, sil_geo)
        if tf_full.scale_mm_per_world_mm >= tf_with_col.scale_mm_per_world_mm * 1.25:
            return True
    return False


def _system_color_hex(sys_obj: VentSystem | None) -> str:
    if sys_obj is None:
        return SUPPLY_COLOR_HEX
    if sys_obj.color_hex:
        return sys_obj.color_hex
    return SUPPLY_COLOR_HEX if sys_obj.system_type == SystemType.SUPPLY else EXHAUST_COLOR_HEX


def _box_color_hex(node: NetworkNode, systems_by_id: dict) -> str:
    """Цвет бокса: ПВУ — тёмно-серый, остальные — цвет системы."""
    if node.node_type == NodeType.ERV:
        return ERV_COLOR_HEX
    return _system_color_hex(systems_by_id.get(node.system_id))


def _hex_to_rgb(col_hex: str) -> tuple[int, int, int]:
    return (int(col_hex[1:3], 16), int(col_hex[3:5], 16), int(col_hex[5:7], 16))


def _darken_hex(col_hex: str, factor: float = 0.68) -> str:
    r, g, b = _hex_to_rgb(col_hex)
    return f"#{max(0, int(r * factor)):02x}{max(0, int(g * factor)):02x}{max(0, int(b * factor)):02x}"


def _incident_counts(layouts) -> dict:
    """Сколько участков подходит к каждому узлу (по раскладке воздуховодов)."""
    counts: dict = {}
    for lay in layouts:
        seg = lay.segment
        counts[seg.start_node_id] = counts.get(seg.start_node_id, 0) + 1
        counts[seg.end_node_id] = counts.get(seg.end_node_id, 0) + 1
    return counts


def _trim_for_reducers(seg, pts, red_by_node: dict):
    """Обрезать отрезок участка по концам переходов (на половину длины перехода)."""
    if pts is None or not red_by_node:
        return pts
    (ax, ay), (bx, by) = pts
    dx = bx - ax
    dy = by - ay
    dist = math.hypot(dx, dy)
    if dist < 1e-6:
        return pts
    ux = dx / dist
    uy = dy / dist
    g_start = red_by_node.get(seg.start_node_id)
    g_end = red_by_node.get(seg.end_node_id)
    limit = dist * (0.45 if (g_start is not None and g_end is not None) else 0.9)
    if g_start is not None:
        t = min(g_start.length_mm / 2.0, limit)
        ax += ux * t
        ay += uy * t
    if g_end is not None:
        t = min(g_end.length_mm / 2.0, limit)
        bx -= ux * t
        by -= uy * t
    return ((ax, ay), (bx, by))


def _single_line_points(
    seg,
    nodes_by_id: dict,
    sil_geo: SilencerGeometry,
    red_by_node: dict | None = None,
):
    """Концы участка для однолинейного режима: у бокса — на его краю, у глушителя и перехода — обрезанные."""
    sn = nodes_by_id.get(seg.start_node_id)
    en = nodes_by_id.get(seg.end_node_id)
    pts = sil_geo.trimmed_points(seg)
    pts = _trim_for_reducers(seg, pts, red_by_node or {})
    if pts is None:
        return None
    (ax, ay), (bx, by) = pts
    ln = math.hypot(bx - ax, by - ay)
    if ln > 1e-6:
        ux, uy = (bx - ax) / ln, (by - ay) / ln
        ta = min(damper_half_length_mm(seg.plan_width_mm, True), ln * 0.4) if (sn and sn.node_type == NodeType.DAMPER) else 0.0
        tb = min(damper_half_length_mm(seg.plan_width_mm, True), ln * 0.4) if (en and en.node_type == NodeType.DAMPER) else 0.0
        if ta + tb < ln - 1.0:
            pts = ((ax + ux * ta, ay + uy * ta), (bx - ux * tb, by - uy * tb))
    return pts


def _reducer_polygon(g: ReducerGeometry, min_d_mm: float) -> list[tuple[float, float]]:
    """Четыре угла трапеции перехода (мир, мм); при очень мелком масштабе расширяется до минимальной ширины."""
    poly = [(float(p[0]), float(p[1])) for p in g.polygon]
    if min_d_mm <= 0.0 or len(poly) != 4:
        return poly
    fb = max(1.0, min_d_mm / g.big_d) if g.big_d > 0 else 1.0
    fs = max(1.0, min_d_mm / g.small_d) if g.small_d > 0 else 1.0
    if fb == 1.0 and fs == 1.0:
        return poly
    bp, sp, sm, bm = poly

    def widen(a, b, f):
        mx = (a[0] + b[0]) / 2.0
        my = (a[1] + b[1]) / 2.0
        return (
            (mx + (a[0] - mx) * f, my + (a[1] - my) * f),
            (mx + (b[0] - mx) * f, my + (b[1] - my) * f),
        )

    bp2, bm2 = widen(bp, bm, fb)
    sp2, sm2 = widen(sp, sm, fs)
    return [bp2, sp2, sm2, bm2]


def _reducer_axis_ends(g: ReducerGeometry) -> tuple[tuple[float, float], tuple[float, float]]:
    """Середины торцов трапеции: большой и малый (для оси в однолинейном режиме)."""
    bp, sp, sm, bm = [(float(p[0]), float(p[1])) for p in g.polygon]
    big_mid = ((bp[0] + bm[0]) / 2.0, (bp[1] + bm[1]) / 2.0)
    small_mid = ((sp[0] + sm[0]) / 2.0, (sp[1] + sm[1]) / 2.0)
    return big_mid, small_mid


def _fitting_joint_lines(
    geo: FittingGeometry,
    scale: float,
    single_line: bool,
) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Линии стыков тройника/крестовины в мм плана.

    В однолинейном режиме чёрточки на мелком листе растягиваются до минимальной
    видимой длины (FITTING_TICK_MIN_SHEET_MM на листе), иначе их не видно на линии трубы.
    """
    min_half = FITTING_TICK_MIN_SHEET_MM / scale if (single_line and scale > 0.0) else 0.0
    out: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for p1, p2 in geo.joints:
        dx = p2[0] - p1[0]
        dy = p2[1] - p1[1]
        ln = math.hypot(dx, dy)
        if ln < 1e-9:
            continue
        ux = dx / ln
        uy = dy / ln
        half = max(ln / 2.0, min_half)
        mx = (p1[0] + p2[0]) / 2.0
        my = (p1[1] + p2[1]) / 2.0
        out.append(
            (
                (mx - ux * half, my - uy * half),
                (mx + ux * half, my + uy * half),
            )
        )
    return out


def _callout_sheet_points(
    g: ReducerGeometry,
    tf: _PlanTransform,
    text_w_mm: float,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Точки сноски перехода в миллиметрах листа (Y вверх): начало, излом, конец полки."""
    scale = tf.scale_mm_per_world_mm
    leader_world = CALLOUT_LEADER_SHEET_MM / scale
    shelf_world = (text_w_mm + CALLOUT_SHELF_PAD_SHEET_MM) / scale
    p0, p1, p2 = reducer_callout_points(g, leader_world, shelf_world)
    return (
        tf.to_sheet_mm(p0[0], p0[1]),
        tf.to_sheet_mm(p1[0], p1[1]),
        tf.to_sheet_mm(p2[0], p2[1]),
    )


def _box_amp_sheet_mm(node: NetworkNode, scale: float) -> float:
    """Половина размаха зигзага нагревателя на листе, мм (как в items.py)."""
    _w, h = box_size(node)
    return max(20.0, min(h * 0.05, 50.0)) * scale


def _pick_segment_label(
    seg,
    avail_mm: float,
    text_width_mm,
) -> str | None:
    """Выбрать подпись участка, которая реально помещается вдоль видимой части трубы."""
    sec = seg.section_label
    full = sec
    if seg.flow_m3h > 0:
        full += f" ({seg.flow_m3h:.0f} м³/ч)"
    short = sec
    for txt in (full, short):
        need = text_width_mm(txt) + 1.4
        if avail_mm >= need:
            return txt
    return None


def _draw_pdf_table(
    c: Canvas,
    x_mm: float,
    y_top_mm: float,
    col_widths_mm: list[float],
    headers: list[str],
    rows: list[list[str]],
    title: str,
    font_reg: str,
    font_bold: str,
    row_h_mm: float = 5.2,
) -> float:
    """Draw a GOST-styled table downward from y_top_mm; returns ending bottom y_mm."""
    total_w = sum(col_widths_mm)
    c.saveState()
    c.setFillColor(colors.black)
    c.setFont(font_bold, 8.0)
    c.drawString(x_mm * mm, (y_top_mm + 1.5) * mm, title)

    cur_y = y_top_mm
    # Header
    c.setStrokeColor(colors.black)
    c.setLineWidth(0.35 * mm)
    c.setFillColor(colors.Color(0.93, 0.94, 0.96))
    c.rect(x_mm * mm, (cur_y - row_h_mm) * mm, total_w * mm, row_h_mm * mm, fill=1, stroke=1)
    c.setFillColor(colors.black)
    c.setFont(font_bold, 6.2)
    cx = x_mm
    for idx, (hdr, cw) in enumerate(zip(headers, col_widths_mm)):
        if idx > 0:
            c.line(cx * mm, cur_y * mm, cx * mm, (cur_y - row_h_mm) * mm)
        c.drawCentredString((cx + cw / 2.0) * mm, (cur_y - row_h_mm + 1.6) * mm, hdr)
        cx += cw
    cur_y -= row_h_mm

    # Data rows
    c.setFont(font_reg, 6.0)
    for row in rows:
        c.rect(x_mm * mm, (cur_y - row_h_mm) * mm, total_w * mm, row_h_mm * mm, fill=0, stroke=1)
        cx = x_mm
        for idx, (val, cw) in enumerate(zip(row, col_widths_mm)):
            if idx > 0:
                c.line(cx * mm, cur_y * mm, cx * mm, (cur_y - row_h_mm) * mm)
            text = str(val)
            max_chars = max(3, int(cw / 1.45))
            if len(text) > max_chars:
                text = text[: max_chars - 1] + "…"
            c.drawString((cx + 1.0) * mm, (cur_y - row_h_mm + 1.5) * mm, text)
            cx += cw
        cur_y -= row_h_mm
    c.restoreState()
    return cur_y


def _pdf_poly_path(c: Canvas, pts_sheet: list[tuple[float, float]], close: bool):
    path = c.beginPath()
    path.moveTo(pts_sheet[0][0] * mm, pts_sheet[0][1] * mm)
    for p in pts_sheet[1:]:
        path.lineTo(p[0] * mm, p[1] * mm)
    if close:
        path.close()
    return path


def _draw_silencer_pdf(
    c: Canvas,
    node: NetworkNode,
    sil_geo: SilencerGeometry,
    tf: _PlanTransform,
    col,
    font_bold: str,
    show_inline_label: bool = False,
) -> None:
    """Шумоглушитель: прямоугольник с фланцами и двумя перегородками."""
    corners = [tf.to_sheet_mm(px, py) for px, py in sil_geo.corners(node)]
    c.saveState()
    path = _pdf_poly_path(c, corners, True)
    c.setFillColor(colors.white)
    c.setStrokeColor(col)
    c.setLineWidth(0.35 * mm)
    c.drawPath(path, stroke=1, fill=1)
    c.setFillColor(colors.Color(col.red, col.green, col.blue, alpha=0.12))
    c.drawPath(path, stroke=0, fill=1)
    c.setLineWidth(0.25 * mm)
    for (ax, ay), (bx, by) in sil_geo.flange_lines(node):
        p1 = tf.to_sheet_mm(ax, ay)
        p2 = tf.to_sheet_mm(bx, by)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    c.setLineWidth(0.2 * mm)
    for (ax, ay), (bx, by) in sil_geo.baffle_lines(node):
        p1 = tf.to_sheet_mm(ax, ay)
        p2 = tf.to_sheet_mm(bx, by)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    if show_inline_label:
        nx, _ny = tf.to_sheet_mm(node.x_mm, node.y_mm)
        top = max(p[1] for p in corners)
        c.setFillColor(colors.black)
        c.setFont(font_bold, 5.5)
        c.drawCentredString(nx * mm, (top + 1.2) * mm, sil_geo.label_text(node))
    c.restoreState()


def _draw_reducer_pdf(
    c: Canvas,
    g: ReducerGeometry,
    tf: _PlanTransform,
    col,
    single_line: bool,
    min_d_mm: float,
) -> None:
    """Переход между диаметрами: трапеция (в однолинейном режиме — узкая, с осью по центру)."""
    poly = _reducer_polygon(g, 0.0 if single_line else min_d_mm)
    pts = [tf.to_sheet_mm(px, py) for px, py in poly]
    c.saveState()
    path = _pdf_poly_path(c, pts, True)
    c.setFillColor(colors.white)
    c.drawPath(path, stroke=0, fill=1)
    c.setFillColor(colors.Color(col.red, col.green, col.blue, alpha=0.18))
    c.drawPath(path, stroke=0, fill=1)
    c.setStrokeColor(col)
    c.setLineWidth(0.25 * mm if single_line else WALL_LINE_SHEET_MM * mm)
    c.drawPath(path, stroke=1, fill=0)
    if single_line:
        big_mid, small_mid = _reducer_axis_ends(g)
        a = tf.to_sheet_mm(*big_mid)
        b = tf.to_sheet_mm(*small_mid)
        c.setLineWidth(0.6 * mm)
        c.line(a[0] * mm, a[1] * mm, b[0] * mm, b[1] * mm)
    c.restoreState()


def _draw_fitting_pdf(
    c: Canvas,
    g: FittingGeometry,
    tf: _PlanTransform,
    col,
    single_line: bool,
) -> None:
    """Тройник или крестовина: тонкие поперечные линии стыков на трубах."""
    c.saveState()
    c.setStrokeColor(col)
    c.setLineWidth(FITTING_JOINT_SHEET_MM * mm)
    c.setLineCap(0)
    for p, q in _fitting_joint_lines(g, tf.scale_mm_per_world_mm, single_line):
        p1 = tf.to_sheet_mm(*p)
        p2 = tf.to_sheet_mm(*q)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    c.restoreState()


def _draw_placed_callout_pdf(
    c: Canvas,
    pc: PlacedCallout,
    tf: _PlanTransform,
    font_bold: str,
    size_pt: float = 4.4,
) -> None:
    """Единая сноска по ГОСТ Р 21.101: точка на контуре, линия-выноска и полка с текстом."""
    p0 = tf.to_sheet_mm(*pc.p0)
    p1 = tf.to_sheet_mm(*pc.p1)
    p2 = tf.to_sheet_mm(*pc.p2)
    tx, ty = tf.to_sheet_mm(pc.shelf_left, pc.shelf_y)
    text_w = c.stringWidth(pc.text, font_bold, size_pt) / mm
    cap_h = size_pt * 0.352
    c.saveState()
    c.setFillColor(colors.Color(1.0, 1.0, 1.0, alpha=0.86))
    c.rect((tx + 0.15) * mm, (ty + 0.22) * mm, (text_w + 0.7) * mm, (cap_h + 0.55) * mm, stroke=0, fill=1)
    c.setStrokeColor(colors.black)
    c.setFillColor(colors.black)
    c.setLineWidth(0.18 * mm)
    c.line(p0[0] * mm, p0[1] * mm, p1[0] * mm, p1[1] * mm)
    c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    c.circle(p0[0] * mm, p0[1] * mm, 0.28 * mm, stroke=0, fill=1)
    c.setFont(font_bold, size_pt)
    c.drawString((tx + 0.38) * mm, (ty + 0.42) * mm, pc.text)
    c.restoreState()


def _draw_box_pdf(
    c: Canvas,
    node: NetworkNode,
    tf: _PlanTransform,
    col,
    font_reg: str,
    font_bold: str,
    show_labels: bool = True,
) -> None:
    """Коллектор, ПВУ, приточная установка, зонт, улитка: рамка, внутренние линии, зигзаг, подписи."""
    lay = build_box_layout(node)
    if lay is None:
        return
    scale = tf.scale_mm_per_world_mm
    x0, y0, x1, y1 = lay.rect
    sa = tf.to_sheet_mm(x0, y0)
    sb = tf.to_sheet_mm(x1, y1)
    left = min(sa[0], sb[0])
    bottom = min(sa[1], sb[1])
    width = abs(sb[0] - sa[0])
    height = abs(sb[1] - sa[1])

    c.saveState()
    # Рамка: белая подложка, тонировка, контур
    c.setFillColor(colors.white)
    c.rect(left * mm, bottom * mm, width * mm, height * mm, stroke=0, fill=1)
    c.setFillColor(colors.Color(col.red, col.green, col.blue, alpha=0.18))
    c.rect(left * mm, bottom * mm, width * mm, height * mm, stroke=0, fill=1)
    c.setStrokeColor(col)
    c.setLineWidth(0.28 * mm)
    c.rect(left * mm, bottom * mm, width * mm, height * mm, stroke=1, fill=0)

    # Внутренние линии (потоки, крест теплообменника, внутренняя рамка коллектора)
    c.setLineWidth(0.18 * mm)
    for p, q in lay.lines:
        p1 = tf.to_sheet_mm(*p)
        p2 = tf.to_sheet_mm(*q)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)

    # Вентилятор / патрубок (кружок)
    for (cx, cy), rad in lay.circles:
        sx, sy = tf.to_sheet_mm(cx, cy)
        c.setFillColor(colors.white)
        c.circle(sx * mm, sy * mm, rad * scale * mm, stroke=1, fill=1)

    # Стрелки и треугольник вентилятора
    c.setFillColor(col)
    for poly in lay.polygons:
        pts = [tf.to_sheet_mm(px, py) for px, py in poly]
        c.drawPath(_pdf_poly_path(c, pts, True), stroke=0, fill=1)

    # Зигзаг нагревателя
    c.setLineWidth(0.26 * mm)
    for pl in lay.polylines:
        pts = [tf.to_sheet_mm(px, py) for px, py in pl]
        c.drawPath(_pdf_poly_path(c, pts, False), stroke=1, fill=0)

    # Подписи (если включены)
    if show_labels:
        amp_mm = _box_amp_sheet_mm(node, scale)
        title_base_pt = max(3.8, min(5.4, 3.2 + scale * 150.0))
        port_base_pt = max(3.2, min(4.5, 2.8 + scale * 120.0))
        for idx, lab in enumerate(lay.labels):
            ax, ay = tf.to_sheet_mm(*lab.anchor)
            is_title = idx == 0
            is_heater = lab.align == "center"
            font = font_bold if is_title else font_reg
            size_pt = title_base_pt if is_title else port_base_pt
            if not is_title:
                avail_mm = lab.room_mm * scale
                text_w = c.stringWidth(lab.text, font, size_pt) / mm
                if text_w > avail_mm:
                    size_pt = size_pt * avail_mm / max(text_w, 1e-6)
                    if size_pt < 2.9:
                        continue
            c.setFont(font, size_pt)
            if is_title:
                tw_mm = c.stringWidth(lab.text, font, size_pt) / mm
                cap_h = size_pt * 0.352
                c.setFillColor(colors.Color(1.0, 1.0, 1.0, alpha=0.84))
                c.rect((ax - 0.2) * mm, (ay + 0.45) * mm, (tw_mm + 0.6) * mm, (cap_h + 0.5) * mm, stroke=0, fill=1)
                c.setFillColor(colors.black)
                c.drawString(ax * mm, (ay + 0.65) * mm, lab.text)
            elif is_heater:
                c.setFillColor(colors.black)
                c.drawCentredString(ax * mm, (ay - amp_mm - 1.6) * mm, lab.text)
            elif lab.align == "right":
                c.setFillColor(colors.black)
                c.drawRightString(ax * mm, (ay + 0.45) * mm, lab.text)
            else:
                c.setFillColor(colors.black)
                c.drawString(ax * mm, (ay + 0.45) * mm, lab.text)
    c.restoreState()


def _draw_layout_pdf(c: Canvas, lay: DuctLayout, tf: _PlanTransform, col) -> None:
    """Воздуховод двумя линиями как на экране: заливка, стенки, осевая штрихпунктирная и стрелка потока."""
    c.saveState()
    scale = tf.scale_mm_per_world_mm
    duct_w_sheet = max(MIN_DUCT_SHEET_WIDTH_MM, lay.diameter_mm * scale)
    lw_wall = min(0.24, max(0.13, duct_w_sheet * 0.14))

    fill = colors.Color(col.red, col.green, col.blue, alpha=0.22)
    c.setFillColor(fill)
    for poly in lay.bodies:
        pts = [tf.to_sheet_mm(px, py) for px, py in poly]
        c.drawPath(_pdf_poly_path(c, pts, True), stroke=0, fill=1)
    for arc in lay.arcs:
        ring = arc.outer_pts + list(reversed(arc.inner_pts))
        pts = [tf.to_sheet_mm(px, py) for px, py in ring]
        c.drawPath(_pdf_poly_path(c, pts, True), stroke=0, fill=1)

    c.setStrokeColor(col)
    c.setLineWidth(lw_wall * mm)
    for p, q in lay.walls:
        p1 = tf.to_sheet_mm(*p)
        p2 = tf.to_sheet_mm(*q)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    for pl in lay.polylines:
        pts = [tf.to_sheet_mm(px, py) for px, py in pl]
        c.drawPath(_pdf_poly_path(c, pts, False), stroke=1, fill=0)
    for arc in lay.arcs:
        for line_pts in (arc.outer_pts, arc.inner_pts):
            pts = [tf.to_sheet_mm(px, py) for px, py in line_pts]
            c.drawPath(_pdf_poly_path(c, pts, False), stroke=1, fill=0)

    # Осевая штрихпунктирная линия (как в items.py)
    dark_col = colors.Color(col.red * 0.72, col.green * 0.72, col.blue * 0.72)
    c.saveState()
    c.setStrokeColor(dark_col)
    c.setLineWidth(max(0.08, lw_wall * 0.55) * mm)
    c.setDash([1.5 * mm, 0.65 * mm, 0.3 * mm, 0.65 * mm], 0)
    for p, q in lay.axis_lines:
        p1 = tf.to_sheet_mm(*p)
        p2 = tf.to_sheet_mm(*q)
        c.line(p1[0] * mm, p1[1] * mm, p2[0] * mm, p2[1] * mm)
    for arc in lay.arcs:
        if len(arc.axis_pts) >= 2:
            pts = [tf.to_sheet_mm(px, py) for px, py in arc.axis_pts]
            c.drawPath(_pdf_poly_path(c, pts, False), stroke=1, fill=0)
    c.restoreState()

    # Стрелка направления потока (как в items.py)
    if lay.arrow is not None and len(lay.arrow) >= 3:
        arr_col = colors.Color(col.red * 0.66, col.green * 0.66, col.blue * 0.66)
        c.setFillColor(arr_col)
        pts = [tf.to_sheet_mm(px, py) for px, py in lay.arrow]
        c.drawPath(_pdf_poly_path(c, pts, True), stroke=0, fill=1)
    c.restoreState()


def _draw_plan_vector_pdf(
    c: Canvas,
    project: ProjectData,
    tf: _PlanTransform,
    font_reg: str,
    font_bold: str,
    sil_geo: SilencerGeometry,
    catalog_repo: CatalogRepository | None = None,
    show_callouts: bool = True,
    show_duct_labels: bool = True,
) -> None:
    """Draw underlay, ducts, GOST equipment symbols, and callouts onto PDF canvas."""
    c.saveState()
    scale = tf.scale_mm_per_world_mm

    # 1. Подложка (мягкость 85% как на экране, обрезается по полю чертежа)
    c.saveState()
    clip = c.beginPath()
    clip.rect(tf.box_left_mm * mm, tf.box_bottom_mm * mm, tf.box_w_mm * mm, tf.box_h_mm * mm)
    c.clipPath(clip, stroke=0, fill=0)
    for u in project.underlays:
        soft_img, img_w_world, img_h_world, _cbox = _open_underlay_image_and_bounds(u)
        if soft_img is not None and img_w_world > 0 and img_h_world > 0:
            x0, y_top = tf.to_sheet_mm(0.0, 0.0)
            x1, y_bot = tf.to_sheet_mm(img_w_world, img_h_world)
            try:
                buf = io.BytesIO()
                soft_img.convert("RGB").save(buf, format="PNG")
                buf.seek(0)
                c.drawImage(
                    ImageReader(buf),
                    x0 * mm,
                    y_bot * mm,
                    width=(x1 - x0) * mm,
                    height=(y_top - y_bot) * mm,
                    preserveAspectRatio=False,
                )
            except Exception:
                pass
    c.restoreState()

    systems_by_id = {s.id: s for s in project.systems if s.id is not None}
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}
    terms_by_id = (
        {t.id: t for t in catalog_repo.list_terminals() if t.id is not None}
        if catalog_repo is not None
        else {}
    )
    min_d_mm = MIN_DUCT_SHEET_WIDTH_MM / max(scale, 1e-9)
    layouts = build_duct_layouts(project, sil_geo, min_d_mm)
    incident = _incident_counts(layouts)
    single_line = project.meta.duct_render_mode != DuctRenderMode.DOUBLE_LINE
    red_geos = build_reducer_geometries(project, single_line)
    red_by_node = {g.node_id: g for g in red_geos}
    try:
        fit_geos = build_fitting_geometries(
            project,
            single_line,
            0.0 if single_line else min_d_mm,
        )
    except Exception:
        fit_geos = {}

    duct_font_pt = max(3.3, min(4.9, 2.85 + scale * 165.0))
    duct_cap_h_mm = duct_font_pt * 0.352
    duct_label_obstacles: list[tuple[float, float, float, float]] = []

    # 2. Воздуховоды + подписи сечений
    for lay in layouts:
        seg = lay.segment
        col_hex = _system_color_hex(systems_by_id.get(seg.system_id))
        col = colors.HexColor(col_hex)
        dark_txt_col = colors.HexColor(_darken_hex(col_hex, 0.72))
        if single_line:
            trimmed = _single_line_points(seg, nodes_by_id, sil_geo, red_by_node)
            if trimmed is not None:
                (ax1, ay1), (ax2, ay2) = trimmed
                s1 = tf.to_sheet_mm(ax1, ay1)
                s2 = tf.to_sheet_mm(ax2, ay2)
                c.setStrokeColor(col)
                c.setLineWidth(0.5 * mm)
                c.line(s1[0] * mm, s1[1] * mm, s2[0] * mm, s2[1] * mm)
        else:
            _draw_layout_pdf(c, lay, tf, col)

        if show_duct_labels:
            c.setFont(font_bold, duct_font_pt)
            txt = _pick_segment_label(
                seg,
                lay.label_len_mm * scale,
                lambda t: c.stringWidth(t, font_bold, duct_font_pt) / mm,
            )
            if txt is not None:
                tw_mm = c.stringWidth(txt, font_bold, duct_font_pt) / mm
                mx, my = tf.to_sheet_mm(*lay.label_mid)
                nxn, nyn = lay.label_normal
                ux, uy = lay.axis_dir
                is_vertical = abs(uy) > 0.7
                off_mm = lay.diameter_mm / 2.0 * scale + 0.55
                if is_vertical:
                    side_sign = -1.0 if nxn < 0 else 1.0
                    ax = mx + side_sign * (off_mm + duct_cap_h_mm * 0.45)
                    ay = my
                    c.saveState()
                    c.translate(ax * mm, ay * mm)
                    c.rotate(90.0)
                    c.setFillColor(colors.Color(1.0, 1.0, 1.0, alpha=0.84))
                    c.rect(
                        (-tw_mm / 2.0 - 0.25) * mm,
                        -0.2 * mm,
                        (tw_mm + 0.5) * mm,
                        (duct_cap_h_mm + 0.45) * mm,
                        stroke=0,
                        fill=1,
                    )
                    c.setFillColor(dark_txt_col)
                    c.setFont(font_bold, duct_font_pt)
                    c.drawCentredString(0.0, 0.08 * mm, txt)
                    c.restoreState()
                    w0 = tf.from_sheet_mm(ax - duct_cap_h_mm * 0.7, ay + tw_mm * 0.55)
                    w1 = tf.from_sheet_mm(ax + duct_cap_h_mm * 0.7, ay - tw_mm * 0.55)
                    duct_label_obstacles.append((min(w0[0], w1[0]), min(w0[1], w1[1]), max(w0[0], w1[0]), max(w0[1], w1[1])))
                else:
                    ax = mx + nxn * off_mm
                    ay = my - nyn * off_mm
                    c.saveState()
                    c.setFillColor(colors.Color(1.0, 1.0, 1.0, alpha=0.84))
                    c.rect(
                        (ax - tw_mm / 2.0 - 0.25) * mm,
                        (ay - 0.18) * mm,
                        (tw_mm + 0.5) * mm,
                        (duct_cap_h_mm + 0.45) * mm,
                        stroke=0,
                        fill=1,
                    )
                    c.setFillColor(dark_txt_col)
                    c.setFont(font_bold, duct_font_pt)
                    c.drawCentredString(ax * mm, ay * mm, txt)
                    c.restoreState()
                    w0 = tf.from_sheet_mm(ax - tw_mm * 0.55, ay + duct_cap_h_mm + 0.35)
                    w1 = tf.from_sheet_mm(ax + tw_mm * 0.55, ay - 0.25)
                    duct_label_obstacles.append((min(w0[0], w1[0]), min(w0[1], w1[1]), max(w0[0], w1[0]), max(w0[1], w1[1])))

    # 2б. Переходы между диаметрами (трапеции)
    for g in red_geos:
        rn = nodes_by_id.get(g.node_id)
        rcol = colors.HexColor(
            _system_color_hex(systems_by_id.get(rn.system_id) if rn is not None else None)
        )
        _draw_reducer_pdf(c, g, tf, rcol, single_line, min_d_mm)

    # 3. Узлы (символы ГОСТ в реальном масштабе плана, 1-в-1 как в редакторе items.py)
    show_any_labels = show_callouts or show_duct_labels
    root_ids = find_system_root_ids(project.nodes, project.segments)
    for node in project.nodes:
        if node.node_type in BOX_NODE_TYPES:
            box_col = colors.HexColor(_box_color_hex(node, systems_by_id))
            _draw_box_pdf(c, node, tf, box_col, font_reg, font_bold, show_labels=show_any_labels)
            continue
        col_hex = _system_color_hex(systems_by_id.get(node.system_id))
        col = colors.HexColor(col_hex)
        stroke_col = colors.HexColor(_darken_hex(col_hex, 0.82))
        if node.node_type == NodeType.SILENCER:
            _draw_silencer_pdf(c, node, sil_geo, tf, col, font_bold, show_inline_label=False)
            continue
        if node.node_type == NodeType.DAMPER:
            dg = build_damper_layout(node, project, single_line)
            poly_pts = [tf.to_sheet_mm(px, py) for px, py in dg.body_corners]
            d_span_sheet = max(
                0.6,
                math.hypot(poly_pts[1][0] - poly_pts[2][0], poly_pts[1][1] - poly_pts[2][1]),
            )
            lw_body = min(0.24, max(0.12, d_span_sheet * 0.15))
            lw_blade = min(0.34, max(0.17, d_span_sheet * 0.22))
            path = c.beginPath()
            path.moveTo(poly_pts[0][0] * mm, poly_pts[0][1] * mm)
            for px_s, py_s in poly_pts[1:]:
                path.lineTo(px_s * mm, py_s * mm)
            path.close()
            c.setStrokeColor(stroke_col)
            c.setLineWidth(lw_body * mm)
            c.setFillColor(colors.white)
            c.drawPath(path, stroke=1, fill=1)
            for (ax, ay), (bx, by) in dg.flange_lines + dg.handle_lines:
                sa = tf.to_sheet_mm(ax, ay)
                sb = tf.to_sheet_mm(bx, by)
                c.line(sa[0] * mm, sa[1] * mm, sb[0] * mm, sb[1] * mm)
            c.setLineWidth(lw_blade * mm)
            ba = tf.to_sheet_mm(*dg.blade_line[0])
            bb = tf.to_sheet_mm(*dg.blade_line[1])
            c.line(ba[0] * mm, ba[1] * mm, bb[0] * mm, bb[1] * mm)
            c.setLineWidth(lw_body * mm)
            pcx, pcy = tf.to_sheet_mm(*dg.pivot_center)
            pr_sheet = max(0.18, dg.pivot_radius_mm * scale)
            c.setFillColor(colors.white)
            c.circle(pcx * mm, pcy * mm, pr_sheet * mm, stroke=1, fill=1)
            continue

        nx, ny = tf.to_sheet_mm(node.x_mm, node.y_mm)
        n_inc = incident.get(node.id, 0)
        c.setStrokeColor(stroke_col)
        if node.node_type == NodeType.FAN:
            r = max(0.80, 200.0 * scale)
            c.setLineWidth(min(0.26, max(0.14, r * 0.14)) * mm)
            c.setFillColor(colors.white)
            c.circle(nx * mm, ny * mm, r * mm, stroke=1, fill=1)
            tri = c.beginPath()
            tri.moveTo((nx - r * 0.65) * mm, (ny - r * 0.65) * mm)
            tri.lineTo((nx + r * 0.85) * mm, ny * mm)
            tri.lineTo((nx - r * 0.65) * mm, (ny + r * 0.65) * mm)
            tri.close()
            c.setFillColor(col)
            c.drawPath(tri, stroke=1, fill=1)
        elif node.node_type == NodeType.TERMINAL:
            t_item = terms_by_id.get(node.terminal_catalog_id) if node.terminal_catalog_id is not None else None
            c.setFillColor(colors.white)
            if t_item is not None and t_item.kind == TerminalKind.GRILLE:
                hw = max(0.65, 150.0 * scale)
                hh = max(0.42, 95.0 * scale)
                lw_sym = min(0.24, max(0.12, hh * 0.16))
                c.setLineWidth(lw_sym * mm)
                c.rect((nx - hw) * mm, (ny - hh) * mm, 2 * hw * mm, 2 * hh * mm, stroke=1, fill=1)
                for y_slat in (-hh * 0.45, 0.0, hh * 0.45):
                    c.line((nx - hw * 0.78) * mm, (ny + y_slat) * mm, (nx + hw * 0.78) * mm, (ny + y_slat) * mm)
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    c.circle(nx * mm, ny * mm, (hh * 0.72) * mm, stroke=1, fill=0)
            else:
                r = max(0.60, 140.0 * scale)
                lw_sym = min(0.24, max(0.12, r * 0.13))
                c.setLineWidth(lw_sym * mm)
                c.rect((nx - r) * mm, (ny - r) * mm, 2 * r * mm, 2 * r * mm, stroke=1, fill=1)
                c.line((nx - r) * mm, (ny - r) * mm, (nx + r) * mm, (ny + r) * mm)
                c.line((nx - r) * mm, (ny + r) * mm, (nx + r) * mm, (ny - r) * mm)
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    c.circle(nx * mm, ny * mm, (r * 0.62) * mm, stroke=1, fill=0)
        elif node.node_type == NodeType.REDUCER:
            pass  # переход нарисован трапецией (см. шаг 2б)
        elif node.node_type == NodeType.ELBOW:
            pass  # колено видно на самой трубе
        elif node.node_type in (NodeType.JUNCTION, NodeType.CROSS):
            fg = fit_geos.get(node.id)
            if fg is not None:
                _draw_fitting_pdf(c, fg, tf, col, single_line)
            elif n_inc >= 3:
                r_dot = max(0.25, 50.0 * scale)
                c.setLineWidth(0.15 * mm)
                c.setFillColor(col)
                c.circle(nx * mm, ny * mm, r_dot * mm, stroke=1, fill=1)
        elif n_inc <= 1:
            if is_auto_end_elbow_90(node, n_inc, root_ids):
                r_out = max(0.40, 85.0 * scale)
                r_in = max(0.15, 30.0 * scale)
                c.setLineWidth(min(0.22, max(0.12, r_out * 0.22)) * mm)
                c.setFillColor(colors.white)
                c.circle(nx * mm, ny * mm, r_out * mm, stroke=1, fill=1)
                c.setFillColor(col)
                c.circle(nx * mm, ny * mm, r_in * mm, stroke=0, fill=1)
            else:
                r_dot = max(0.22, 50.0 * scale)
                c.setLineWidth(0.14 * mm)
                c.setFillColor(col)
                c.circle(nx * mm, ny * mm, r_dot * mm, stroke=1, fill=1)

    # 4. Выносные сноски по ГОСТ с обходом оборудования И подписей труб
    if show_callouts and scale > 1e-6:
        callout_pt = max(3.5, min(4.7, 3.0 + scale * 150.0))
        specs = build_callout_specs(project, catalog_repo, sil_geo)
        leader_sheet_mm = max(3.4, min(4.6, 2.9 + scale * 140.0))
        row_h_sheet_mm = callout_pt * 0.352 + 1.05
        leader_world = leader_sheet_mm / scale
        row_h_world = row_h_sheet_mm / scale
        obstacles = box_obstacle_rects(project, header_pad_mm=3.8 / scale) + duct_label_obstacles
        placed = place_callouts(
            specs,
            leader_world,
            lambda t: (c.stringWidth(t, font_bold, callout_pt) / mm + 0.85) / scale,
            row_h_world,
            obstacles,
        )
        for pc in placed:
            _draw_placed_callout_pdf(c, pc, tf, font_bold, callout_pt)
    c.restoreState()


def export_project_to_pdf(
    project: ProjectData,
    output_pdf_path: str | Path,
    catalog_repo: CatalogRepository | None = None,
    show_callouts: bool = True,
    show_duct_labels: bool | None = None,
) -> Path:
    """Generate vector GOST PDF drawing (1 or 2 sheets depending on table size and scale)."""
    out_path = Path(output_pdf_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if show_duct_labels is None:
        show_duct_labels = True

    font_reg, font_bold = register_cyrillic_fonts()
    geom = get_sheet_frame_geometry(project.meta.sheet_format)
    explication = build_room_explication(project)
    spec_rows = build_equipment_specification(project, catalog_repo)
    sys_schedule = build_systems_schedule(project, catalog_repo=catalog_repo)
    sil_geo = build_silencer_geometry(project, catalog_repo)

    # Right column above title block (185 mm wide) holds tables on Sheet 1
    right_col_w = STAMP_WIDTH_MM
    available_table_h_mm = geom.frame_height_mm - STAMP_HEIGHT_MM - 16.0
    row_h = 5.2
    has_tables = bool(sys_schedule or explication or spec_rows)
    needed_h = (len(sys_schedule) + len(explication) + len(spec_rows) + 6) * row_h + 18.0
    overflow_to_sheet2 = _should_overflow_tables_to_sheet2(
        project, geom, sil_geo, needed_h, available_table_h_mm, has_tables
    )
    total_sheets = 2 if overflow_to_sheet2 else 1

    c = Canvas(str(out_path), pagesize=(geom.sheet_w_mm * mm, geom.sheet_h_mm * mm))
    c.setTitle(project.meta.project_name or "Проект вентиляции")

    # --- Sheet 1: Plan + GOST Frame + Stamp (+ Tables if they fit without crushing scale) ---
    draw_gost_frame_and_stamp_pdf(
        c,
        project.meta,
        geom,
        font_reg,
        font_bold,
        sheet_number=1,
        total_sheets=total_sheets,
        sheet_title="План систем вентиляции",
    )

    reserve_right = right_col_w + 4.0 if (has_tables and not overflow_to_sheet2) else 0.0
    tf = _build_plan_transform(project, geom, reserve_right_col_mm=reserve_right, sil_geo=sil_geo)
    _draw_plan_vector_pdf(
        c,
        project,
        tf,
        font_reg,
        font_bold,
        sil_geo,
        catalog_repo,
        show_callouts=show_callouts,
        show_duct_labels=show_duct_labels,
    )

    if not overflow_to_sheet2:
        table_x = geom.stamp_left_mm
        cur_y = geom.frame_top_mm - 6.0

        sys_rows_str = [
            [
                r.system_code,
                r.unit_or_fan_name,
                f"{r.flow_m3h:.0f}",
                f"{r.pressure_pa:.0f}",
                f"{r.heater_power_kw:.2f}" if r.heater_power_kw > 0 else "—",
            ]
            for r in sys_schedule
        ]
        if sys_rows_str:
            cur_y = _draw_pdf_table(
                c,
                table_x,
                cur_y,
                [18.0, 89.0, 26.0, 26.0, 26.0],
                ["Сист.", "Оборудование", "L, м³/ч", "ΔP, Па", "Qт, кВт"],
                sys_rows_str,
                "Характеристика систем (ГОСТ 21.602-2016)",
                font_reg,
                font_bold,
                row_h_mm=row_h,
            )
            cur_y -= 9.0

        exp_rows_str = [
            [r.number, r.name, f"{r.area_m2:.1f}", f"{r.volume_m3:.0f}", f"{r.supply_m3h:.0f}", f"{r.exhaust_m3h:.0f}"]
            for r in explication
        ]
        if exp_rows_str:
            cur_y = _draw_pdf_table(
                c,
                table_x,
                cur_y,
                [14.0, 75.0, 20.0, 22.0, 27.0, 27.0],
                ["№", "Помещение", "S, м²", "V, м³", "П, м³/ч", "В, м³/ч"],
                exp_rows_str,
                "Экспликация помещений (СП 60.13330)",
                font_reg,
                font_bold,
                row_h_mm=row_h,
            )
            cur_y -= 9.0

        spec_rows_str = [
            [s.pos, s.name, s.model, s.manufacturer, s.unit, f"{s.qty:g}"]
            for s in spec_rows
        ]
        if spec_rows_str:
            _draw_pdf_table(
                c,
                table_x,
                cur_y,
                [12.0, 72.0, 38.0, 32.0, 14.0, 17.0],
                ["Поз", "Наименование", "Марка", "Завод", "Ед.", "Кол."],
                spec_rows_str,
                "Спецификация оборудования и материалов",
                font_reg,
                font_bold,
                row_h_mm=row_h,
            )
    else:
        c.setFont(font_reg, 7.5)
        c.drawString(
            (geom.frame_left_mm + 5.0) * mm,
            (geom.frame_bottom_mm + 4.0) * mm,
            "Экспликация помещений и спецификация оборудования приведены на Листе 2.",
        )
    c.showPage()

    # --- Sheet 2 (overflow tables if needed) ---
    if overflow_to_sheet2:
        draw_gost_frame_and_stamp_pdf(
            c,
            project.meta,
            geom,
            font_reg,
            font_bold,
            sheet_number=2,
            total_sheets=2,
            sheet_title="Экспликация и спецификация",
        )
        cur_y = geom.frame_top_mm - 8.0
        left_x = geom.frame_left_mm + 6.0

        sys_rows_str = [
            [
                r.system_code,
                r.served_rooms,
                r.unit_or_fan_name,
                f"{r.flow_m3h:.0f}",
                f"{r.pressure_pa:.0f}",
                f"{r.heater_power_kw:.2f}" if r.heater_power_kw > 0 else "—",
                f"{r.recovered_heat_kw:.2f}" if r.recovered_heat_kw > 0 else "—",
            ]
            for r in sys_schedule
        ]
        if sys_rows_str:
            cur_y = _draw_pdf_table(
                c,
                left_x,
                cur_y,
                [20.0, 64.0, 86.0, 28.0, 26.0, 26.0, 24.0],
                ["Сист.", "Помещения", "Оборудование", "L, м³/ч", "ΔP, Па", "Qкал, кВт", "Qрек, кВт"],
                sys_rows_str,
                "Характеристика отопительно-вентиляционных систем (ГОСТ 21.602-2016)",
                font_reg,
                font_bold,
                row_h_mm=6.0,
            )
            cur_y -= 12.0

        exp_rows_str = [
            [r.number, r.name, f"{r.area_m2:.1f}", f"{r.volume_m3:.0f}", f"{r.supply_m3h:.0f}", f"{r.exhaust_m3h:.0f}"]
            for r in explication
        ]
        if exp_rows_str:
            cur_y = _draw_pdf_table(
                c,
                left_x,
                cur_y,
                [18.0, 120.0, 28.0, 32.0, 38.0, 38.0],
                ["№", "Помещение", "S, м²", "V, м³", "Приток, м³/ч", "Вытяжка, м³/ч"],
                exp_rows_str,
                "Экспликация помещений (СП 60.13330.2020)",
                font_reg,
                font_bold,
                row_h_mm=6.0,
            )
            cur_y -= 12.0

        spec_rows_str = [
            [s.pos, s.name, s.model, s.manufacturer, s.unit, f"{s.qty:g}"]
            for s in spec_rows
        ]
        if spec_rows_str:
            _draw_pdf_table(
                c,
                left_x,
                cur_y,
                [16.0, 130.0, 62.0, 52.0, 20.0, 24.0],
                ["Поз.", "Наименование и техн. характеристика", "Тип / Марка", "Изготовитель", "Ед. изм.", "Кол-во"],
                spec_rows_str,
                "Спецификация оборудования, изделий и материалов (ГОСТ 21.110)",
                font_reg,
                font_bold,
                row_h_mm=6.0,
            )
        c.showPage()

    c.save()
    return out_path


def _draw_dash_dot_polyline_png(
    draw: ImageDraw.ImageDraw,
    pts_px: list[tuple[float, float]],
    col_hex: str,
    width_px: int,
    px_per_mm: float,
) -> None:
    """Нарисовать осевую штрихпунктирную линию на PNG (совпадает с items.py и PDF)."""
    if len(pts_px) < 2:
        return
    pattern = [max(3.0, 1.5 * px_per_mm), max(2.0, 0.65 * px_per_mm), max(1.2, 0.3 * px_per_mm), max(2.0, 0.65 * px_per_mm)]
    pat_idx = 0
    rem = pattern[0]
    on = True
    for i in range(len(pts_px) - 1):
        x0, y0 = pts_px[i]
        x1, y1 = pts_px[i + 1]
        seg_len = math.hypot(x1 - x0, y1 - y0)
        if seg_len < 1e-6:
            continue
        ux, uy = (x1 - x0) / seg_len, (y1 - y0) / seg_len
        pos = 0.0
        while pos < seg_len - 1e-6:
            step = min(rem, seg_len - pos)
            if on and step > 0.25:
                draw.line(
                    [(x0 + ux * pos, y0 + uy * pos), (x0 + ux * (pos + step), y0 + uy * (pos + step))],
                    fill=col_hex,
                    width=width_px,
                )
            pos += step
            rem -= step
            if rem <= 1e-6:
                pat_idx = (pat_idx + 1) % len(pattern)
                rem = pattern[pat_idx]
                on = (pat_idx % 2) == 0


def export_project_to_png(
    project: ProjectData,
    output_png_path: str | Path,
    catalog_repo: CatalogRepository | None = None,
    dpi: int = 300,
    show_callouts: bool = True,
    show_duct_labels: bool | None = None,
) -> Path:
    """Render project sheet to a high-resolution PNG image matching editor & vector PDF."""
    out_path = Path(output_png_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if show_duct_labels is None:
        show_duct_labels = True

    base_geom = get_sheet_frame_geometry(project.meta.sheet_format)
    explication = build_room_explication(project)
    spec_rows = build_equipment_specification(project, catalog_repo)
    sys_schedule = build_systems_schedule(project, catalog_repo=catalog_repo)
    sil_geo = build_silencer_geometry(project, catalog_repo)

    has_tables = bool(sys_schedule or explication or spec_rows)
    available_table_h_mm = base_geom.frame_height_mm - STAMP_HEIGHT_MM - 16.0
    needed_h = (len(sys_schedule) + len(explication) + len(spec_rows) + 6) * 5.2 + 18.0
    widen_for_tables = _should_overflow_tables_to_sheet2(
        project, base_geom, sil_geo, needed_h, available_table_h_mm, has_tables
    )
    if widen_for_tables:
        extra_w = STAMP_WIDTH_MM + 8.0
        geom = SheetFrameGeometry(
            sheet_w_mm=base_geom.sheet_w_mm + extra_w,
            sheet_h_mm=base_geom.sheet_h_mm,
            frame_left_mm=base_geom.frame_left_mm,
            frame_bottom_mm=base_geom.frame_bottom_mm,
            frame_right_mm=base_geom.frame_right_mm + extra_w,
            frame_top_mm=base_geom.frame_top_mm,
            stamp_left_mm=base_geom.stamp_left_mm + extra_w,
            stamp_bottom_mm=base_geom.stamp_bottom_mm,
        )
    else:
        geom = base_geom

    px_per_mm = dpi / 25.4
    img_w = int(round(geom.sheet_w_mm * px_per_mm))
    img_h = int(round(geom.sheet_h_mm * px_per_mm))

    img = Image.new("RGB", (img_w, img_h), "#FFFFFF")
    draw = ImageDraw.Draw(img, "RGBA")

    def mm_to_px_xy(x_mm: float, y_mm: float) -> tuple[float, float]:
        """Convert sheet mm (origin bottom-left, Y-up) to image pixels (origin top-left, Y-down)."""
        return (x_mm * px_per_mm, (geom.sheet_h_mm - y_mm) * px_per_mm)

    # 1. GOST Frame
    fl, ft = mm_to_px_xy(geom.frame_left_mm, geom.frame_top_mm)
    fr, fb = mm_to_px_xy(geom.frame_right_mm, geom.frame_bottom_mm)
    draw.rectangle([fl, ft, fr, fb], outline="#000000", width=max(2, int(0.6 * px_per_mm)))

    # 2. Plan & underlay
    reserve_right = (STAMP_WIDTH_MM + 4.0) if has_tables else 0.0
    tf = _build_plan_transform(
        project,
        geom,
        reserve_right_col_mm=reserve_right,
        sil_geo=sil_geo,
    )
    scale = tf.scale_mm_per_world_mm

    duct_font_mm = max(1.18, min(1.75, 1.02 + scale * 58.0))
    callout_font_mm = max(1.22, min(1.68, 1.06 + scale * 52.0))
    font_reg = get_pil_font(max(9, int(round(1.95 * px_per_mm))), bold=False)
    font_bold = get_pil_font(max(10, int(round(2.05 * px_per_mm))), bold=True)
    font_duct = get_pil_font(max(8, int(round(duct_font_mm * px_per_mm))), bold=True)
    font_tbl = get_pil_font(max(8, int(round(1.80 * px_per_mm))), bold=False)
    font_tbl_hdr = get_pil_font(max(9, int(round(1.92 * px_per_mm))), bold=True)
    font_title = get_pil_font(max(12, int(round(3.1 * px_per_mm))), bold=True)
    font_callout = get_pil_font(max(8, int(round(callout_font_mm * px_per_mm))), bold=True)

    def to_px(wx: float, wy: float) -> tuple[float, float]:
        return mm_to_px_xy(*tf.to_sheet_mm(wx, wy))

    # Подложка (мягкость 85% как в редакторе PlanScene)
    bw_x0, bw_y0 = tf.from_sheet_mm(tf.box_left_mm, tf.box_bottom_mm + tf.box_h_mm)
    bw_x1, bw_y1 = tf.from_sheet_mm(tf.box_left_mm + tf.box_w_mm, tf.box_bottom_mm)
    for u in project.underlays:
        soft_img, img_w_world, img_h_world, _cbox = _open_underlay_image_and_bounds(u)
        if soft_img is not None and img_w_world > 0 and img_h_world > 0:
            try:
                ix0 = max(bw_x0, 0.0)
                iy0 = max(bw_y0, 0.0)
                ix1 = min(bw_x1, img_w_world)
                iy1 = min(bw_y1, img_h_world)
                if ix1 - ix0 < 1.0 or iy1 - iy0 < 1.0:
                    continue
                kx = soft_img.width / img_w_world
                ky = soft_img.height / img_h_world
                crop = soft_img.crop(
                    (
                        int(ix0 * kx),
                        int(iy0 * ky),
                        max(int(ix0 * kx) + 1, int(round(ix1 * kx))),
                        max(int(iy0 * ky) + 1, int(round(iy1 * ky))),
                    )
                )
                px0, py0 = to_px(ix0, iy0)
                px1, py1 = to_px(ix1, iy1)
                tw, th = max(1, int(round(px1 - px0))), max(1, int(round(py1 - py0)))
                resized = crop.resize((tw, th), Image.Resampling.LANCZOS)
                img.paste(resized, (int(round(px0)), int(round(py0))), resized)
            except Exception:
                pass

    systems_by_id = {s.id: s for s in project.systems if s.id is not None}
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}
    terms_by_id = (
        {t.id: t for t in catalog_repo.list_terminals() if t.id is not None}
        if catalog_repo is not None
        else {}
    )
    show_any_labels = show_callouts or show_duct_labels

    def draw_silencer_png(node: NetworkNode, col_hex: str) -> None:
        r_int, g_int, b_int = _hex_to_rgb(col_hex)
        pts = [to_px(px, py) for px, py in sil_geo.corners(node)]
        draw.polygon(pts, fill=(255, 255, 255, 255))
        draw.polygon(pts, fill=(r_int, g_int, b_int, 35))
        w_main = max(1, int(round(0.26 * px_per_mm)))
        draw.line(pts + [pts[0]], fill=col_hex, width=w_main)
        w_thin = max(1, int(round(0.16 * px_per_mm)))
        for (ax, ay), (bx, by) in sil_geo.flange_lines(node):
            draw.line([to_px(ax, ay), to_px(bx, by)], fill=col_hex, width=w_main)
        for (ax, ay), (bx, by) in sil_geo.baffle_lines(node):
            draw.line([to_px(ax, ay), to_px(bx, by)], fill=col_hex, width=w_thin)

    def draw_box_png(node: NetworkNode, col_hex: str) -> None:
        lay = build_box_layout(node)
        if lay is None:
            return
        r_int, g_int, b_int = _hex_to_rgb(col_hex)
        x0, y0, x1, y1 = lay.rect
        pa = to_px(x0, y0)
        pb = to_px(x1, y1)
        rect = [min(pa[0], pb[0]), min(pa[1], pb[1]), max(pa[0], pb[0]), max(pa[1], pb[1])]
        w_main = max(1, int(round(0.28 * px_per_mm)))
        w_thin = max(1, int(round(0.18 * px_per_mm)))
        draw.rectangle(rect, fill=(255, 255, 255, 255))
        draw.rectangle(rect, fill=(r_int, g_int, b_int, 45))
        draw.rectangle(rect, outline=col_hex, width=w_main)
        for p, q in lay.lines:
            draw.line([to_px(*p), to_px(*q)], fill=col_hex, width=w_thin)
        for (ccx, ccy), rad in lay.circles:
            ex, ey = to_px(ccx, ccy)
            rr = rad * scale * px_per_mm
            draw.ellipse([ex - rr, ey - rr, ex + rr, ey + rr], fill="#FFFFFF", outline=col_hex, width=w_thin)
        for poly in lay.polygons:
            draw.polygon([to_px(*p) for p in poly], fill=col_hex)
        for pl in lay.polylines:
            draw.line([to_px(*p) for p in pl], fill=col_hex, width=w_main, joint="curve")

        if show_any_labels:
            amp_px = _box_amp_sheet_mm(node, scale) * px_per_mm
            title_px = max(9, int(round(max(1.35, min(1.9, 1.15 + scale * 52.0)) * px_per_mm)))
            port_base_px = max(8, int(round(max(1.15, min(1.6, 1.0 + scale * 42.0)) * px_per_mm)))
            box_title_font = get_pil_font(title_px, bold=True)
            port_font = get_pil_font(port_base_px, bold=False)
            for idx, lab in enumerate(lay.labels):
                ax, ay = to_px(*lab.anchor)
                is_title = idx == 0
                is_heater = lab.align == "center"
                font = box_title_font if is_title else port_font
                if not is_title:
                    avail_px = lab.room_mm * scale * px_per_mm
                    bb0 = draw.textbbox((0, 0), lab.text, font=font)
                    tw0 = bb0[2] - bb0[0]
                    if tw0 > avail_px:
                        new_px = int(port_base_px * avail_px / max(tw0, 1))
                        if new_px < max(7, int(1.0 * px_per_mm)):
                            continue
                        font = get_pil_font(new_px, bold=False)
                bb = draw.textbbox((0, 0), lab.text, font=font)
                tw, th = bb[2] - bb[0], bb[3] - bb[1]
                if is_title:
                    tx, ty = ax, ay - th - 0.55 * px_per_mm
                    draw.rectangle([tx - 2, ty - 1, tx + tw + 2, ty + th + 3], fill=(255, 255, 255, 220))
                elif is_heater:
                    tx, ty = ax - tw / 2.0, ay + amp_px + 0.45 * px_per_mm
                elif lab.align == "right":
                    tx, ty = ax - tw, ay - th - 0.35 * px_per_mm
                else:
                    tx, ty = ax, ay - th - 0.35 * px_per_mm
                draw.text((tx, ty - bb[1]), lab.text, fill="#000000", font=font)

    def draw_layout_png(lay: DuctLayout, col_hex: str) -> None:
        r_int, g_int, b_int = _hex_to_rgb(col_hex)
        fill = (r_int, g_int, b_int, 55)
        duct_w_sheet = max(MIN_DUCT_SHEET_WIDTH_MM, lay.diameter_mm * scale)
        w_px = max(1, int(round(min(0.24, max(0.13, duct_w_sheet * 0.15)) * px_per_mm)))
        for poly in lay.bodies:
            draw.polygon([to_px(px, py) for px, py in poly], fill=fill)
        for arc in lay.arcs:
            ring = arc.outer_pts + list(reversed(arc.inner_pts))
            draw.polygon([to_px(px, py) for px, py in ring], fill=fill)
        for p, q in lay.walls:
            draw.line([to_px(*p), to_px(*q)], fill=col_hex, width=w_px)
        for pl in lay.polylines:
            draw.line([to_px(px, py) for px, py in pl], fill=col_hex, width=w_px, joint="curve")
        for arc in lay.arcs:
            for line_pts in (arc.outer_pts, arc.inner_pts):
                draw.line([to_px(px, py) for px, py in line_pts], fill=col_hex, width=w_px, joint="curve")

        # Осевая штрихпунктирная линия (как в items.py)
        axis_hex = _darken_hex(col_hex, 0.75)
        w_axis = max(1, int(round(0.10 * px_per_mm)))
        for p, q in lay.axis_lines:
            _draw_dash_dot_polyline_png(draw, [to_px(*p), to_px(*q)], axis_hex, w_axis, px_per_mm)
        for arc in lay.arcs:
            if len(arc.axis_pts) >= 2:
                _draw_dash_dot_polyline_png(
                    draw,
                    [to_px(px, py) for px, py in arc.axis_pts],
                    axis_hex,
                    w_axis,
                    px_per_mm,
                )

        # Стрелка направления потока (как в items.py)
        if lay.arrow is not None and len(lay.arrow) >= 3:
            ar_r, ar_g, ar_b = _hex_to_rgb(_darken_hex(col_hex, 0.66))
            draw.polygon([to_px(px, py) for px, py in lay.arrow], fill=(ar_r, ar_g, ar_b, 235))

    def draw_reducer_png(g: ReducerGeometry, col_hex: str, single_line: bool, min_d_mm: float) -> None:
        r_int, g_int, b_int = _hex_to_rgb(col_hex)
        poly = _reducer_polygon(g, 0.0 if single_line else min_d_mm)
        pts = [to_px(px, py) for px, py in poly]
        draw.polygon(pts, fill=(255, 255, 255, 255))
        draw.polygon(pts, fill=(r_int, g_int, b_int, 55))
        w_line = max(1, int(round((0.22 if single_line else 0.18) * px_per_mm)))
        draw.line(pts + [pts[0]], fill=col_hex, width=w_line, joint="curve")
        if single_line:
            big_mid, small_mid = _reducer_axis_ends(g)
            draw.line(
                [to_px(*big_mid), to_px(*small_mid)],
                fill=col_hex,
                width=max(2, int(round(0.5 * px_per_mm))),
            )

    def draw_fitting_png(g: FittingGeometry, col_hex: str, single_line: bool) -> None:
        w_joint = max(1, int(round(FITTING_JOINT_SHEET_MM * px_per_mm)))
        for p, q in _fitting_joint_lines(g, scale, single_line):
            draw.line([to_px(*p), to_px(*q)], fill=col_hex, width=w_joint)

    def draw_placed_callout_png(pc: PlacedCallout) -> None:
        bb = draw.textbbox((0, 0), pc.text, font=font_callout)
        tw_px = bb[2] - bb[0]
        th_px = bb[3] - bb[1]
        p0 = to_px(*pc.p0)
        p1 = to_px(*pc.p1)
        p2 = to_px(*pc.p2)
        sx, sy = to_px(pc.shelf_left, pc.shelf_y)
        tx = sx + 0.38 * px_per_mm
        ty = sy - th_px - 0.42 * px_per_mm
        draw.rectangle(
            [tx - 2, ty - 1, tx + tw_px + 3, sy - 1],
            fill=(255, 255, 255, 220),
        )
        w_thin = max(1, int(round(0.18 * px_per_mm)))
        draw.line([p0, p1, p2], fill="#000000", width=w_thin)
        rr = max(1.6, 0.28 * px_per_mm)
        draw.ellipse([p0[0] - rr, p0[1] - rr, p0[0] + rr, p0[1] + rr], fill="#000000")
        draw.text((tx, ty - bb[1]), pc.text, fill="#000000", font=font_callout)

    min_d_mm = MIN_DUCT_SHEET_WIDTH_MM / max(scale, 1e-9)
    layouts = build_duct_layouts(project, sil_geo, min_d_mm)
    incident = _incident_counts(layouts)
    single_line = project.meta.duct_render_mode != DuctRenderMode.DOUBLE_LINE
    red_geos = build_reducer_geometries(project, single_line)
    red_by_node = {g.node_id: g for g in red_geos}
    try:
        fit_geos = build_fitting_geometries(
            project,
            single_line,
            0.0 if single_line else min_d_mm,
        )
    except Exception:
        fit_geos = {}

    duct_label_obstacles: list[tuple[float, float, float, float]] = []

    for lay in layouts:
        seg = lay.segment
        col_hex = _system_color_hex(systems_by_id.get(seg.system_id))
        dark_col_hex = _darken_hex(col_hex, 0.72)
        if single_line:
            trimmed = _single_line_points(seg, nodes_by_id, sil_geo, red_by_node)
            if trimmed is not None:
                (ax1, ay1), (ax2, ay2) = trimmed
                draw.line(
                    [to_px(ax1, ay1), to_px(ax2, ay2)],
                    fill=col_hex,
                    width=max(2, int(round(0.5 * px_per_mm))),
                )
        else:
            draw_layout_png(lay, col_hex)

        if show_duct_labels:
            def text_w_mm(t: str) -> float:
                bb = draw.textbbox((0, 0), t, font=font_duct)
                return (bb[2] - bb[0]) / px_per_mm

            lbl = _pick_segment_label(
                seg,
                lay.label_len_mm * scale,
                text_w_mm,
            )
            if lbl is not None:
                mx, my = to_px(*lay.label_mid)
                nxn, nyn = lay.label_normal
                _ux, uy = lay.axis_dir
                is_vertical = abs(uy) > 0.7
                bbox = draw.textbbox((0, 0), lbl, font=font_duct)
                tw, th = max(1, bbox[2] - bbox[0]), max(1, bbox[3] - bbox[1])
                off_px = (lay.diameter_mm / 2.0 * scale + 0.55) * px_per_mm
                if is_vertical:
                    side_sign = -1.0 if nxn < 0 else 1.0
                    ax = mx + side_sign * (off_px + th * 0.55)
                    ay = my
                    patch = Image.new("RGBA", (int(tw + 6), int(th + 4)), (255, 255, 255, 218))
                    pdraw = ImageDraw.Draw(patch)
                    pdraw.text((3, 2 - bbox[1]), lbl, fill=dark_col_hex, font=font_duct)
                    rot = patch.rotate(90, expand=True)
                    px_left = int(round(ax - rot.width / 2.0))
                    py_top = int(round(ay - rot.height / 2.0))
                    img.paste(rot, (px_left, py_top), rot)
                    sx0, sy0 = px_left / px_per_mm, geom.sheet_h_mm - py_top / px_per_mm
                    sx1, sy1 = (px_left + rot.width) / px_per_mm, geom.sheet_h_mm - (py_top + rot.height) / px_per_mm
                    w0, w1 = tf.from_sheet_mm(sx0, sy0), tf.from_sheet_mm(sx1, sy1)
                    duct_label_obstacles.append((min(w0[0], w1[0]), min(w0[1], w1[1]), max(w0[0], w1[0]), max(w0[1], w1[1])))
                else:
                    ax = mx + nxn * off_px
                    ay = my + nyn * off_px
                    tx, ty = ax - tw / 2.0, ay - th - 1.0
                    draw.rectangle([tx - 2, ty - 1, tx + tw + 2, ty + th + 2], fill=(255, 255, 255, 218))
                    draw.text((tx, ty - bbox[1]), lbl, fill=dark_col_hex, font=font_duct)
                    sx0, sy0 = (tx - 2) / px_per_mm, geom.sheet_h_mm - (ty - 1) / px_per_mm
                    sx1, sy1 = (tx + tw + 2) / px_per_mm, geom.sheet_h_mm - (ty + th + 2) / px_per_mm
                    w0, w1 = tf.from_sheet_mm(sx0, sy0), tf.from_sheet_mm(sx1, sy1)
                    duct_label_obstacles.append((min(w0[0], w1[0]), min(w0[1], w1[1]), max(w0[0], w1[0]), max(w0[1], w1[1])))

    # Переходы между диаметрами (трапеции)
    for g in red_geos:
        rn = nodes_by_id.get(g.node_id)
        rcol_hex = _system_color_hex(systems_by_id.get(rn.system_id) if rn is not None else None)
        draw_reducer_png(g, rcol_hex, single_line, min_d_mm)

    root_ids = find_system_root_ids(project.nodes, project.segments)
    for node in project.nodes:
        if node.node_type in BOX_NODE_TYPES:
            draw_box_png(node, _box_color_hex(node, systems_by_id))
            continue
        col_hex = _system_color_hex(systems_by_id.get(node.system_id))
        stroke_hex = _darken_hex(col_hex, 0.82)
        if node.node_type == NodeType.SILENCER:
            draw_silencer_png(node, col_hex)
            continue
        if node.node_type == NodeType.DAMPER:
            dg = build_damper_layout(node, project, single_line)
            pts_px = [to_px(px, py) for px, py in dg.body_corners]
            d_span_px = max(4.0, math.hypot(pts_px[1][0] - pts_px[2][0], pts_px[1][1] - pts_px[2][1]))
            w_body = max(1, int(round(min(0.24 * px_per_mm, d_span_px * 0.15))))
            w_blade = max(1, int(round(min(0.34 * px_per_mm, d_span_px * 0.22))))
            draw.polygon(pts_px, fill="#FFFFFF", outline=stroke_hex, width=w_body)
            for (ax, ay), (bx, by) in dg.flange_lines + dg.handle_lines:
                draw.line([to_px(ax, ay), to_px(bx, by)], fill=stroke_hex, width=w_body)
            draw.line([to_px(*dg.blade_line[0]), to_px(*dg.blade_line[1])], fill=stroke_hex, width=w_blade)
            pcx, pcy = to_px(*dg.pivot_center)
            pr_px = max(1.6, max(0.18, dg.pivot_radius_mm * scale) * px_per_mm)
            draw.ellipse([pcx - pr_px, pcy - pr_px, pcx + pr_px, pcy + pr_px], fill="#FFFFFF", outline=stroke_hex, width=w_body)
            continue

        nx, ny = to_px(node.x_mm, node.y_mm)
        n_inc = incident.get(node.id, 0)
        if node.node_type == NodeType.FAN:
            r = max(0.80, 200.0 * scale) * px_per_mm
            w_sym = max(1, int(round(min(0.24 * px_per_mm, r * 0.14))))
            draw.ellipse([nx - r, ny - r, nx + r, ny + r], fill="#FFFFFF", outline=stroke_hex, width=w_sym)
            draw.polygon(
                [(nx - r * 0.65, ny - r * 0.65), (nx + r * 0.85, ny), (nx - r * 0.65, ny + r * 0.65)],
                fill=col_hex,
            )
        elif node.node_type == NodeType.TERMINAL:
            t_item = terms_by_id.get(node.terminal_catalog_id) if node.terminal_catalog_id is not None else None
            if t_item is not None and t_item.kind == TerminalKind.GRILLE:
                hw = max(0.65, 150.0 * scale) * px_per_mm
                hh = max(0.42, 95.0 * scale) * px_per_mm
                w_sym = max(1, int(round(min(0.22 * px_per_mm, hh * 0.16))))
                draw.rectangle([nx - hw, ny - hh, nx + hw, ny + hh], fill="#FFFFFF", outline=stroke_hex, width=w_sym)
                for y_slat in (-hh * 0.45, 0.0, hh * 0.45):
                    draw.line([(nx - hw * 0.78, ny + y_slat), (nx + hw * 0.78, ny + y_slat)], fill=stroke_hex, width=w_sym)
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    ri = hh * 0.72
                    draw.ellipse([nx - ri, ny - ri, nx + ri, ny + ri], outline=stroke_hex, width=w_sym)
            else:
                r = max(0.60, 140.0 * scale) * px_per_mm
                w_sym = max(1, int(round(min(0.22 * px_per_mm, r * 0.13))))
                draw.rectangle([nx - r, ny - r, nx + r, ny + r], fill="#FFFFFF", outline=stroke_hex, width=w_sym)
                draw.line([(nx - r, ny - r), (nx + r, ny + r)], fill=stroke_hex, width=w_sym)
                draw.line([(nx - r, ny + r), (nx + r, ny - r)], fill=stroke_hex, width=w_sym)
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    ri = r * 0.62
                    draw.ellipse([nx - ri, ny - ri, nx + ri, ny + ri], outline=stroke_hex, width=w_sym)
        elif node.node_type == NodeType.REDUCER:
            pass  # переход нарисован трапецией
        elif node.node_type == NodeType.ELBOW:
            pass  # колено видно на самой трубе
        elif node.node_type in (NodeType.JUNCTION, NodeType.CROSS):
            fg = fit_geos.get(node.id)
            if fg is not None:
                draw_fitting_png(fg, col_hex, single_line)
            elif n_inc >= 3:
                r = max(0.25, 50.0 * scale) * px_per_mm
                draw.ellipse([nx - r, ny - r, nx + r, ny + r], fill=col_hex)
        elif n_inc <= 1:
            if is_auto_end_elbow_90(node, n_inc, root_ids):
                r_out = max(0.40, 85.0 * scale) * px_per_mm
                r_in = max(0.15, 30.0 * scale) * px_per_mm
                w_sym = max(1, int(round(min(0.20 * px_per_mm, r_out * 0.22))))
                draw.ellipse([nx - r_out, ny - r_out, nx + r_out, ny + r_out], fill="#FFFFFF", outline=stroke_hex, width=w_sym)
                draw.ellipse([nx - r_in, ny - r_in, nx + r_in, ny + r_in], fill=col_hex)
            else:
                r = max(0.22, 50.0 * scale) * px_per_mm
                draw.ellipse([nx - r, ny - r, nx + r, ny + r], fill=col_hex)

    # Выносные сноски по ГОСТ с обходом оборудования И подписей труб
    if show_callouts and scale > 1e-6:
        specs = build_callout_specs(project, catalog_repo, sil_geo)
        leader_sheet_mm = max(3.4, min(4.6, 2.9 + scale * 140.0))
        bb_ref = draw.textbbox((0, 0), "АБ1", font=font_callout)
        row_h_sheet_mm = (bb_ref[3] - bb_ref[1]) / px_per_mm + 0.95
        leader_world = leader_sheet_mm / scale
        row_h_world = row_h_sheet_mm / scale
        obstacles = box_obstacle_rects(project, header_pad_mm=3.8 / scale) + duct_label_obstacles

        def measure_shelf_png(t: str) -> float:
            bb = draw.textbbox((0, 0), t, font=font_callout)
            return ((bb[2] - bb[0]) / px_per_mm + 0.85) / scale

        placed = place_callouts(specs, leader_world, measure_shelf_png, row_h_world, obstacles)
        for pc in placed:
            draw_placed_callout_png(pc)

    # 3. Title block (185 x 55 mm)
    sl, st = mm_to_px_xy(geom.stamp_left_mm, geom.stamp_bottom_mm + STAMP_HEIGHT_MM)
    sr, sb = mm_to_px_xy(geom.stamp_left_mm + STAMP_WIDTH_MM, geom.stamp_bottom_mm)
    draw.rectangle([sl, st, sr, sb], outline="#000000", width=max(2, int(0.5 * px_per_mm)))
    sx = geom.stamp_left_mm
    sy = geom.stamp_bottom_mm
    div_x = mm_to_px_xy(sx + 65.0, sy)[0]
    draw.line([(div_x, st), (div_x, sb)], fill="#000000", width=2)
    for y_off in (15.0, 30.0, 45.0):
        yp = mm_to_px_xy(sx, sy + y_off)[1]
        draw.line([(div_x, yp), (sr, yp)], fill="#000000", width=2)
    draw.text(mm_to_px_xy(sx + 70.0, sy + 52.0), project.meta.project_code, fill="#000000", font=font_title)
    draw.text(mm_to_px_xy(sx + 70.0, sy + 39.0), project.meta.project_name[:40], fill="#000000", font=font_bold)
    draw.text(mm_to_px_xy(sx + 70.0, sy + 24.0), "План систем вентиляции", fill="#000000", font=font_reg)
    draw.text(
        mm_to_px_xy(sx + 70.0, sy + 9.0),
        f"Стадия: {project.meta.stage}   Лист 1   {project.meta.organization}",
        fill="#000000",
        font=font_reg,
    )
    draw.text(mm_to_px_xy(sx + 2.0, sy + 22.0), f"Разраб.: {project.meta.designer}", fill="#000000", font=font_reg)
    draw.text(mm_to_px_xy(sx + 2.0, sy + 16.0), f"Пров.: {project.meta.checker}", fill="#000000", font=font_reg)

    # 4. Right-column GOST tables above stamp
    def draw_pil_table(
        x_mm_start: float,
        y_top_mm: float,
        col_widths: list[float],
        headers: list[str],
        rows_data: list[list[str]],
        table_title: str,
        row_h: float = 5.2,
    ) -> float:
        total_w = sum(col_widths)
        draw.text(mm_to_px_xy(x_mm_start, y_top_mm + 4.2), table_title, fill="#000000", font=font_bold)
        cy = y_top_mm
        # Header
        hx0, hy0 = mm_to_px_xy(x_mm_start, cy)
        hx1, hy1 = mm_to_px_xy(x_mm_start + total_w, cy - row_h)
        draw.rectangle([hx0, hy0, hx1, hy1], fill="#ECEFF5", outline="#000000", width=2)
        cx = x_mm_start
        for i, (hdr, cw) in enumerate(zip(headers, col_widths)):
            if i > 0:
                vx, _ = mm_to_px_xy(cx, cy)
                draw.line([(vx, hy0), (vx, hy1)], fill="#000000", width=1)
            tx, ty = mm_to_px_xy(cx + 1.0, cy - 1.2)
            draw.text((tx, ty), hdr, fill="#000000", font=font_tbl_hdr)
            cx += cw
        cy -= row_h

        for row in rows_data:
            rx0, ry0 = mm_to_px_xy(x_mm_start, cy)
            rx1, ry1 = mm_to_px_xy(x_mm_start + total_w, cy - row_h)
            draw.rectangle([rx0, ry0, rx1, ry1], outline="#000000", width=1)
            cx = x_mm_start
            for i, (val, cw) in enumerate(zip(row, col_widths)):
                if i > 0:
                    vx, _ = mm_to_px_xy(cx, cy)
                    draw.line([(vx, ry0), (vx, ry1)], fill="#000000", width=1)
                txt = str(val)
                max_ch = max(3, int(cw / 1.55))
                if len(txt) > max_ch:
                    txt = txt[: max_ch - 1] + "…"
                tx, ty = mm_to_px_xy(cx + 1.0, cy - 1.2)
                draw.text((tx, ty), txt, fill="#000000", font=font_tbl)
                cx += cw
            cy -= row_h
        return cy

    cur_y = geom.frame_top_mm - 7.0
    sys_schedule = build_systems_schedule(project, catalog_repo=catalog_repo)
    if sys_schedule:
        sys_rows = [
            [
                r.system_code,
                r.unit_or_fan_name,
                f"{r.flow_m3h:.0f}",
                f"{r.pressure_pa:.0f}",
                f"{r.heater_power_kw:.1f}" if r.heater_power_kw > 0 else "—",
            ]
            for r in sys_schedule[:8]
        ]
        cur_y = draw_pil_table(
            sx,
            cur_y,
            [18.0, 89.0, 26.0, 26.0, 26.0],
            ["Сист.", "Оборудование", "L, м³/ч", "ΔP, Па", "Qт, кВт"],
            sys_rows,
            "Характеристика систем (ГОСТ 21.602-2016)",
        )
        cur_y -= 9.0

    if explication:
        exp_rows = [
            [r.number, r.name, f"{r.area_m2:.1f}", f"{r.volume_m3:.0f}", f"{r.supply_m3h:.0f}", f"{r.exhaust_m3h:.0f}"]
            for r in explication[:14]
        ]
        cur_y = draw_pil_table(
            sx,
            cur_y,
            [14.0, 75.0, 20.0, 22.0, 27.0, 27.0],
            ["№", "Помещение", "S, м²", "V, м³", "П, м³/ч", "В, м³/ч"],
            exp_rows,
            "Экспликация помещений (СП 60.13330)",
        )
        cur_y -= 9.0

    if spec_rows:
        sp_rows = [
            [s.pos, s.name, s.model, s.unit, f"{s.qty:g}"]
            for s in spec_rows[:20]
        ]
        draw_pil_table(
            sx,
            cur_y,
            [12.0, 92.0, 44.0, 16.0, 21.0],
            ["Поз", "Наименование", "Марка", "Ед.", "Кол."],
            sp_rows,
            "Спецификация оборудования и материалов",
        )

    img.save(out_path, format="PNG", dpi=(dpi, dpi))
    return out_path
