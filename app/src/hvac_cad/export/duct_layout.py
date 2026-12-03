"""Геометрия трассы воздуховодов и «коробочного» оборудования без Qt.

Повторяет то, что рисует экран (gui/scene/items.py): отводы дугами, врезки тройников
и крестовин, волнистые стенки гибких труб, обрезка труб у глушителей, переходов и у боксов,
а также сами боксы — вытяжной коллектор, ПВУ и приточная установка. Используется экспортёрами,
чтобы PDF/PNG/DXF совпадали с экраном.
"""

from __future__ import annotations

from collections import deque
import copy
import math
from dataclasses import dataclass, field, replace

from hvac_cad.domain.duct_kinds import is_flexible_segment
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    PORTED_BOX_TYPES,
    UNIT_NODE_TYPES,
    NodeType,
    ReducerFlatSide,
    ReducerType,
    SystemType,
    UnitPort,
)
from hvac_cad.domain.project_models import DuctSegment, NetworkNode, ProjectData
from hvac_cad.export.silencers import SilencerGeometry
from hvac_cad.gui.scene.box_geometry import (
    BOX_TITLES,
    box_ports,
    box_rect,
    box_size,
    port_offset_mm,
    port_title,
    radial_fan_plan_primitives,
    segment_end_points,
)
from hvac_cad.gui.scene.fitting_geometry import (
    FittingArm,
    FittingGeometry,
    build_fitting_geometry,
)
from hvac_cad.gui.scene.geometry import (
    DamperSymbolGeometry,
    ElbowGeometry,
    damper_half_length_mm,
    damper_symbol_geometry,
    elbow_bend_geometry,
    subtract_intervals,
    tee_opening,
    unit_vector,
    wavy_polyline,
)
from hvac_cad.gui.scene.reducer_geometry import (
    ReducerGeometry,
    build_reducer_geometry,
    reducer_small_shift,
)

Point = tuple[float, float]


@dataclass(slots=True)
class DuctLayout:
    """Готовая геометрия одного участка (мм, Y вниз, как в плане)."""

    segment: DuctSegment
    diameter_mm: float  # видимый диаметр (может быть больше нарисованного в проекте)
    bodies: list[list[Point]] = field(default_factory=list)
    walls: list[tuple[Point, Point]] = field(default_factory=list)
    polylines: list[list[Point]] = field(default_factory=list)  # волнистые стенки
    arcs: list[ElbowGeometry] = field(default_factory=list)
    axis_lines: list[tuple[Point, Point]] = field(default_factory=list)  # осевые штрихпунктирные
    arrow: list[Point] | None = None  # треугольник направления потока (как в items.py)
    axis_dir: Point = (1.0, 0.0)  # единичный вектор вдоль оси трубы
    label_mid: Point = (0.0, 0.0)  # середина видимой части оси
    label_normal: Point = (0.0, -1.0)  # куда смещать подпись (в мм плана)
    label_len_mm: float = 0.0  # длина видимой части трубы


@dataclass(slots=True)
class BoxLabel:
    """Подпись на боксе: текст и точка, от которой его рисовать."""

    text: str
    anchor: Point  # точка на плане (мм)
    align: str  # "left" | "right" | "center" — куда расти тексту от anchor
    room_mm: float  # сколько мм плана отводить под подпись (подсказка экспортёру)


@dataclass(slots=True)
class BoxLayout:
    """Готовая геометрия бокса без Qt (мм, Y вниз)."""

    node: NetworkNode
    rect: tuple[float, float, float, float]  # x0, y0, x1, y1
    lines: list[tuple[Point, Point]] = field(default_factory=list)
    polylines: list[list[Point]] = field(default_factory=list)  # зигзаг нагревателя
    polygons: list[list[Point]] = field(default_factory=list)  # заливка: стрелки, вентилятор
    circles: list[tuple[Point, float]] = field(default_factory=list)  # (центр, радиус)
    labels: list[BoxLabel] = field(default_factory=list)


def _empty_res() -> dict:
    return {"trim": 0.0, "arc": None, "wall": {}, "gaps": []}


def _pick_main_pair(
    dirs: list[Point],
    diams: list[float],
    ids: list[int],
) -> tuple[int, int] | None:
    """Выбрать основную (проходную) пару труб в узле из трёх и более.

    Подходят пары, лежащие на одной прямой (угол между направлениями почти 180°).
    Из них берётся пара с большим диаметром, затем более «старая» (меньшая сумма id),
    затем наиболее прямая. Так у крестовины основной остаётся исходная труба,
    а два боковых патрубка получают «окна» в стенке.
    Та же функция есть в gui/scene/items.py — экран и экспорт выбирают одинаково.
    """
    best_key: tuple[float, int, float] | None = None
    best: tuple[int, int] | None = None
    for i in range(len(dirs)):
        for j in range(i + 1, len(dirs)):
            dot = dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1]
            if dot > -0.94:
                continue
            key = (-max(diams[i], diams[j]), ids[i] + ids[j], dot)
            if best_key is None or key < best_key:
                best_key = key
                best = (i, j)
    return best


# ---------------------------------------------------------------------------
# Боксы (коллектор, ПВУ, приточная установка) — повтор _paint_box без Qt
# ---------------------------------------------------------------------------


def _heater_row_y(node: NetworkNode, h: float) -> float:
    """Вертикальное положение «приточной» линии внутри установки (мм от центра по Y)."""
    if node.node_type == NodeType.ERV:
        return -port_offset_mm(h)
    return 0.0


def _arrow_head_points(x: float, y: float, direction: int, size: float) -> list[Point]:
    """Треугольник стрелки, как в items.py `_arrow_head`."""
    return [
        (x + direction * size, y),
        (x - direction * size * 0.6, y - size * 0.6),
        (x - direction * size * 0.6, y + size * 0.6),
    ]


def _zigzag_points(x_from: float, x_to: float, y: float, amp: float) -> list[Point]:
    """Зигзаг нагревателя, как в items.py `_zigzag` (6 зубьев)."""
    teeth = 6
    step = (x_to - x_from) / teeth
    pts: list[Point] = [(x_from, y)]
    for i in range(teeth):
        pts.append((x_from + (i + 0.5) * step, y + (amp if i % 2 == 0 else -amp)))
    pts.append((x_to, y))
    return pts


def _rect_lines(x0: float, y0: float, x1: float, y1: float) -> list[tuple[Point, Point]]:
    """Четыре стороны прямоугольника линиями (для внутренних рамок)."""
    return [
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    ]


def _box_title_text(node: NetworkNode) -> str:
    """Надпись над боксом: метка или название, производительность, КПД рекуперации, размер зонта/улитки."""
    text = node.label or BOX_TITLES.get(node.node_type, "")
    if node.node_type == NodeType.ERV:
        if node.flow_m3h > 0:
            text += f"  L={node.flow_m3h:g} м³/ч"
        text += f"  η={node.recovery_eff_pct:g} %"
    elif node.node_type == NodeType.SUPPLY_UNIT:
        if node.flow_m3h > 0:
            text += f"  L={node.flow_m3h:g} м³/ч"
    elif node.node_type == NodeType.UMBRELLA:
        w, h = box_size(node)
        text += f" ({w:.0f}×{h:.0f})"
        if node.flow_m3h > 0:
            text += f"  {node.flow_m3h:.0f} м³/ч"
    elif node.node_type == NodeType.RADIAL_FAN:
        rise_txt = f", H={node.vertical_rise_mm / 1000.0:g}м" if node.vertical_rise_mm > 0 else ""
        text += f" ({node.inlet_section_label}→↑{node.outlet_section_label}{rise_txt})"
        if node.flow_m3h > 0:
            text += f"  L={node.flow_m3h:g} м³/ч"
    return text


def build_box_layout(node: NetworkNode) -> BoxLayout | None:
    """Геометрия одного бокса в мм плана; None для обычных узлов."""
    if node.node_type not in BOX_NODE_TYPES:
        return None
    w, h = box_size(node)
    x0, y0, x1, y1 = box_rect(node)
    cx, cy = node.x_mm, node.y_mm

    lines: list[tuple[Point, Point]] = []
    polylines: list[list[Point]] = []
    polygons: list[list[Point]] = []
    circles: list[tuple[Point, float]] = []
    labels: list[BoxLabel] = []

    # Заголовок: у items.py привязан к левому верхнему углу бокса
    title_room = (
        max(w * 1.6, 1100.0)
        if node.node_type in (NodeType.UMBRELLA, NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.RADIAL_FAN)
        else w * 0.80
    )
    labels.append(BoxLabel(_box_title_text(node), (x0, y0), "left", title_room))

    if node.node_type == NodeType.COLLECTOR:
        inset = min(w, h) * 0.08
        lines.extend(_rect_lines(x0 + inset, y0 + inset, x1 - inset, y1 - inset))
        return BoxLayout(node=node, rect=(x0, y0, x1, y1), lines=lines, labels=labels)

    if node.node_type == NodeType.UMBRELLA:
        r = max(40.0, min(w, h) * 0.14)
        circles.append(((cx, cy), r))
        for kx, ky in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            dx, dy = kx - cx, ky - cy
            dist = math.hypot(dx, dy)
            if dist > r + 1.0:
                lines.append(((kx, ky), (cx + dx / dist * r, cy + dy / dist * r)))
        return BoxLayout(
            node=node,
            rect=(x0, y0, x1, y1),
            lines=lines,
            circles=circles,
            labels=labels,
        )

    if node.node_type == NodeType.RADIAL_FAN:
        rf_lines, rf_circles, rf_polys = radial_fan_plan_primitives(node, local_coords=False)
        lines.extend(rf_lines)
        circles.extend(rf_circles)
        polygons.extend(rf_polys)
        for port, (pt, nrm) in box_ports(node).items():
            px, py = pt
            pt_lbl = port_title(node, port)
            if nrm[0] > 0.5:
                labels.append(BoxLabel(pt_lbl, (px - 26.0, py), "right", w * 0.36))
            elif nrm[0] < -0.5:
                labels.append(BoxLabel(pt_lbl, (px + 26.0, py), "left", w * 0.36))
            elif nrm[1] < -0.5:  # верхняя грань
                labels.append(BoxLabel(pt_lbl, (px + 24.0, py + 72.0), "left", w * 0.44))
            else:  # нижняя грань
                labels.append(BoxLabel(pt_lbl, (px + 24.0, py - 42.0), "left", w * 0.44))
        return BoxLayout(
            node=node,
            rect=(x0, y0, x1, y1),
            lines=lines,
            polygons=polygons,
            circles=circles,
            labels=labels,
        )

    row_y = cy + _heater_row_y(node, h)
    arrow_size = max(min(w, h) * 0.06, 30.0)

    if node.node_type == NodeType.ERV:
        off = port_offset_mm(h)
        # Две линии потока сверху и снизу
        lines.append(((x0, cy - off), (x1, cy - off)))
        lines.append(((x0, cy + off), (x1, cy + off)))
        # Теплообменник: крест и рамка
        s = w * 0.12
        lines.append(((cx - s, cy - off), (cx + s, cy + off)))
        lines.append(((cx - s, cy + off), (cx + s, cy - off)))
        lines.extend(_rect_lines(cx - s, cy - off - 40.0, cx + s, cy + off + 40.0))
        # Стрелки входа и выхода
        polygons.append(_arrow_head_points(cx - w * 0.28, cy - off, 1, arrow_size))
        polygons.append(_arrow_head_points(cx + w * 0.28, cy + off, -1, arrow_size))
    else:  # приточная установка
        # Линия потока по центру
        lines.append(((x0, cy), (x1, cy)))
        # Вентилятор: кружок с треугольником
        r = min(h * 0.22, w * 0.08)
        fan_cx = cx - w * 0.2
        circles.append(((fan_cx, cy), r))
        polygons.append(
            [
                (fan_cx - r * 0.5, cy - r * 0.55),
                (fan_cx + r * 0.7, cy),
                (fan_cx - r * 0.5, cy + r * 0.55),
            ]
        )
        polygons.append(_arrow_head_points(cx, cy, 1, arrow_size))

    if node.heater_enabled:
        amp = max(20.0, min(h * 0.05, 50.0))
        polylines.append(_zigzag_points(cx + w * 0.16, cx + w * 0.32, row_y, amp))

    # Подписи патрубков (только у установок)
    if node.node_type in PORTED_BOX_TYPES:
        for port, (pt, nrm) in box_ports(node).items():
            px, py = pt
            pt_lbl = port_title(node, port)
            # У items.py правый порт подписан правым краем текста, левый — левым
            if nrm[0] > 0:
                labels.append(BoxLabel(pt_lbl, (px - 30.0, py), "right", w * 0.38))
            else:
                labels.append(BoxLabel(pt_lbl, (px + 30.0, py), "left", w * 0.38))
        # Подпись мощности нагревателя под зигзагом
        if node.heater_enabled:
            kind_raw = getattr(node.heater_type, "value", node.heater_type)
            kind = "вод." if kind_raw == "water" else "эл."
            labels.append(
                BoxLabel(
                    f"{node.heater_power_kw:g} кВт ({kind})",
                    (cx + w * 0.24, row_y),
                    "center",
                    w * 0.30,
                )
            )

    return BoxLayout(
        node=node,
        rect=(x0, y0, x1, y1),
        lines=lines,
        polylines=polylines,
        polygons=polygons,
        circles=circles,
        labels=labels,
    )


def build_box_layouts(project: ProjectData) -> list[BoxLayout]:
    """Геометрия всех боксов проекта (коллекторы, ПВУ, приточные установки)."""
    out: list[BoxLayout] = []
    for node in project.nodes:
        lay = build_box_layout(node)
        if lay is not None:
            out.append(lay)
    return out


# ---------------------------------------------------------------------------
# Трассы воздуховодов
# ---------------------------------------------------------------------------


class _Builder:
    def __init__(
        self,
        project: ProjectData,
        sil_geo: SilencerGeometry | None,
        min_diameter_mm: float,
    ) -> None:
        self.sil_geo = sil_geo
        self.min_d = max(0.0, float(min_diameter_mm))
        self.systems_by_id = {s.id: s for s in project.systems if s.id is not None}
        self.nodes: dict[int, NetworkNode] = {n.id: n for n in project.nodes if n.id is not None}
        self.segs: list[DuctSegment] = [
            s
            for s in project.segments
            if s.start_node_id in self.nodes and s.end_node_id in self.nodes
        ]
        self.incident: dict[int, list[DuctSegment]] = {}
        for s in self.segs:
            self.incident.setdefault(s.start_node_id, []).append(s)
            if s.end_node_id != s.start_node_id:
                self.incident.setdefault(s.end_node_id, []).append(s)
        self._red_cache: dict[tuple[int, bool], ReducerGeometry | None] = {}
        self._fit_cache: dict[tuple[int, bool], FittingGeometry | None] = {}
        self._flow_cache: dict[int, int] = self._build_outward_cache()
        try:
            self._apply_visual_shifts()
        except Exception:
            pass

    # ------------------------------------------------------------ направление потока (как в PlanScene)
    def _fan_side_info(self, fan_id: int, first: DuctSegment) -> tuple[set[int], bool]:
        seg_ids: set[int] = set()
        has_terminal = False
        if first.id is not None:
            seg_ids.add(first.id)
        far = first.end_node_id if first.start_node_id == fan_id else first.start_node_id
        seen: set[int] = {fan_id, far}
        queue: deque[int] = deque([far])
        while queue:
            nid = queue.popleft()
            nd = self.nodes.get(nid)
            if nd is not None and nd.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
                has_terminal = True
            for seg in self.incident.get(nid, []):
                if seg.id is not None:
                    seg_ids.add(seg.id)
                other = seg.end_node_id if seg.start_node_id == nid else seg.start_node_id
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
        return seg_ids, has_terminal

    def _build_outward_cache(self) -> dict[int, int]:
        roots = [
            nid
            for nid, nd in self.nodes.items()
            if nd.node_type in (NodeType.FAN, NodeType.RADIAL_FAN)
            or nd.node_type in UNIT_NODE_TYPES
        ]
        out: dict[int, int] = {}
        visited: set[int] = set(roots)
        queue: deque[int] = deque(roots)
        while queue:
            nid = queue.popleft()
            for seg in self.incident.get(nid, []):
                if seg.id is None or seg.id in out:
                    continue
                if seg.start_node_id == nid:
                    out[seg.id] = 1
                    other = seg.end_node_id
                else:
                    out[seg.id] = -1
                    other = seg.start_node_id
                if other not in visited:
                    visited.add(other)
                    queue.append(other)
        for nid in roots:
            nd = self.nodes.get(nid)
            if nd is None:
                continue
            if nd.node_type == NodeType.RADIAL_FAN:
                for seg in self.incident.get(nid, []):
                    p_on_fan = seg.start_port if seg.start_node_id == nid else seg.end_port
                    if p_on_fan == UnitPort.DISCHARGE:
                        dis_ids, _ = self._fan_side_info(nid, seg)
                        for sid in dis_ids:
                            if sid in out:
                                out[sid] = -out[sid]
                continue
            if nd.node_type != NodeType.FAN:
                continue
            ducts = self.incident.get(nid, [])
            if len(ducts) != 2:
                continue
            side_a = self._fan_side_info(nid, ducts[0])
            side_b = self._fan_side_info(nid, ducts[1])
            if side_a[1] != side_b[1]:
                free_ids = side_a[0] if not side_a[1] else side_b[0]
            else:
                first_in = ducts[0].end_node_id == nid
                second_in = ducts[1].end_node_id == nid
                if first_in == second_in:
                    first_in = (ducts[0].id or 0) <= (ducts[1].id or 0)
                in_ids = side_a[0] if first_in else side_b[0]
                out_ids = side_b[0] if first_in else side_a[0]
                sys_obj = self.systems_by_id.get(nd.system_id)
                is_exhaust = sys_obj is not None and sys_obj.system_type == SystemType.EXHAUST
                free_ids = out_ids if is_exhaust else in_ids
            for sid in free_ids:
                if sid in out:
                    out[sid] = -out[sid]
        return out

    def flow_sign(self, segment: DuctSegment) -> int:
        outward = self._flow_cache.get(segment.id, 1) if segment.id is not None else 1
        sys_obj = self.systems_by_id.get(segment.system_id)
        if sys_obj is not None and sys_obj.system_type == SystemType.EXHAUST:
            return -outward
        return outward

    # ------------------------------------------------------------ helpers
    def _raw_pts(self, seg: DuctSegment) -> tuple[Point, Point]:
        """Несмещённые концы участка (для бокса — точка на краю)."""
        sn = self.nodes[seg.start_node_id]
        en = self.nodes[seg.end_node_id]
        return segment_end_points(sn, en, seg.start_port, seg.end_port)

    def _reducer_shift_at(
        self,
        seg: DuctSegment,
        at_start: bool,
        p_node: Point,
        p_far: Point,
        visual: bool = True,
    ) -> Point:
        """Смещение оси трубы у перехода Тип 2 (одностороннего).

        Смещается только труба малого диаметра.
        visual=True: величина считается по нарисованным диаметрам (на мелком листе
        трубы расширены до минимальной ширины); False: по реальным.
        """
        node_id = seg.start_node_id if at_start else seg.end_node_id
        node = self.nodes.get(node_id)
        if node is None or node.node_type != NodeType.REDUCER:
            return (0.0, 0.0)
        rtype = getattr(node, "reducer_type", ReducerType.CENTRAL)
        raw_type = getattr(rtype, "value", rtype)
        if raw_type != "side":
            return (0.0, 0.0)
        incident = self.incident.get(node_id, [])
        if len(incident) != 2:
            return (0.0, 0.0)
        other_seg = incident[1] if incident[0] is seg else incident[0]
        d_me = seg.plan_width_mm
        d_other = other_seg.plan_width_mm
        if d_me >= d_other - 0.5:
            return (0.0, 0.0)  # труба большой ширины остаётся на месте
        # Направление от узла вдоль большой трубы
        o1, o2 = self._raw_pts(other_seg)
        if other_seg.start_node_id == node_id:
            dx_o = o2[0] - o1[0]
            dy_o = o2[1] - o1[1]
        else:
            dx_o = o1[0] - o2[0]
            dy_o = o1[1] - o2[1]
        hyp_o = math.hypot(dx_o, dy_o)
        if hyp_o < 1e-6:
            return (0.0, 0.0)
        other_dir = (dx_o / hyp_o, dy_o / hyp_o)
        # Вектор от большого диаметра к малому
        u = (-other_dir[0], -other_dir[1])
        # Проверяем, что малая труба идёт примерно по оси
        dx = p_far[0] - p_node[0]
        dy = p_far[1] - p_node[1]
        hyp = math.hypot(dx, dy)
        if hyp < 1e-6:
            return (0.0, 0.0)
        my_dir = (dx / hyp, dy / hyp)
        dot = u[0] * my_dir[0] + u[1] * my_dir[1]
        if dot < 0.7:  # поворот сразу за переходом — не сдвигаем
            return (0.0, 0.0)
        if visual:
            big_val = self._diam(other_seg)
            small_val = self._diam(seg)
        else:
            big_val = d_other
            small_val = d_me
        flat_raw = getattr(node, "reducer_flat_side", ReducerFlatSide.LEFT)
        shift = reducer_small_shift(u, big_val, small_val, True, flat_raw)
        return (float(shift[0]), float(shift[1]))

    def _apply_visual_shifts(self) -> None:
        """На мелком листе трубы расширены до минимальной ширины, и реальный сдвиг
        трассы за переходом Тип 2 (он уже записан в координатах узлов) выглядит
        как перекос. Двигаем трассу за переходом на разницу «нарисованный сдвиг −
        реальный сдвиг», чтобы всё осталось ровным и без наклона."""
        if self.min_d <= 0.0:
            return
        deltas: dict[int, Point] = {}
        for node in list(self.nodes.values()):
            if node.node_type != NodeType.REDUCER or node.id is None:
                continue
            rtype = getattr(node, "reducer_type", ReducerType.CENTRAL)
            if getattr(rtype, "value", rtype) != "side":
                continue
            incident = self.incident.get(node.id, [])
            if len(incident) != 2:
                continue
            a, b = incident
            da = a.plan_width_mm
            db = b.plan_width_mm
            if abs(da - db) < 0.5:
                continue
            small = a if da < db else b
            at_start = small.start_node_id == node.id
            p1, p2 = self._raw_pts(small)
            p_node, p_far = (p1, p2) if at_start else (p2, p1)
            real = self._reducer_shift_at(small, at_start, p_node, p_far, visual=False)
            vis = self._reducer_shift_at(small, at_start, p_node, p_far, visual=True)
            dx = vis[0] - real[0]
            dy = vis[1] - real[1]
            if abs(dx) < 1e-6 and abs(dy) < 1e-6:
                continue
            far_id = small.end_node_id if at_start else small.start_node_id
            # Обходим всё, что лежит за переходом (боксы не двигаем и дальше не идём)
            seen = {node.id}
            queue = [far_id]
            movers: list[int] = []
            closed = False
            while queue:
                cur = queue.pop()
                if cur in seen:
                    continue
                if cur == node.id:
                    closed = True
                    break
                seen.add(cur)
                cur_node = self.nodes.get(cur)
                if cur_node is None or cur_node.node_type in BOX_NODE_TYPES:
                    continue
                movers.append(cur)
                for s in self.incident.get(cur, []):
                    nxt = s.end_node_id if s.start_node_id == cur else s.start_node_id
                    if nxt == node.id:
                        closed = True
                        break
                    if nxt not in seen:
                        queue.append(nxt)
                if closed:
                    break
            if closed:
                continue
            for nid in movers:
                ox, oy = deltas.get(nid, (0.0, 0.0))
                deltas[nid] = (ox + dx, oy + dy)
        for nid, (dx, dy) in deltas.items():
            clone = copy.copy(self.nodes[nid])
            clone.x_mm = float(clone.x_mm) + dx
            clone.y_mm = float(clone.y_mm) + dy
            self.nodes[nid] = clone

    def _pts(self, seg: DuctSegment) -> tuple[Point, Point]:
        """Фактические концы участка (с учётом боксов и сдвига у перехода Тип 2)."""
        p1, p2 = self._raw_pts(seg)
        s1 = self._reducer_shift_at(seg, True, p1, p2)
        s2 = self._reducer_shift_at(seg, False, p2, p1)
        return (
            (p1[0] + s1[0], p1[1] + s1[1]),
            (p2[0] + s2[0], p2[1] + s2[1]),
        )

    def _diam(self, seg: DuctSegment) -> float:
        return max(seg.plan_width_mm, self.min_d)

    def _length(self, seg: DuctSegment) -> float:
        a, b = self._pts(seg)
        return math.hypot(b[0] - a[0], b[1] - a[1])

    def _dir_from(self, seg: DuctSegment, node_id: int | None) -> Point | None:
        p1, p2 = self._pts(seg)
        if seg.start_node_id == node_id:
            return unit_vector(p1, p2)
        return unit_vector(p2, p1)

    # ------------------------------------------------------------ переходы
    def reducer_geometry(self, node: NetworkNode, single_line: bool = False) -> ReducerGeometry | None:
        """Трапеция перехода (None, если узел не стоит на прямом участке разных сечений)."""
        if node.node_type != NodeType.REDUCER or node.id is None:
            return None
        key = (node.id, bool(single_line))
        if key in self._red_cache:
            return self._red_cache[key]
        neighbours: list[tuple[Point, float]] = []
        inc_segs = self.incident.get(node.id, [])
        ok = True
        for it in inc_segs:
            d = self._dir_from(it, node.id)
            if d is None:
                ok = False
                break
            neighbours.append((d, it.plan_width_mm))
        diff_sig = len(inc_segs) == 2 and inc_segs[0].section_signature != inc_segs[1].section_signature
        g = build_reducer_geometry(node, neighbours, single_line, allow_equal_width=diff_sig) if ok else None
        self._red_cache[key] = g
        return g

    # ------------------------------------------------------------ тройники и крестовины
    def _widen_fitting(
        self,
        geo: FittingGeometry,
        incident: list[DuctSegment],
    ) -> FittingGeometry:
        """На мелком листе трубы расширены до минимальной ширины. Размеры L и H
        остаются настоящими, а линии стыков растягиваем до краёв нарисованной трубы."""
        main_idx = tuple(geo.main_arms)
        vis_main = max(self._diam(incident[k]) for k in main_idx)
        rest = [it for k, it in enumerate(incident) if k not in main_idx]
        vis_branch = max((self._diam(it) for it in rest), default=float(geo.d_branch_mm))
        k_main = vis_main / geo.d_main_mm if geo.d_main_mm > 0.0 else 1.0
        k_branch = vis_branch / geo.d_branch_mm if geo.d_branch_mm > 0.0 else 1.0
        ax = geo.main_axis
        new_joints: list[tuple[Point, Point]] = []
        for p1, p2 in geo.joints:
            dx = p2[0] - p1[0]
            dy = p2[1] - p1[1]
            ln = math.hypot(dx, dy)
            if ln < 1e-9:
                new_joints.append((p1, p2))
                continue
            ux = dx / ln
            uy = dy / ln
            # Линия стыка на основной трубе перпендикулярна оси основной трубы
            is_main = abs(ux * ax[0] + uy * ax[1]) < 0.5
            k = k_main if is_main else k_branch
            half = ln / 2.0 * k
            mx = (p1[0] + p2[0]) / 2.0
            my = (p1[1] + p2[1]) / 2.0
            new_joints.append(((mx - ux * half, my - uy * half), (mx + ux * half, my + uy * half)))
        return replace(geo, joints=tuple(new_joints))

    def fitting_geometry(self, node: NetworkNode, single_line: bool = False) -> FittingGeometry | None:
        """Линии стыков тройника/крестовины (None, если узел не стоит на двух
        прямых трубах с боковыми патрубками)."""
        if node.node_type not in (NodeType.JUNCTION, NodeType.CROSS) or node.id is None:
            return None
        key = (node.id, bool(single_line))
        if key in self._fit_cache:
            return self._fit_cache[key]
        geo: FittingGeometry | None = None
        incident = self.incident.get(node.id, [])
        if len(incident) >= 3:
            arms: list[FittingArm] = []
            ok = True
            for it in incident:
                d = self._dir_from(it, node.id)
                if d is None:
                    ok = False
                    break
                arms.append(FittingArm(d, it.plan_width_mm, it.id or 0))
            if ok:
                try:
                    geo = build_fitting_geometry(
                        node.node_type,
                        (float(node.x_mm), float(node.y_mm)),
                        arms,
                        single_line,
                    )
                except Exception:
                    geo = None
            if geo is not None and self.min_d > 0.0:
                try:
                    geo = self._widen_fitting(geo, incident)
                except Exception:
                    pass
        self._fit_cache[key] = geo
        return geo

    # ------------------------------------------------------------ концы участка
    def _analyse_end(
        self,
        seg: DuctSegment,
        at_start: bool,
        a: Point,
        u: Point,
        n: Point,
        diam: float,
    ) -> dict:
        res = _empty_res()
        node = self.nodes[seg.start_node_id if at_start else seg.end_node_id]
        if node.id is None:
            return res
        if node.node_type in (NodeType.FAN, NodeType.TERMINAL):
            return res
        if node.node_type in BOX_NODE_TYPES:
            # Труба уже заканчивается на краю бокса (см. _pts), обрезать нечего.
            return res
        if node.node_type == NodeType.SILENCER:
            if self.sil_geo is None:
                return res
            half = self.sil_geo.dims(node)[0] / 2.0
            res["trim"] = min(half, self._length(seg) * 0.9)
            return res
        if node.node_type == NodeType.DAMPER:
            half = damper_half_length_mm(diam, False)
            res["trim"] = min(half, self._length(seg) * 0.4)
            return res
        if node.node_type == NodeType.REDUCER:
            rg = self.reducer_geometry(node)
            if rg is not None:
                res["trim"] = min(rg.length_mm / 2.0, self._length(seg) * 0.9)
                return res

        incident = self.incident.get(node.id, [])
        if not any(it is seg for it in incident):
            return res
        corner = (node.x_mm, node.y_mm)

        # --- Два участка в узле: отвод ---
        if len(incident) == 2:
            other = incident[0] if incident[1] is seg else incident[1]
            my_dir = u if at_start else (-u[0], -u[1])
            other_dir = self._dir_from(other, node.id)
            if other_dir is None:
                return res
            my_id = seg.id or 0
            other_id = other.id or 0
            other_len = self._length(other)
            if my_id <= other_id:
                dir_a, dir_b, la, lb = my_dir, other_dir, self._length(seg), other_len
            else:
                dir_a, dir_b, la, lb = other_dir, my_dir, other_len, self._length(seg)
            dmin = min(self._diam(seg), self._diam(other))
            eg = elbow_bend_geometry(corner, dir_a, dir_b, dmin, la, lb)
            if eg is not None:
                res["trim"] = eg.trim_mm
                if my_id <= other_id:
                    res["arc"] = eg
            return res

        # --- Три и больше участков: тройник или крестовина ---
        if len(incident) >= 3:
            dirs: list[Point] = []
            for it in incident:
                d = self._dir_from(it, node.id)
                if d is None:
                    return res
                dirs.append(d)
            real_diams = [it.plan_width_mm for it in incident]
            ids = [it.id or 0 for it in incident]
            pair = _pick_main_pair(dirs, real_diams, ids)
            if pair is None:
                return res
            i, j = pair
            mx = dirs[i][0] - dirs[j][0]
            my = dirs[i][1] - dirs[j][1]
            ml = math.hypot(mx, my)
            if ml < 1e-9:
                return res
            main_axis = (mx / ml, my / ml)
            main_d = max(self._diam(incident[i]), self._diam(incident[j]))
            idx_self = next(k for k, it in enumerate(incident) if it is seg)
            if idx_self in (i, j):
                for k, it in enumerate(incident):
                    if k in (i, j):
                        continue
                    op = tee_opening(corner, main_axis, main_d, dirs[k], self._diam(it))
                    if op is None:
                        continue
                    mp, p1, p2 = op
                    s1 = (p1[0] - a[0]) * u[0] + (p1[1] - a[1]) * u[1]
                    s2 = (p2[0] - a[0]) * u[0] + (p2[1] - a[1]) * u[1]
                    side = 1 if (mp[0] * n[0] + mp[1] * n[1]) > 0 else -1
                    res["gaps"].append((side, min(s1, s2), max(s1, s2)))
            else:
                op = tee_opening(corner, main_axis, main_d, dirs[idx_self], diam)
                if op is None:
                    return res
                _, p1, p2 = op
                for p in (p1, p2):
                    s = (p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1]
                    side = 1 if ((p[0] - corner[0]) * n[0] + (p[1] - corner[1]) * n[1]) > 0 else -1
                    res["wall"][side] = s
            return res

        return res

    # ------------------------------------------------------------ участок целиком
    def layout(self, seg: DuctSegment) -> DuctLayout:
        a, b = self._pts(seg)
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        diam = self._diam(seg)
        half = diam / 2.0
        lay = DuctLayout(segment=seg, diameter_mm=diam)
        lay.label_mid = a
        if length < 1.0:
            return lay
        u: Point = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        n: Point = (-u[1], u[0])

        def pt(sign: int, s: float) -> Point:
            return (
                a[0] + u[0] * s + n[0] * half * sign,
                a[1] + u[1] * s + n[1] * half * sign,
            )

        try:
            res_s = self._analyse_end(seg, True, a, u, n, diam)
            res_e = self._analyse_end(seg, False, a, u, n, diam)
        except Exception:
            res_s = _empty_res()
            res_e = _empty_res()

        lo = {1: res_s["trim"], -1: res_s["trim"]}
        hi = {1: length - res_e["trim"], -1: length - res_e["trim"]}
        for side, s in res_s["wall"].items():
            lo[side] = max(lo[side], s)
        for side, s in res_e["wall"].items():
            hi[side] = min(hi[side], s)

        gaps: dict[int, list[tuple[float, float]]] = {1: [], -1: []}
        for side, s0, s1 in res_s["gaps"] + res_e["gaps"]:
            gaps[side].append((s0, s1))

        flexible = is_flexible_segment(seg)
        wave_amp = diam * 0.10
        wave_len = max(diam * 0.55, 40.0)

        if hi[1] - lo[1] > 1.0 and hi[-1] - lo[-1] > 1.0:
            lay.bodies.append([pt(1, lo[1]), pt(1, hi[1]), pt(-1, hi[-1]), pt(-1, lo[-1])])

        for sign in (1, -1):
            if hi[sign] - lo[sign] <= 1.0:
                continue
            for s0, s1 in subtract_intervals(lo[sign], hi[sign], gaps[sign]):
                p0 = pt(sign, s0)
                p1 = pt(sign, s1)
                if flexible:
                    lay.polylines.append(wavy_polyline(p0, p1, wave_amp, wave_len))
                else:
                    lay.walls.append((p0, p1))

        for res in (res_s, res_e):
            if res["arc"] is not None:
                lay.arcs.append(res["arc"])

        axis_lo = res_s["trim"]
        axis_hi = length - res_e["trim"]
        vis = axis_hi - axis_lo
        if vis > 1.0:
            lay.axis_lines.append(
                (
                    (a[0] + u[0] * axis_lo, a[1] + u[1] * axis_lo),
                    (a[0] + u[0] * axis_hi, a[1] + u[1] * axis_hi),
                )
            )
        lay.axis_dir = u
        lay.label_len_mm = max(vis, 0.0)
        s_mid = (axis_lo + axis_hi) / 2.0
        arrow_len = min(max(diam * 0.9, 110.0), 320.0)
        sign_flow = self.flow_sign(seg)
        if sign_flow != 0 and vis >= arrow_len * 3.0:
            d = (u[0] * sign_flow, u[1] * sign_flow)
            cx = a[0] + u[0] * s_mid
            cy = a[1] + u[1] * s_mid
            tip = (cx + d[0] * arrow_len * 0.5, cy + d[1] * arrow_len * 0.5)
            back = (cx - d[0] * arrow_len * 0.5, cy - d[1] * arrow_len * 0.5)
            w_arr = min(half * 0.7, arrow_len * 0.38)
            lay.arrow = [
                tip,
                (back[0] + n[0] * w_arr, back[1] + n[1] * w_arr),
                (back[0] - n[0] * w_arr, back[1] - n[1] * w_arr),
            ]
        lay.label_mid = (a[0] + u[0] * s_mid, a[1] + u[1] * s_mid)
        n_up = n if n[1] < 0 else (-n[0], -n[1])
        if abs(n[1]) < 1e-6:
            n_up = n if n[0] > 0 else (-n[0], -n[1])
        lay.label_normal = n_up
        return lay


def build_duct_layouts(
    project: ProjectData,
    sil_geo: SilencerGeometry | None = None,
    min_diameter_mm: float = 0.0,
) -> list[DuctLayout]:
    """Геометрия всех участков проекта.

    min_diameter_mm — минимальная видимая ширина трубы (для листа с мелким масштабом).
    Для DXF (1:1 в мм) передавайте 0.
    """
    builder = _Builder(project, sil_geo, min_diameter_mm)
    return [builder.layout(seg) for seg in builder.segs]


def build_reducer_geometries(project: ProjectData, single_line: bool = False) -> list[ReducerGeometry]:
    """Трапеции всех переходов проекта (мм плана). Для экспортёров.

    single_line=True — условные значки для однолинейного режима.
    """
    builder = _Builder(project, None, 0.0)
    out: list[ReducerGeometry] = []
    for node in builder.nodes.values():
        if node.node_type == NodeType.REDUCER:
            g = builder.reducer_geometry(node, single_line)
            if g is not None:
                out.append(g)
    return out


def build_fitting_geometries(
    project: ProjectData,
    single_line: bool = False,
    min_diameter_mm: float = 0.0,
) -> dict[int, FittingGeometry]:
    """Линии стыков тройников и крестовин: словарь «номер узла → геометрия» (мм плана).

    В словаре только те узлы, где фитинг удалось построить; для остальных узлов
    экспортёр оставляет прежний условный значок.
    min_diameter_mm — тот же, что передан в build_duct_layouts: тогда координаты узлов
    получают те же визуальные сдвиги, что и трубы, а линии стыков доходят до краёв
    расширенной на мелком листе трубы. Для DXF (1:1 в мм) передавайте 0.
    """
    builder = _Builder(project, None, min_diameter_mm)
    out: dict[int, FittingGeometry] = {}
    for node in builder.nodes.values():
        if node.node_type in (NodeType.JUNCTION, NodeType.CROSS) and node.id is not None:
            g = builder.fitting_geometry(node, single_line)
            if g is not None:
                out[node.id] = g
    return out


def build_damper_layout(
    node: NetworkNode,
    project: ProjectData,
    single_line: bool = False,
) -> DamperSymbolGeometry:
    """Геометрия дроссель-клапана в мировых мм плана для PDF/PNG/DXF."""
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}
    diam = 160.0
    axis: Point | None = None
    for s in project.segments:
        if s.start_node_id == node.id or s.end_node_id == node.id:
            diam = max(diam, s.plan_width_mm)
            if axis is None:
                sn = nodes_by_id.get(s.start_node_id)
                en = nodes_by_id.get(s.end_node_id)
                if sn is not None and en is not None:
                    p1, p2 = segment_end_points(sn, en, s.start_port, s.end_port)
                    axis = unit_vector(p1, p2) if s.start_node_id == node.id else unit_vector(p2, p1)
    if axis is None:
        ang = math.radians(node.rotation_deg or 0.0)
        axis = (math.cos(ang), math.sin(ang))
    return damper_symbol_geometry(
        (node.x_mm, node.y_mm),
        axis,
        diam,
        node.damper_angle_deg,
        single_line,
    )
