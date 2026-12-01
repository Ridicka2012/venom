"""Optional layered DXF export for AutoCAD / nanoCAD (via ezdxf)."""

from __future__ import annotations

import math
from pathlib import Path

import ezdxf

from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.enums import BOX_NODE_TYPES, DuctRenderMode, NodeType, SystemType, TerminalKind
from hvac_cad.domain.project_models import ProjectData
from hvac_cad.export.callouts import (
    box_obstacle_rects,
    build_callout_specs,
    find_system_root_ids,
    is_auto_end_elbow_90,
    place_callouts,
)
from hvac_cad.export.duct_layout import (
    build_box_layouts,
    build_damper_layout,
    build_duct_layouts,
    build_fitting_geometries,
    build_reducer_geometries,
)
from hvac_cad.export.silencers import build_silencer_geometry
from hvac_cad.gui.scene.box_geometry import box_rect
from hvac_cad.gui.scene.geometry import damper_half_length_mm

LABEL_HEIGHT_MM = 120.0
# Примерная ширина одного знака подписи (для проверки, помещается ли подпись на трубе).
_CHAR_W_MM = LABEL_HEIGHT_MM * 0.8
# Наименьшая высота текста подписи на боксе (мельче не рисуем).
_MIN_BOX_LABEL_H_MM = 50.0

# Сноска перехода: длина наклонной линии (45°) и запас полки сверх длины текста.
CALLOUT_LEADER_MM = 500.0
CALLOUT_SHELF_PAD_MM = 100.0


def _xy(p) -> tuple[float, float]:
    return (float(p[0]), float(p[1]))


def _line_ends(item) -> tuple[tuple[float, float], tuple[float, float]]:
    """Линия бывает ((x1,y1),(x2,y2)) или (x1,y1,x2,y2)."""
    if len(item) == 4:
        return (float(item[0]), float(item[1])), (float(item[2]), float(item[3]))
    return _xy(item[0]), _xy(item[1])


def _circle_params(item) -> tuple[float, float, float]:
    """Окружность бывает (x,y,r) или ((x,y),r)."""
    if len(item) == 3:
        return float(item[0]), float(item[1]), float(item[2])
    (x, y), r = item[0], item[1]
    return float(x), float(y), float(r)


def export_project_to_dxf(
    project: ProjectData,
    output_dxf_path: str | Path,
    catalog_repo: CatalogRepository | None = None,
    show_callouts: bool = True,
) -> Path:
    """Export duct network and annotations to DXF R2010 with standard HVAC layers (mm units)."""
    out_path = Path(output_dxf_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    doc = ezdxf.new("R2010")
    doc.units = ezdxf.units.MM
    msp = doc.modelspace()

    # Standard HVAC layers (ACI colors: 5=blue, 1=red, 3=green, 7=white/black, 8=gray)
    layers = doc.layers
    for name, color in (
        ("VENT_SUPPLY", 5),
        ("VENT_EXHAUST", 1),
        ("VENT_EQUIP", 3),
        ("VENT_ANNOT", 7),
        ("VENT_UNDERLAY", 8),
    ):
        if name not in layers:
            layers.add(name, color=color)

    sil_geo = build_silencer_geometry(project, catalog_repo)

    # Flip Y-axis relative to max_y so AutoCAD modelspace matches screen orientation (Y-up)
    all_y = [n.y_mm for n in project.nodes]
    for n in project.nodes:
        if n.node_type in BOX_NODE_TYPES:
            _bx0, _by0, _bx1, by1 = box_rect(n)
            all_y.append(by1)
    for u in project.underlays:
        if u.image_height_px > 0:
            all_y.append(u.image_height_px * u.mm_per_px)
    max_y = max(all_y, default=10000.0)

    def to_cad(x_mm: float, y_mm: float) -> tuple[float, float]:
        return (x_mm, max_y - y_mm)

    # Underlay bounding frame
    for u in project.underlays:
        if u.image_width_px > 0 and u.image_height_px > 0:
            w = u.image_width_px * u.mm_per_px
            h = u.image_height_px * u.mm_per_px
            pts = [to_cad(0, 0), to_cad(w, 0), to_cad(w, h), to_cad(0, h), to_cad(0, 0)]
            msp.add_lwpolyline(pts, dxfattribs={"layer": "VENT_UNDERLAY"})

    systems_by_id = {s.id: s for s in project.systems if s.id is not None}
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}

    def layer_of(system_id: int | None) -> str:
        sys_obj = systems_by_id.get(system_id)
        if sys_obj is not None and sys_obj.system_type == SystemType.EXHAUST:
            return "VENT_EXHAUST"
        return "VENT_SUPPLY"

    # Сколько труб подходит к каждому узлу
    incident_count: dict[int, int] = {}
    for seg in project.segments:
        if seg.start_node_id in nodes_by_id and seg.end_node_id in nodes_by_id:
            incident_count[seg.start_node_id] = incident_count.get(seg.start_node_id, 0) + 1
            incident_count[seg.end_node_id] = incident_count.get(seg.end_node_id, 0) + 1

    single_line = project.meta.duct_render_mode != DuctRenderMode.DOUBLE_LINE

    # Геометрия переходов (трапеции) для текущего режима отрисовки
    red_geoms = build_reducer_geometries(project, single_line)
    red_by_node = {g.node_id: g for g in red_geoms}

    # Линии стыков тройников и крестовин (DXF в масштабе 1:1, расширение труб не нужно)
    try:
        fit_geos = build_fitting_geometries(project, single_line, 0.0)
    except Exception:
        fit_geos = {}

    def single_line_points(seg):
        """Концы трубы для однолинейного режима: у бокса — край или патрубок,
        у глушителя и перехода — обрезка по их краям."""
        a_node = nodes_by_id.get(seg.start_node_id)
        b_node = nodes_by_id.get(seg.end_node_id)
        if a_node is None or b_node is None:
            return None
        pts = sil_geo.trimmed_points(seg)
        if pts is None:
            return None
        (ax, ay), (bx, by) = pts
        length = math.hypot(bx - ax, by - ay)
        if length < 1e-6:
            return pts
        ux, uy = (bx - ax) / length, (by - ay) / length
        trim_a = 0.0
        trim_b = 0.0
        ga = red_by_node.get(seg.start_node_id)
        gb = red_by_node.get(seg.end_node_id)
        if ga is not None:
            trim_a = min(ga.length_mm / 2.0, length * 0.9)
        elif a_node.node_type == NodeType.DAMPER:
            trim_a = min(damper_half_length_mm(seg.plan_width_mm, True), length * 0.4)
        if gb is not None:
            trim_b = min(gb.length_mm / 2.0, length * 0.9)
        elif b_node.node_type == NodeType.DAMPER:
            trim_b = min(damper_half_length_mm(seg.plan_width_mm, True), length * 0.4)
        if trim_a <= 0.0 and trim_b <= 0.0:
            return pts
        if trim_a + trim_b >= length - 1.0:
            return None
        return (
            (ax + ux * trim_a, ay + uy * trim_a),
            (bx - ux * trim_b, by - uy * trim_b),
        )

    # ---------------------------------------------------------------- воздуховоды
    layouts = build_duct_layouts(project, sil_geo, 0.0)
    for lay in layouts:
        seg = lay.segment
        layer = layer_of(seg.system_id)
        attribs = {"layer": layer}

        if single_line:
            trimmed = single_line_points(seg)
            if trimmed is not None:
                (ax1, ay1), (ax2, ay2) = trimmed
                msp.add_line(to_cad(ax1, ay1), to_cad(ax2, ay2), dxfattribs=attribs)
        else:
            for p, q in lay.walls:
                msp.add_line(to_cad(*p), to_cad(*q), dxfattribs=attribs)
            for pl in lay.polylines:
                if len(pl) >= 2:
                    msp.add_lwpolyline([to_cad(px, py) for px, py in pl], dxfattribs=attribs)
            for arc in lay.arcs:
                for line_pts in (arc.outer_pts, arc.inner_pts):
                    if len(line_pts) >= 2:
                        msp.add_lwpolyline(
                            [to_cad(px, py) for px, py in line_pts],
                            dxfattribs=attribs,
                        )

        # Подпись рядом с трубой (если помещается на видимой части)
        if seg.is_rect:
            short_plain = f"{seg.rect_width_mm}x{seg.rect_height_mm}"
            short_dxf = short_plain
        else:
            short_plain = f"D{seg.diameter_mm}"
            short_dxf = f"%%c{seg.diameter_mm}"
        full_plain = short_plain
        full_dxf = short_dxf
        if seg.flow_m3h > 0:
            tail = f" ({seg.flow_m3h:.0f} m3/h)"
            full_plain += tail
            full_dxf += tail

        chosen: tuple[str, int] | None = None
        for plain, dxf_txt in ((full_plain, full_dxf), (short_plain, short_dxf)):
            if lay.label_len_mm >= len(plain) * _CHAR_W_MM + 100.0:
                chosen = (dxf_txt, len(plain))
                break
        if chosen is None:
            continue
        text, n_chars = chosen

        mx, my = to_cad(*lay.label_mid)
        nxn, nyn = lay.label_normal
        ncx, ncy = nxn, -nyn  # нормаль в системе CAD (Y вверх)
        off = lay.diameter_mm / 2.0 + 60.0
        width = n_chars * _CHAR_W_MM
        if abs(nxn) > 0.7:
            # Вертикальная труба: подпись справа от трубы
            ins = (mx + ncx * off, my - LABEL_HEIGHT_MM / 2.0)
        else:
            # Подпись над трубой, по центру
            ins = (mx + ncx * off - width / 2.0, my + ncy * off)
        msp.add_text(
            text,
            height=LABEL_HEIGHT_MM,
            dxfattribs={"layer": "VENT_ANNOT", "insert": ins},
        )

    # ---------------------------------------------------------------- переходы
    for g in red_geoms:
        red_node = nodes_by_id.get(g.node_id)
        red_layer = layer_of(red_node.system_id if red_node is not None else None)
        poly = [to_cad(*_xy(p)) for p in g.polygon]
        if len(poly) >= 3:
            msp.add_lwpolyline(poly, close=True, dxfattribs={"layer": red_layer})
        if single_line and g.axis_line is not None:
            try:
                p, q = _line_ends(g.axis_line)
                msp.add_line(to_cad(*p), to_cad(*q), dxfattribs={"layer": red_layer})
            except (TypeError, ValueError, IndexError):
                pass

    # ---------------------------------------------------------------- боксы
    equip = {"layer": "VENT_EQUIP"}
    for bl in build_box_layouts(project):
        x0, y0, x1, y1 = bl.rect
        # Внешний прямоугольник
        msp.add_lwpolyline(
            [to_cad(x0, y0), to_cad(x1, y0), to_cad(x1, y1), to_cad(x0, y1)],
            close=True,
            dxfattribs=equip,
        )
        # Внутренние линии
        for item in bl.lines:
            p, q = _line_ends(item)
            msp.add_line(to_cad(*p), to_cad(*q), dxfattribs=equip)
        # Ломаные (зигзаг нагревателя и т.п.)
        for pl in bl.polylines:
            pts = [to_cad(*_xy(p)) for p in pl]
            if len(pts) >= 2:
                msp.add_lwpolyline(pts, dxfattribs=equip)
        # Замкнутые контуры (наконечники стрелок, треугольник вентилятора)
        for pg in bl.polygons:
            pts = [to_cad(*_xy(p)) for p in pg]
            if len(pts) >= 3:
                msp.add_lwpolyline(pts, close=True, dxfattribs=equip)
        # Окружности
        for item in bl.circles:
            ccx, ccy, rr = _circle_params(item)
            if rr > 0:
                msp.add_circle(to_cad(ccx, ccy), radius=rr, dxfattribs=equip)
        # Подписи: labels[0] — заголовок над левым верхним углом
        for idx, lb in enumerate(bl.labels):
            text = str(lb.text)
            if not text:
                continue
            n_chars = len(text)
            height = LABEL_HEIGHT_MM
            room = float(getattr(lb, "room_mm", 0.0) or 0.0)
            if room > 0 and n_chars * height * 0.8 > room:
                height = room / (n_chars * 0.8)
            if height < _MIN_BOX_LABEL_H_MM:
                continue
            width = n_chars * height * 0.8
            ax, ay = to_cad(*_xy(lb.anchor))
            if lb.align == "right":
                ix = ax - width
            elif lb.align == "center":
                ix = ax - width / 2.0
            else:
                ix = ax
            if idx == 0:
                iy = ay + 60.0  # заголовок над рамкой
            else:
                iy = ay - height / 2.0  # остальные подписи центрируем по anchor
            msp.add_text(
                text,
                height=height,
                dxfattribs={"layer": "VENT_ANNOT", "insert": (ix, iy)},
            )

    # ---------------------------------------------------------------- узлы
    root_ids = find_system_root_ids(project.nodes, project.segments)
    for node in project.nodes:
        if node.node_type in BOX_NODE_TYPES:
            continue  # боксы уже нарисованы выше вместе с подписями
        cx, cy = to_cad(node.x_mm, node.y_mm)
        n_inc = incident_count.get(node.id or -1, 0)

        if node.node_type == NodeType.SILENCER:
            corners = [to_cad(px, py) for px, py in sil_geo.corners(node)]
            msp.add_lwpolyline(corners, close=True, dxfattribs={"layer": "VENT_EQUIP"})
            for (ax, ay), (bx, by) in sil_geo.flange_lines(node) + sil_geo.baffle_lines(node):
                msp.add_line(to_cad(ax, ay), to_cad(bx, by), dxfattribs={"layer": "VENT_EQUIP"})
            if not show_callouts:
                top_y = max(p[1] for p in corners)
                length_mm, diameter_mm = sil_geo.dims(node)
                msp.add_text(
                    f"{node.label or 'Ш'}: %%c{diameter_mm:.0f}x{length_mm:.0f}",
                    height=LABEL_HEIGHT_MM,
                    dxfattribs={"layer": "VENT_ANNOT", "insert": (cx - length_mm / 2.0, top_y + 60.0)},
                )
            continue

        if node.node_type == NodeType.DAMPER:
            dg = build_damper_layout(node, project, single_line)
            corners = [to_cad(px, py) for px, py in dg.body_corners]
            msp.add_lwpolyline(corners, close=True, dxfattribs={"layer": "VENT_EQUIP"})
            for (ax, ay), (bx, by) in dg.flange_lines + dg.handle_lines:
                msp.add_line(to_cad(ax, ay), to_cad(bx, by), dxfattribs={"layer": "VENT_EQUIP"})
            msp.add_line(
                to_cad(*dg.blade_line[0]),
                to_cad(*dg.blade_line[1]),
                dxfattribs={"layer": "VENT_EQUIP"},
            )
            msp.add_circle(
                to_cad(*dg.pivot_center),
                radius=dg.pivot_radius_mm,
                dxfattribs={"layer": "VENT_EQUIP"},
            )
            if not show_callouts:
                d_lbl = node.label or "ДК"
                if node.damper_angle_deg > 0:
                    d_lbl = f"{d_lbl} ({node.damper_angle_deg:.0f} deg)"
                top_y = max(p[1] for p in corners)
                msp.add_text(
                    d_lbl,
                    height=LABEL_HEIGHT_MM,
                    dxfattribs={"layer": "VENT_ANNOT", "insert": (cx - dg.half_length_mm, top_y + 55.0)},
                )
            continue

        if node.node_type == NodeType.FAN:
            r = 200.0
            msp.add_circle((cx, cy), radius=r, dxfattribs={"layer": "VENT_EQUIP"})
            msp.add_lwpolyline(
                [
                    (cx - r * 0.65, cy - r * 0.65),
                    (cx + r * 0.85, cy),
                    (cx - r * 0.65, cy + r * 0.65),
                ],
                close=True,
                dxfattribs={"layer": "VENT_EQUIP"},
            )
        elif node.node_type == NodeType.TERMINAL:
            t_item = (
                catalog_repo.get_terminal(node.terminal_catalog_id)
                if (catalog_repo is not None and node.terminal_catalog_id is not None)
                else None
            )
            if t_item is not None and t_item.kind == TerminalKind.GRILLE:
                hw, hh = 150.0, 95.0
                msp.add_lwpolyline(
                    [(cx - hw, cy - hh), (cx + hw, cy - hh), (cx + hw, cy + hh), (cx - hw, cy + hh)],
                    close=True,
                    dxfattribs={"layer": "VENT_EQUIP"},
                )
                for y_slat in (-hh * 0.45, 0.0, hh * 0.45):
                    msp.add_line(
                        (cx - hw * 0.78, cy + y_slat),
                        (cx + hw * 0.78, cy + y_slat),
                        dxfattribs={"layer": "VENT_EQUIP"},
                    )
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    msp.add_circle((cx, cy), radius=hh * 0.72, dxfattribs={"layer": "VENT_EQUIP"})
            else:
                r = 140.0
                msp.add_lwpolyline(
                    [(cx - r, cy - r), (cx + r, cy - r), (cx + r, cy + r), (cx - r, cy + r)],
                    close=True,
                    dxfattribs={"layer": "VENT_EQUIP"},
                )
                msp.add_line((cx - r, cy - r), (cx + r, cy + r), dxfattribs={"layer": "VENT_EQUIP"})
                msp.add_line((cx - r, cy + r), (cx + r, cy - r), dxfattribs={"layer": "VENT_EQUIP"})
                if is_auto_end_elbow_90(node, n_inc, root_ids):
                    msp.add_circle((cx, cy), radius=r * 0.65, dxfattribs={"layer": "VENT_EQUIP"})
        elif node.node_type == NodeType.REDUCER:
            pass
        elif node.node_type == NodeType.ELBOW:
            if n_inc < 2:
                msp.add_circle((cx, cy), radius=60.0, dxfattribs={"layer": "VENT_EQUIP"})
        elif node.node_type in (NodeType.JUNCTION, NodeType.CROSS):
            fg = fit_geos.get(node.id) if node.id is not None else None
            if fg is not None:
                joint_attribs = {"layer": layer_of(node.system_id)}
                for p, q in fg.joints:
                    msp.add_line(to_cad(*_xy(p)), to_cad(*_xy(q)), dxfattribs=joint_attribs)
            elif n_inc < 2:
                msp.add_circle((cx, cy), radius=60.0, dxfattribs={"layer": "VENT_EQUIP"})
            elif n_inc >= 3:
                msp.add_circle((cx, cy), radius=45.0, dxfattribs={"layer": "VENT_EQUIP"})
        else:
            if is_auto_end_elbow_90(node, n_inc, root_ids):
                msp.add_circle((cx, cy), radius=90.0, dxfattribs={"layer": "VENT_EQUIP"})
                msp.add_circle((cx, cy), radius=28.0, dxfattribs={"layer": "VENT_EQUIP"})
            else:
                msp.add_circle((cx, cy), radius=55.0, dxfattribs={"layer": "VENT_EQUIP"})

        if not show_callouts and node.label:
            msp.add_text(
                node.label,
                height=140.0,
                dxfattribs={"layer": "VENT_ANNOT", "insert": (cx + 180.0, cy + 120.0)},
            )

    # ---------------------------------------------------------------- сноски по ГОСТ
    if show_callouts:
        specs = build_callout_specs(project, catalog_repo, sil_geo)
        callout_h = 95.0
        char_w = callout_h * 0.72
        obstacles = box_obstacle_rects(project, header_pad_mm=240.0)
        placed = place_callouts(
            specs,
            leader_len_mm=260.0,
            measure_shelf_mm=lambda t: len(t) * char_w + 80.0,
            row_height_mm=callout_h * 1.45,
            obstacle_rects=obstacles,
        )
        for pc in placed:
            c0 = to_cad(*pc.p0)
            c1 = to_cad(*pc.p1)
            c2 = to_cad(*pc.p2)
            ins_x, ins_y = to_cad(pc.shelf_left + 30.0, pc.shelf_y)
            msp.add_lwpolyline([c0, c1, c2], dxfattribs={"layer": "VENT_ANNOT"})
            msp.add_circle(c0, radius=18.0, dxfattribs={"layer": "VENT_ANNOT"})
            dxf_txt = pc.text.replace("Ø", "%%c").replace("×", "x")
            msp.add_text(
                dxf_txt,
                height=callout_h,
                dxfattribs={"layer": "VENT_ANNOT", "insert": (ins_x, ins_y + 22.0)},
            )

    doc.saveas(out_path)
    return out_path
