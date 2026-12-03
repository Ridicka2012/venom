"""QGraphicsScene managing underlay plan, scale calibration, smart routing, and Drag-and-Drop."""
from __future__ import annotations
import json
import math
from collections import deque
from dataclasses import dataclass
from enum import StrEnum
from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QGraphicsLineItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsScene,
    QGraphicsSceneDragDropEvent,
    QGraphicsSceneMouseEvent,
)
from hvac_cad.config import (
    DEFAULT_ELBOW_RADIUS_RATIO,
    EXHAUST_COLOR_HEX,
    STANDARD_ROUND_DIAMETERS_MM,
    SUPPLY_COLOR_HEX,
)
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.arktos_data import (
    cross_dimensions_mm,
    elbow_length_mm,
    reducer_length_mm,
    tee_dimensions_mm,
)
from hvac_cad.domain.catalog_models import SilencerCatalogItem, TerminalCatalogItem
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    PORTED_BOX_TYPES,
    UNIT_NODE_TYPES,
    DuctRenderMode,
    DuctShape,
    FanType,
    FittingKind,
    NodeType,
    SystemType,
    TerminalKind,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    UnderlayPlan,
    VentSystem,
    apply_box_defaults,
    default_radial_flange_for_diameter,
)
from hvac_cad.export.callouts import (
    box_obstacle_rects,
    build_callout_specs,
    find_system_root_ids,
    is_auto_end_elbow_90,
    place_callouts,
)
from hvac_cad.gui.scene.box_geometry import (
    BOX_TITLES,
    PORT_TITLES,
    attach_point,
    box_ports,
    box_rect,
    box_size,
    collector_attach,
    is_open_port,
    nearest_port,
    point_in_box,
    port_title,
    segment_end_points,
)
from hvac_cad.gui.scene.geometry import (
    calc_segment_length_mm,
    damper_half_length_mm,
    is_angle_multiple,
    snap_continuation_point,
    snap_ortho_angle,
    snap_to_grid,
)
from hvac_cad.gui.scene.items import (
    DuctGraphicsItem,
    NodeGraphicsItem,
    RulerBadgeItem,
    build_calibration_marker_path,
)
from hvac_cad.gui.scene.reducer_geometry import (
    ReducerGeometry,
    build_reducer_geometry,
    reducer_small_shift,
)
from hvac_cad.gui.scene.smart_routing import (
    REDUCER_GAP_MM,
    detect_turn_angle_deg,
    plan_smart_extension,
    project_point_onto_segment,
    resolve_elbow_fitting,
    resolve_reducer_fitting,
)
HVAC_MIME_TYPE = "application/x-hvac-catalog-item"
ERV_COLOR_HEX = "#3A3A3A"  # ПВУ принадлежит сразу двум системам, поэтому нейтральный цвет
BOX_CLICK_MARGIN_MM = 120.0  # насколько далеко от края клик ещё считается кликом по боксу
TEE_BRANCH_LENGTH_MM = 300.0  # длина бокового патрубка тройника/крестовины, поставленных из библиотеки
FAN_INLINE_HALF_MM = 150.0  # сколько места вентилятору на трубе в каждую сторону
FITTING_END_GAP_MM = 50.0  # зазор между краем тройника/крестовины и свободным концом трубы
class ToolMode(StrEnum):
    SELECT = "select"
    CALIBRATE = "calibrate"
    MEASURE = "measure"
    DRAW_SUPPLY = "draw_supply"
    DRAW_EXHAUST = "draw_exhaust"
@dataclass(slots=True)
class _Target:
    """Куда пользователь хочет провести трубу."""
    x: float
    y: float
    node: NetworkNode | None = None
    port: UnitPort | None = None
    is_box: bool = False
    error: str = ""
class PlanScene(QGraphicsScene):
    """2D engineering canvas in real-world millimeter coordinates (1 scene unit = 1 mm)."""
    cursor_moved_mm = Signal(float, float)
    calibration_picked = Signal(tuple, tuple)
    network_changed = Signal()
    status_hint = Signal(str)
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.tool_mode: ToolMode = ToolMode.SELECT
        self.render_mode: DuctRenderMode = DuctRenderMode.DOUBLE_LINE
        self.active_duct_shape: DuctShape = DuctShape.ROUND
        self.active_diameter_mm: int = 160
        self.active_rect_width_mm: int = 200
        self.active_rect_height_mm: int = 100
        self.active_drop_system: SystemType = SystemType.SUPPLY
        self.active_supply_system_id: int | None = None
        self.active_exhaust_system_id: int | None = None
        self.snap_grid_enabled: bool = True
        self.grid_step_mm: float = 250.0
        # Оставлено для совместимости с main_window: углы 0/45/90 теперь действуют всегда.
        self.ortho_snap_enabled: bool = True
        self.node_snap_radius_mm: float = 250.0
        self.show_callouts: bool = True
        self.hide_all_labels: bool = False
        self.has_universal_callouts: bool = True
        self._root_ids_cache: set[int] | None = None
        self.catalog_repo: CatalogRepository | None = None
        # Underlay state
        self._underlay_plan: UnderlayPlan | None = None
        self._underlay_item: QGraphicsPixmapItem | None = None
        # Systems & scene items
        self._systems_by_type: dict[SystemType, VentSystem] = {}
        self._systems_by_id: dict[int, VentSystem] = {}
        self._node_items: dict[int, NodeGraphicsItem] = {}
        self._duct_items: dict[int, DuctGraphicsItem] = {}
        # Кэш записей справочника глушителей и воздухораспределителей
        self._silencer_cache: dict[int, SilencerCatalogItem | None] = {}
        self._terminal_cache: dict[int, TerminalCatalogItem | None] = {}
        # Кэш геометрии переходов между диаметрами (сбрасывается при изменении топологии)
        self._reducer_cache: dict[tuple, ReducerGeometry | None] = {}
        # Какой сдвиг трассы за переходом Тип 2 уже применён (узел перехода -> вектор)
        self._applied_shift: dict[int, tuple[float, float]] = {}
        self._shift_syncing: bool = False
        # Топология (для отводов, тройников и стрелок потока)
        self.topology_version: int = 0
        self._incident_index: dict[int, list[DuctGraphicsItem]] | None = None
        self._flow_cache: dict[int, int] | None = None
        self._bulk_loading: bool = False
        # Interactive calibration state
        self._calib_p1_scene: QPointF | None = None
        self._calib_overlay: QGraphicsPathItem | None = None
        # Interactive ruler (Линейка) state
        self._measure_p1: QPointF | None = None
        self._measure_pinned: bool = False
        self._measure_overlay: QGraphicsPathItem | None = None
        self._measure_badge: RulerBadgeItem | None = None
        # Interactive smart duct drawing state
        self._draw_start_node: NetworkNode | None = None
        self._draw_start_port: UnitPort | None = None  # патрубок, если трасса начата от установки
        self._draw_prev_node: NetworkNode | None = None
        self._draw_prev_diameter_mm: int | None = None
        self._draw_prev_duct_shape: DuctShape = DuctShape.ROUND
        self._draw_prev_rect_width_mm: int = 200
        self._draw_prev_rect_height_mm: int = 100
        self._preview_line: QGraphicsLineItem | None = None
        # Persistence callbacks injected by MainWindow
        self.on_create_node = None
        self.on_update_node = None
        self.on_delete_node = None
        self.on_create_segment = None
        self.on_delete_segment = None
        self.on_update_system = None
        self.network_changed.connect(self.bump_topology)
    # ------------------------------------------------------------------ topology
    def bump_topology(self) -> None:
        """Топология сети изменилась: пересчитать форму всех воздуховодов."""
        if self._bulk_loading:
            return
        self._silencer_cache.clear()
        self._reducer_cache.clear()
        self._root_ids_cache = None
        self.topology_version += 1
        self._incident_index = None
        self._flow_cache = None
        # Сдвиг трассы за переходами Тип 2 (может переместить узлы)
        if self._sync_reducer_shifts():
            self._reducer_cache.clear()
            self._root_ids_cache = None
            self.topology_version += 1
            self._incident_index = None
            self._flow_cache = None
        ducts = list(self._duct_items.values())
        for it in ducts:
            it.prepareGeometryChange()
        self.topology_version += 1
        self._incident_index = None
        self._flow_cache = None
        for nit in self._node_items.values():
            nit.refresh_silencer_geometry()
        for nit in self._node_items.values():
            nit.refresh_reducer_geometry()
        for it in ducts:
            it.refresh_label_text()
            it.update()
        self._refresh_callouts()
        for nit in self._node_items.values():
            nit.update()

    def _current_root_ids(self) -> set[int]:
        if self._root_ids_cache is None:
            nodes = [it.node for it in self._node_items.values()]
            segs = [it.segment for it in self._duct_items.values()]
            self._root_ids_cache = find_system_root_ids(nodes, segs)
        return self._root_ids_cache

    def is_node_auto_end_elbow(self, node: NetworkNode) -> bool:
        """True, если узел является концом ветки в помещении с авто-отводом 90°."""
        if node.id is None:
            return False
        n_inc = len(self.incident_ducts(node.id))
        return is_auto_end_elbow_90(node, n_inc, self._current_root_ids())

    def active_section_label(self) -> str:
        """Текущее выбранное сечение для панели статуса: Ø160 или 200×100."""
        if self.active_duct_shape == DuctShape.RECT:
            return f"{self.active_rect_width_mm}×{self.active_rect_height_mm}"
        return f"Ø{self.active_diameter_mm}"

    def set_show_callouts(self, enabled: bool) -> None:
        """Показать или скрыть выносные сноски ГОСТ на всех элементах плана."""
        self.show_callouts = bool(enabled)
        self._refresh_callouts()

    def set_hide_all_labels(self, hidden: bool) -> None:
        """Скрыть абсолютно все надписи и сноски на время проектирования,
        а при повторном нажатии восстановить все сноски ГОСТ и подписи."""
        self.hide_all_labels = bool(hidden)
        self.show_callouts = not self.hide_all_labels
        for nit in self._node_items.values():
            nit._text.setVisible(not self.hide_all_labels)
        self._refresh_callouts()
        self.update()
        for v in self.views():
            v.viewport().update()

    def _refresh_callouts(self) -> None:
        """Пересчитать и развести без пересечений сноски всех элементов плана."""
        if self._bulk_loading:
            return
        if not self.show_callouts:
            for nit in self._node_items.values():
                if nit.node.node_type in BOX_NODE_TYPES:
                    continue
                nit.apply_scene_callout(None, "", visible=False)
            return

        proj = ProjectData(
            systems=list(self._systems_by_id.values()),
            nodes=[it.node for it in self._node_items.values()],
            segments=[it.segment for it in self._duct_items.values()],
        )
        specs = build_callout_specs(proj, self.catalog_repo)
        view_scale = 0.11
        views = self.views()
        if views:
            try:
                view_scale = max(0.045, min(0.32, float(views[0].transform().m11())))
            except Exception:
                view_scale = 0.11

        leader_world = 26.0 / view_scale
        row_h_world = 16.0 / view_scale
        obstacles = box_obstacle_rects(proj, header_pad_mm=24.0 / view_scale)
        placed = place_callouts(
            specs,
            leader_len_mm=leader_world,
            measure_shelf_mm=lambda t: (len(t) * 5.7 + 10.0) / view_scale,
            row_height_mm=row_h_world,
            obstacle_rects=obstacles,
        )
        placed_by_id = {pc.node_id: pc for pc in placed}
        for nid, nit in self._node_items.items():
            if nit.node.node_type in BOX_NODE_TYPES:
                continue
            pc = placed_by_id.get(nid)
            if pc is not None:
                dx_px = (pc.p1[0] - pc.p0[0]) * view_scale
                dy_px = (pc.p1[1] - pc.p0[1]) * view_scale
                nit.apply_scene_callout(pc.p0, pc.text, dx_px, dy_px, visible=True)
            else:
                nit.apply_scene_callout(None, "", visible=False)
                if not nit.node.label:
                    nit._text.setVisible(False)
    def incident_ducts(self, node_id: int | None) -> list[DuctGraphicsItem]:
        """Все участки, подходящие к узлу."""
        if self._incident_index is None:
            idx: dict[int, list[DuctGraphicsItem]] = {}
            for it in self._duct_items.values():
                idx.setdefault(it.segment.start_node_id, []).append(it)
                idx.setdefault(it.segment.end_node_id, []).append(it)
            self._incident_index = idx
        if node_id is None:
            return []
        return self._incident_index.get(node_id, [])
    def _build_outward_cache(self) -> dict[int, int]:
        """Для каждого участка: +1, если от вентилятора (или установки) он идёт start->end, иначе -1."""
        index = self._incident_index
        if index is None:
            self.incident_ducts(None)
            index = self._incident_index or {}
        roots = [
            nid
            for nid, it in self._node_items.items()
            if it.node.node_type in (NodeType.FAN, NodeType.RADIAL_FAN)
            or it.node.node_type in UNIT_NODE_TYPES
        ]
        out: dict[int, int] = {}
        visited: set[int] = set(roots)
        queue: deque[int] = deque(roots)
        while queue:
            nid = queue.popleft()
            for it in index.get(nid, []):
                seg = it.segment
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
        self._flip_free_fan_sides(roots, index, out)
        return out
    def _fan_side_info(
        self,
        fan_id: int,
        first: DuctGraphicsItem,
        index: dict[int, list[DuctGraphicsItem]],
    ) -> tuple[set[int], bool]:
        """Участки одной стороны от вентилятора и есть ли на этой стороне воздухораспределители."""
        seg_ids: set[int] = set()
        has_terminal = False
        seg0 = first.segment
        if seg0.id is not None:
            seg_ids.add(seg0.id)
        far = seg0.end_node_id if seg0.start_node_id == fan_id else seg0.start_node_id
        seen: set[int] = {fan_id, far}
        queue: deque[int] = deque([far])
        while queue:
            nid = queue.popleft()
            nit = self._node_items.get(nid)
            if nit is not None and nit.node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
                has_terminal = True
            for it in index.get(nid, []):
                seg = it.segment
                if seg.id is not None:
                    seg_ids.add(seg.id)
                other = seg.end_node_id if seg.start_node_id == nid else seg.start_node_id
                if other not in seen:
                    seen.add(other)
                    queue.append(other)
        return seg_ids, has_terminal
    def _flip_free_fan_sides(
        self,
        roots: list[int],
        index: dict[int, list[DuctGraphicsItem]],
        out: dict[int, int],
    ) -> None:
        """Вентилятор посреди трассы: воздух должен идти через него в одну сторону.
        Если воздухораспределители только с одной стороны — сторона без них (забор или выброс)
        получает обратное направление потока. Если неясно (их нет или они с обеих сторон) —
        воздух идёт по ходу трубы: от её начала к концу."""
        for nid in roots:
            nit = self._node_items.get(nid)
            if nit is None:
                continue
            if nit.node.node_type == NodeType.RADIAL_FAN:
                for d_it in index.get(nid, []):
                    seg = d_it.segment
                    p_on_fan = seg.start_port if seg.start_node_id == nid else seg.end_port
                    if p_on_fan == UnitPort.DISCHARGE:
                        dis_ids, _ = self._fan_side_info(nid, d_it, index)
                        for sid in dis_ids:
                            if sid in out:
                                out[sid] = -out[sid]
                continue
            if nit.node.node_type != NodeType.FAN:
                continue
            ducts = index.get(nid, [])
            if len(ducts) != 2:
                continue
            side_a = self._fan_side_info(nid, ducts[0], index)
            side_b = self._fan_side_info(nid, ducts[1], index)
            if side_a[1] != side_b[1]:
                free_ids = side_a[0] if not side_a[1] else side_b[0]
            else:
                # Какая из двух труб «входящая»: вентилятор — конец её участка
                first_in = ducts[0].segment.end_node_id == nid
                second_in = ducts[1].segment.end_node_id == nid
                if first_in == second_in:
                    id0 = ducts[0].segment.id or 0
                    id1 = ducts[1].segment.id or 0
                    first_in = id0 <= id1
                in_ids = side_a[0] if first_in else side_b[0]
                out_ids = side_b[0] if first_in else side_a[0]
                sys_obj = self._systems_by_id.get(nit.node.system_id)
                is_exhaust = sys_obj is not None and sys_obj.system_type == SystemType.EXHAUST
                # Приток: по умолчанию все трубы «от вентилятора» — разворачиваем входящую сторону.
                # Вытяжка: по умолчанию все «к вентилятору» — разворачиваем выходящую сторону.
                free_ids = out_ids if is_exhaust else in_ids
            for sid in free_ids:
                if sid in out:
                    out[sid] = -out[sid]
    def flow_sign(self, segment: DuctSegment) -> int:
        """Направление потока по участку: +1 — от start к end, -1 — от end к start."""
        if self._flow_cache is None:
            self._flow_cache = self._build_outward_cache()
        outward = self._flow_cache.get(segment.id, 1) if segment.id is not None else 1
        sys_obj = self._systems_by_id.get(segment.system_id)
        if sys_obj is not None and sys_obj.system_type == SystemType.EXHAUST:
            return -outward
        return outward
    # ------------------------------------------------------------------ переходы между диаметрами
    @staticmethod
    def _visual_dir(d_item: DuctGraphicsItem, node_id: int | None) -> tuple[float, float] | None:
        """Единичный вектор от узла вдоль трубы по её реально нарисованным концам (с учётом сдвига)."""
        (ax, ay), (bx, by) = d_item.end_points()
        if d_item.segment.start_node_id == node_id:
            near, far = (ax, ay), (bx, by)
        else:
            near, far = (bx, by), (ax, ay)
        dx = far[0] - near[0]
        dy = far[1] - near[1]
        ln = math.hypot(dx, dy)
        if ln < 1e-6:
            return None
        return (dx / ln, dy / ln)
    def reducer_geometry(self, node: NetworkNode, single_line: bool = False) -> ReducerGeometry | None:
        """Геометрия перехода (трапеции) для узла REDUCER; None, если построить нельзя."""
        if node.node_type != NodeType.REDUCER or node.id is None:
            return None
        key = (node.id, single_line, str(node.reducer_type), str(node.reducer_flat_side))
        if key in self._reducer_cache:
            return self._reducer_cache[key]
        neighbours: list[tuple[tuple[float, float], float]] = []
        inc = self.incident_ducts(node.id)
        for it in inc:
            direction = self._visual_dir(it, node.id)
            if direction is None:
                continue
            neighbours.append((direction, it.segment.plan_width_mm))
        diff_sig = len(inc) == 2 and inc[0].segment.section_signature != inc[1].segment.section_signature
        geo = build_reducer_geometry(node, neighbours, single_line, allow_equal_width=diff_sig)
        self._reducer_cache[key] = geo
        return geo
    # ------------------------------------------------------------------ сдвиг трассы за переходом Тип 2
    def _sync_reducer_shifts(self) -> bool:
        """Привести положение трассы за малым концом перехода к выбранному типу и стороне.
        Возвращает True, если какие-то узлы были перемещены."""
        if self._shift_syncing or not self._duct_items:
            return False
        self._shift_syncing = True
        moved_any = False
        try:
            for _ in range(8):
                moved = False
                nodes = sorted(
                    (it.node for it in self._node_items.values()
                     if it.node.node_type == NodeType.REDUCER and it.node.id is not None),
                    key=lambda n: n.id or 0,
                )
                for node in nodes:
                    if self._sync_one_reducer(node):
                        moved = True
                if not moved:
                    break
                moved_any = True
        finally:
            self._shift_syncing = False
        return moved_any
    def _sync_one_reducer(self, node: NetworkNode) -> bool:
        """Сдвинуть дальнюю часть трассы у одного перехода. True — что-то переместили."""
        ducts = self.incident_ducts(node.id)
        if len(ducts) != 2:
            return False
        d1, d2 = ducts
        dia1 = d1.segment.plan_width_mm
        dia2 = d2.segment.plan_width_mm
        if abs(dia1 - dia2) < 0.5:
            return False
        if dia1 > dia2:
            big, small, big_d, small_d = d1, d2, dia1, dia2
        else:
            big, small, big_d, small_d = d2, d1, dia2, dia1
        to_big = self._visual_dir(big, node.id)
        if to_big is None:
            return False
        axis = (-to_big[0], -to_big[1])  # от большого диаметра к малому
        far_id = self._far_node(small, node).id
        far_item = self._node_items.get(far_id) if far_id is not None else None
        if far_item is None:
            return False
        far = far_item.node
        if far.node_type in BOX_NODE_TYPES:
            return False
        vx = far.x_mm - node.x_mm
        vy = far.y_mm - node.y_mm
        dist = math.hypot(vx, vy)
        if dist < 1.0:
            return False
        along = vx * axis[0] + vy * axis[1]
        if along / dist < 0.85:
            return False  # за переходом труба поворачивает: сдвигать нечего
        px = vx - along * axis[0]
        py = vy - along * axis[1]
        perp = math.hypot(px, py)
        if perp > big_d / 2.0 + 5.0:
            return False
        # Сдвиг, который уже есть, должен быть либо нулевым, либо нашим (иначе это чужая геометрия)
        expected = (big_d - small_d) / 2.0
        known = self._applied_shift.get(node.id or 0)
        ok = perp < 0.5 or abs(perp - expected) < 1.0
        if not ok and known is not None and math.hypot(px - known[0], py - known[1]) < 0.5:
            ok = True
        if not ok:
            return False
        rt = getattr(node.reducer_type, "value", node.reducer_type)
        is_side = str(rt).lower() == "side"
        sx, sy = reducer_small_shift(axis, big_d, small_d, is_side, node.reducer_flat_side)
        dx = sx - px
        dy = sy - py
        if math.hypot(dx, dy) < 0.5:
            self._applied_shift[node.id or 0] = (sx, sy)
            return False
        comp = self._far_component(node, small, far)
        if not comp:
            return False
        self._move_far_nodes(comp, dx, dy)
        self._applied_shift[node.id or 0] = (sx, sy)
        return True
    def _far_component(
        self,
        root: NetworkNode,
        via: DuctGraphicsItem,
        first: NetworkNode,
    ) -> list[NetworkNode] | None:
        """Узлы всей трассы за переходом (кроме оборудования). None — если трасса замкнута на переход."""
        seen: set[int] = {root.id or 0, first.id or 0}
        result: list[NetworkNode] = [first]
        queue: deque[NetworkNode] = deque([first])
        while queue:
            cur = queue.popleft()
            for it in self.incident_ducts(cur.id):
                if it is via:
                    continue
                other_id = it.segment.end_node_id if it.segment.start_node_id == cur.id else it.segment.start_node_id
                if other_id == root.id:
                    return None
                if other_id in seen:
                    continue
                other_item = self._node_items.get(other_id)
                if other_item is None:
                    continue
                other = other_item.node
                if other.node_type in BOX_NODE_TYPES:
                    continue  # оборудование не двигаем
                seen.add(other_id)
                result.append(other)
                queue.append(other)
        return result
    def _rebuild_node_item(self, node: NetworkNode) -> None:
        """Пересоздать значок узла на новом месте."""
        if node.id is None:
            return
        old = self._node_items.pop(node.id, None)
        if old is not None:
            self.removeItem(old)
        sys_obj = self._systems_by_id.get(node.system_id)
        color = sys_obj.color_hex if sys_obj is not None else SUPPLY_COLOR_HEX
        self._add_node_item(node, color)
    def _move_far_nodes(self, nodes: list[NetworkNode], dx: float, dy: float) -> None:
        """Сместить узлы на (dx, dy) мм и сохранить их."""
        for it in self._duct_items.values():
            it.prepareGeometryChange()
        ids: set[int] = set()
        for n in nodes:
            n.x_mm = round(n.x_mm + dx, 2)
            n.y_mm = round(n.y_mm + dy, 2)
            if n.id is not None:
                ids.add(n.id)
            if self.on_update_node:
                self.on_update_node(n)
            self._rebuild_node_item(n)
        self.topology_version += 1
        for d in self._duct_items.values():
            if d.segment.start_node_id in ids or d.segment.end_node_id in ids:
                d.update_geometry()
    # ------------------------------------------------------------------ смена диаметра участка
    @staticmethod
    def _far_node(d_item: DuctGraphicsItem, node: NetworkNode) -> NetworkNode:
        """Узел на противоположном конце участка."""
        return d_item.end_node if d_item.segment.start_node_id == node.id else d_item.start_node
    def _is_straight_joint(self, node: NetworkNode, d1: DuctGraphicsItem, d2: DuctGraphicsItem) -> bool:
        """Две трубы входят в узел с противоположных сторон (на одной прямой)."""
        f1 = self._far_node(d1, node)
        f2 = self._far_node(d2, node)
        v1x, v1y = f1.x_mm - node.x_mm, f1.y_mm - node.y_mm
        v2x, v2y = f2.x_mm - node.x_mm, f2.y_mm - node.y_mm
        n1 = math.hypot(v1x, v1y)
        n2 = math.hypot(v2x, v2y)
        if n1 < 1e-6 or n2 < 1e-6:
            return False
        return (v1x * v2x + v1y * v2y) / (n1 * n2) <= -0.94
    @staticmethod
    def _fitting_dims_mm(node_type: NodeType, d_main: float, d_branch: float) -> tuple[float, float]:
        """(L, H) тройника или крестовины по таблицам Арктос; вне таблицы — расчётные значения."""
        try:
            if node_type == NodeType.CROSS:
                res = cross_dimensions_mm(int(d_main), int(d_branch))
            else:
                res = tee_dimensions_mm(int(d_main), int(d_branch))
            return (float(res[0]), float(res[1]))
        except Exception:  # сигнатура или таблица не подошли: берём запас по размерам труб
            big = max(float(d_main), float(d_branch))
            return (big + 50.0, big / 2.0 + 30.0)
    def _fitting_end_margin_mm(self, node: NetworkNode, diameter_mm: float, half_fit_mm: float) -> float:
        """Сколько трубы нужно оставить от конца участка до центра тройника/крестовины:
        половина длины самого фитинга плюс свободное место у соседнего узла."""
        if node.node_type in (NodeType.OPEN_END, NodeType.FAN, NodeType.TERMINAL):
            return half_fit_mm + FITTING_END_GAP_MM
        return self._end_margin_mm(node, diameter_mm) + half_fit_mm
    def _fitting_pipe_info(
        self,
        node: NetworkNode,
        d_item: DuctGraphicsItem,
    ) -> tuple[bool, float, float] | None:
        """Для трубы d_item у тройника или крестовины (в узле три и более трубы).
        Возвращает (это_ответвление, диаметр основной пары, наибольший диаметр труб вне основной пары)
        или None, если узел не тройник/крестовина или основную пару определить нельзя.
        Основная пара выбирается так же, как при рисовании: две трубы на одной прямой с наибольшим диаметром."""
        ducts = self.incident_ducts(node.id)
        if len(ducts) < 3:
            return None
        vecs: list[tuple[float, float]] = []
        for it in ducts:
            far = self._far_node(it, node)
            vx, vy = far.x_mm - node.x_mm, far.y_mm - node.y_mm
            ln = math.hypot(vx, vy)
            vecs.append((vx / ln, vy / ln) if ln > 1e-6 else (0.0, 0.0))
        best: tuple[int, int] | None = None
        best_key: tuple[float, float, float] | None = None
        for i in range(len(ducts)):
            for j in range(i + 1, len(ducts)):
                dot = vecs[i][0] * vecs[j][0] + vecs[i][1] * vecs[j][1]
                if dot > -0.94:
                    continue
                di = float(ducts[i].segment.diameter_mm)
                dj = float(ducts[j].segment.diameter_mm)
                key = (-max(di, dj), float((ducts[i].segment.id or 0) + (ducts[j].segment.id or 0)), dot)
                if best_key is None or key < best_key:
                    best_key = key
                    best = (i, j)
        if best is None:
            return None
        d_main = max(float(ducts[best[0]].segment.diameter_mm), float(ducts[best[1]].segment.diameter_mm))
        side = [
            float(ducts[k].segment.diameter_mm)
            for k in range(len(ducts))
            if k not in best
        ]
        d_side = max(side) if side else d_main
        in_main = ducts[best[0]] is d_item or ducts[best[1]] is d_item
        return (not in_main, d_main, d_side)
    def _plan_diameter_end(self, d_item: DuctGraphicsItem, node: NetworkNode, new_d: int) -> dict:
        """Что нужно сделать на одном конце участка при смене его диаметра на new_d.
        kind: none — ничего; insert — вставить переход на трубе рядом с коленом или за габаритом
        тройника/крестовины; promote — прямой стык становится переходом; keep — переход остаётся
        (пересчитать); revert — переход больше не нужен (диаметры сравнялись).
        """
        plan: dict = {
            "kind": "none",
            "node": node,
            "other_d": new_d,
            "occupy": 0.0,
            "offset": 0.0,
            "fitting": False,
        }
        if node.id is None:
            return plan
        # Любая труба у тройника или крестовины: переход за габаритом фитинга и за стенкой поперечной трубы
        if node.node_type in (NodeType.JUNCTION, NodeType.CROSS):
            info = self._fitting_pipe_info(node, d_item)
            if info is not None:
                is_branch, d_main, d_side = info
                old_d = int(d_item.segment.diameter_mm)
                plan["other_d"] = old_d
                if old_d == new_d:
                    return plan
                rlen = float(reducer_length_mm(old_d, new_d)[0])
                if is_branch:
                    # Ответвление: отступ от оси основной трубы — её радиус или высота фитинга
                    _fit_l, fit_h = self._fitting_dims_mm(node.node_type, d_main, float(old_d))
                    clear = max(d_main / 2.0, fit_h)
                else:
                    # Основной проход: отступ от центра — половина длины фитинга или радиус поперечной трубы
                    fit_l, _fit_h = self._fitting_dims_mm(node.node_type, d_main, d_side)
                    clear = max(fit_l / 2.0, d_side / 2.0)
                offset = clear + REDUCER_GAP_MM + rlen / 2.0
                plan["kind"] = "insert"
                plan["offset"] = offset
                plan["occupy"] = offset + rlen / 2.0
                plan["fitting"] = True
                return plan
        others = [it for it in self.incident_ducts(node.id) if it is not d_item]
        if len(others) != 1:
            return plan  # тройник, конец трубы и т.п.
        other = others[0]
        od = int(other.segment.diameter_mm)
        plan["other_d"] = od
        if node.node_type == NodeType.ELBOW:
            if od == new_d:
                return plan
            rlen = float(reducer_length_mm(od, new_d)[0])
            far_other = self._far_node(other, node)
            far_self = self._far_node(d_item, node)
            angle = detect_turn_angle_deg(
                (far_other.x_mm, far_other.y_mm),
                (node.x_mm, node.y_mm),
                (far_self.x_mm, far_self.y_mm),
            )
            trim = 0.0
            if angle >= 10.0:
                trim = float(elbow_length_mm(angle, od))
                if angle < 170.0:
                    radius = max(od * DEFAULT_ELBOW_RADIUS_RATIO, 60.0)
                    trim = max(trim, radius * math.tan(math.radians(angle / 2.0)))
            offset = trim + rlen / 2.0 + REDUCER_GAP_MM
            plan["kind"] = "insert"
            plan["offset"] = offset
            plan["occupy"] = offset + rlen / 2.0
            return plan
        if node.node_type == NodeType.DAMPER:
            if od == new_d:
                return plan
            rlen = float(reducer_length_mm(od, new_d)[0])
            offset = damper_half_length_mm(od) + rlen / 2.0 + REDUCER_GAP_MM
            plan["kind"] = "insert"
            plan["offset"] = offset
            plan["occupy"] = offset + rlen / 2.0
            return plan
        # Узел с ровно двумя трубами: свободный конец, переход или «соединение» (после разрезания трубы)
        if node.node_type in (NodeType.OPEN_END, NodeType.REDUCER, NodeType.JUNCTION):
            if od == new_d:
                if node.node_type == NodeType.REDUCER:
                    plan["kind"] = "revert"
                return plan
            if node.node_type == NodeType.REDUCER or self._is_straight_joint(node, d_item, other):
                rlen = float(reducer_length_mm(od, new_d)[0])
                plan["kind"] = "keep" if node.node_type == NodeType.REDUCER else "promote"
                plan["occupy"] = rlen / 2.0
            return plan
        return plan
    def _move_node_to(self, node: NetworkNode, xy: tuple[float, float]) -> None:
        """Переместить узел в точку xy и сохранить."""
        node.x_mm = round(xy[0], 2)
        node.y_mm = round(xy[1], 2)
        if self.on_update_node:
            self.on_update_node(node)
        self._rebuild_node_item(node)
    def _extend_free_end(
        self,
        n_start: NetworkNode,
        n_end: NetworkNode,
        a: tuple[float, float],
        b: tuple[float, float],
        need_mm: float,
    ) -> tuple[tuple[float, float], tuple[float, float]] | None:
        """Удлинить участок за счёт свободного конца (узел OPEN_END, к которому подходит только он).
        Возвращает новые концы (a, b) или None, если конец занят."""
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 1.0:
            return None
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        delta = math.ceil((need_mm - length) / 10.0) * 10.0
        if delta <= 0.0:
            return (a, b)
        if n_end.node_type == NodeType.OPEN_END and len(self.incident_ducts(n_end.id)) == 1:
            nb = (round(b[0] + ux * delta, 2), round(b[1] + uy * delta, 2))
            self._move_node_to(n_end, nb)
            return (a, nb)
        if n_start.node_type == NodeType.OPEN_END and len(self.incident_ducts(n_start.id)) == 1:
            na = (round(a[0] - ux * delta, 2), round(a[1] - uy * delta, 2))
            self._move_node_to(n_start, na)
            return (na, b)
        return None
    def _save_node(self, node: NetworkNode) -> None:
        if self.on_update_node:
            self.on_update_node(node)
        if node.id is not None:
            it = self._node_items.get(node.id)
            if it is not None:
                it.refresh_label()
    def _create_reducer_node(
        self,
        system_id: int,
        xy: tuple[float, float],
        d1: int,
        d2: int,
        color_hex: str,
    ) -> NetworkNode:
        fit = resolve_reducer_fitting(d1, d2, self.catalog_repo)
        node = NetworkNode(
            system_id=system_id,
            node_type=NodeType.REDUCER,
            x_mm=xy[0],
            y_mm=xy[1],
            fitting_catalog_id=fit.id if fit else None,
        )
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, color_hex)
        return node
    def sync_segment_section_reducers(self, d_item: DuctGraphicsItem) -> None:
        """Синхронизировать узлы переходов на концах участка при смене формы/размера сечения (ØD ↔ A×B)."""
        seg = d_item.segment
        for node in (d_item.start_node, d_item.end_node):
            if node.id is None:
                continue
            inc = self.incident_ducts(node.id)
            if len(inc) != 2:
                continue
            other = inc[0] if inc[1] is d_item else inc[1]
            diff_sig = other.segment.section_signature != seg.section_signature
            if diff_sig and node.node_type in (NodeType.OPEN_END, NodeType.JUNCTION):
                if self._is_straight_joint(node, d_item, other):
                    node.node_type = NodeType.REDUCER
                    node.fitting_catalog_id = None
                    self._save_node(node)
                    self._rebuild_node_item(node)
            elif not diff_sig and node.node_type == NodeType.REDUCER:
                node.node_type = NodeType.JUNCTION
                node.fitting_catalog_id = None
                self._save_node(node)
                self._rebuild_node_item(node)
        self.bump_topology()
        self.network_changed.emit()

    def change_segment_diameter(
        self,
        d_item: DuctGraphicsItem,
        new_d: int,
    ) -> tuple[str, DuctGraphicsItem | None]:
        """Сменить диаметр участка и поставить переходы на его концах.
        Возвращает (сообщение об ошибке или "", участок, который теперь нужно показывать в панели).
        При ошибке ничего не меняется.
        """
        old = d_item.segment
        new_d = int(new_d)
        if int(old.diameter_mm) == new_d:
            return ("", d_item)
        n_start, n_end = d_item.start_node, d_item.end_node
        if NodeType.SILENCER in (n_start.node_type, n_end.node_type):
            return (
                "Участок примыкает к глушителю, поэтому его диаметр менять нельзя.\n"
                "Удалите глушитель и поставьте нужный по диаметру.",
                None,
            )
        a, b = d_item.end_points()
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        plan_s = self._plan_diameter_end(d_item, n_start, new_d)
        plan_e = self._plan_diameter_end(d_item, n_end, new_d)
        occupy = float(plan_s["occupy"]) + float(plan_e["occupy"])
        extended = False
        if occupy > 0.0 and length < occupy + 50.0:
            need = occupy + 50.0
            near_fitting = bool(plan_s.get("fitting")) or bool(plan_e.get("fitting"))
            ext = None
            if near_fitting:
                # Труба у тройника/крестовины: если другой конец свободный — удлиняем участок
                ext = self._extend_free_end(n_start, n_end, a, b, need)
            if ext is None:
                if near_fitting:
                    return (
                        "Участок у тройника или крестовины слишком короткий для перехода: нужно не менее "
                        f"{need:.0f} мм, а есть {length:.0f} мм.\n"
                        "Другой конец участка занят, поэтому удлинить его автоматически нельзя.\n"
                        "Удлините участок вручную или оставьте прежний диаметр.",
                        None,
                    )
                return (
                    "Участок слишком короткий для переходов: нужно не менее "
                    f"{need:.0f} мм, а есть {length:.0f} мм.\n"
                    "Удлините участок или оставьте прежний диаметр.",
                    None,
                )
            a, b = ext
            length = math.hypot(b[0] - a[0], b[1] - a[1])
            extended = True
        sys_obj = self._systems_by_id.get(old.system_id)
        color = sys_obj.color_hex if sys_obj is not None else SUPPLY_COLOR_HEX
        reducers_count = 0
        # Узлы на концах, которые сами становятся переходом или перестают им быть
        for pl in (plan_s, plan_e):
            node: NetworkNode = pl["node"]
            kind = pl["kind"]
            if kind in ("promote", "keep"):
                fit = resolve_reducer_fitting(int(pl["other_d"]), new_d, self.catalog_repo)
                node.node_type = NodeType.REDUCER
                node.fitting_catalog_id = fit.id if fit else None
                self._save_node(node)
                if kind == "promote":
                    reducers_count += 1
            elif kind == "revert":
                node.node_type = NodeType.OPEN_END
                node.fitting_catalog_id = None
                self._save_node(node)
        insert_s = plan_s["kind"] == "insert"
        insert_e = plan_e["kind"] == "insert"
        if not insert_s and not insert_e:
            # Переходы на трубе не нужны: просто новый диаметр
            old.diameter_mm = new_d
            if self.on_create_segment:
                self.on_create_segment(old)
            d_item.update_geometry()
            self.network_changed.emit()
            if reducers_count:
                self.status_hint.emit(f"Диаметр изменён на Ø{new_d}, на стыке поставлен переход.")
            else:
                self.status_hint.emit(f"Диаметр участка изменён на Ø{new_d}.")
            return ("", d_item)
        # Нужно разрезать трубу: вставляем переходы рядом с коленами или за габаритом тройника/крестовины
        ux, uy = (b[0] - a[0]) / length, (b[1] - a[1]) / length
        nodes_seq: list[NetworkNode] = [n_start]
        points: list[tuple[float, float]] = [a]
        if insert_s:
            off = float(plan_s["offset"])
            pos = (round(a[0] + ux * off, 2), round(a[1] + uy * off, 2))
            r_s = self._create_reducer_node(old.system_id, pos, int(plan_s["other_d"]), new_d, color)
            nodes_seq.append(r_s)
            points.append(pos)
            reducers_count += 1
        if insert_e:
            off = float(plan_e["offset"])
            pos = (round(b[0] - ux * off, 2), round(b[1] - uy * off, 2))
            r_e = self._create_reducer_node(old.system_id, pos, int(plan_e["other_d"]), new_d, color)
            nodes_seq.append(r_e)
            points.append(pos)
            reducers_count += 1
        nodes_seq.append(n_end)
        points.append(b)
        pair_count = len(nodes_seq) - 1
        diameters: list[int] = []
        for i in range(pair_count):
            if i == 0 and insert_s:
                diameters.append(int(plan_s["other_d"]))
            elif i == pair_count - 1 and insert_e:
                diameters.append(int(plan_e["other_d"]))
            else:
                diameters.append(new_d)
        # Убрать старую трубу
        self.removeItem(d_item)
        if old.id is not None:
            self._duct_items.pop(old.id, None)
            if self.on_delete_segment:
                self.on_delete_segment(old.id)
        middle_seg: DuctSegment | None = None
        for i in range(pair_count):
            s_n, e_n = nodes_seq[i], nodes_seq[i + 1]
            p1, p2 = points[i], points[i + 1]
            is_middle = diameters[i] == new_d
            seg = DuctSegment(
                system_id=old.system_id,
                start_node_id=s_n.id or 0,
                end_node_id=e_n.id or 0,
                duct_catalog_id=old.duct_catalog_id,
                diameter_mm=diameters[i],
                length_mm=round(max(calc_segment_length_mm(p1, p2), 10.0), 1),
                roughness_mm=old.roughness_mm,
                flow_m3h=old.flow_m3h,
                zeta_extra=old.zeta_extra if is_middle else 0.0,
                start_port=old.start_port if i == 0 else None,
                end_port=old.end_port if i == pair_count - 1 else None,
            )
            if is_middle and middle_seg is None:
                middle_seg = seg
            if self.on_create_segment:
                self.on_create_segment(seg)
            self._add_duct_item(seg, s_n, e_n, color)
        self.network_changed.emit()
        msg = f"Диаметр изменён на Ø{new_d}, поставлено переходов: {reducers_count}."
        if extended:
            msg += f" Участок удлинён до {length:.0f} мм."
        self.status_hint.emit(msg)
        new_item = self._duct_items.get(middle_seg.id) if middle_seg is not None and middle_seg.id is not None else None
        return ("", new_item)
    # ------------------------------------------------------------------ общие помощники для вставки в трубу
    def _duct_under_point(self, px: float, py: float) -> DuctGraphicsItem | None:
        """Труба, рядом с которой отпустили элемент (самая близкая)."""
        best: DuctGraphicsItem | None = None
        best_dist = 0.0
        for d_item in self._duct_items.values():
            (ax, ay), (bx, by) = d_item.end_points()
            vx, vy = bx - ax, by - ay
            l2 = vx * vx + vy * vy
            if l2 < 1.0:
                continue
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
            dist = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
            reach = max(150.0, d_item.segment.diameter_mm / 2.0 + 100.0)
            if dist <= reach and (best is None or dist < best_dist):
                best = d_item
                best_dist = dist
        return best
    def _split_blocked(self, d_item: DuctGraphicsItem, proj: tuple[float, float]) -> bool:
        """Нельзя резать трубу в точке proj: рядом глушитель, дроссель, переход или бокс."""
        a, b = d_item.end_points()
        for end_node, end_pt in ((d_item.start_node, a), (d_item.end_node, b)):
            if end_node.node_type == NodeType.SILENCER:
                half = self.silencer_dims(end_node)[0] / 2.0
                if math.hypot(proj[0] - end_node.x_mm, proj[1] - end_node.y_mm) < half + 150.0:
                    return True
            elif end_node.node_type == NodeType.DAMPER:
                half = damper_half_length_mm(d_item.segment.diameter_mm)
                if math.hypot(proj[0] - end_node.x_mm, proj[1] - end_node.y_mm) < half + 120.0:
                    return True
            elif end_node.node_type == NodeType.REDUCER:
                rgeo = self.reducer_geometry(end_node)
                half = rgeo.length_mm / 2.0 if rgeo is not None else 0.0
                if math.hypot(proj[0] - end_node.x_mm, proj[1] - end_node.y_mm) < half + 150.0:
                    return True
            elif end_node.node_type in BOX_NODE_TYPES:
                if math.hypot(proj[0] - end_pt[0], proj[1] - end_pt[1]) < 200.0:
                    return True
        return False
    def _split_duct_at_node(
        self,
        d_item: DuctGraphicsItem,
        node: NetworkNode,
        split_xy: tuple[float, float],
        color_hex: str,
    ) -> tuple[DuctGraphicsItem | None, DuctGraphicsItem | None]:
        """Разрезать трубу узлом node (он уже создан и добавлен на сцену). Возвращает два новых участка."""
        old = d_item.segment
        n_start = d_item.start_node
        n_end = d_item.end_node
        a, b = d_item.end_points()
        self.removeItem(d_item)
        if old.id is not None:
            self._duct_items.pop(old.id, None)
            if self.on_delete_segment:
                self.on_delete_segment(old.id)
        len1 = calc_segment_length_mm(a, split_xy)
        len2 = calc_segment_length_mm(split_xy, b)
        seg_a = DuctSegment(
            system_id=old.system_id,
            start_node_id=n_start.id or 0,
            end_node_id=node.id or 0,
            duct_catalog_id=old.duct_catalog_id,
            diameter_mm=old.diameter_mm,
            length_mm=round(max(len1, 10.0), 1),
            roughness_mm=old.roughness_mm,
            flow_m3h=old.flow_m3h,
            zeta_extra=old.zeta_extra,
            start_port=old.start_port,
            duct_shape=old.duct_shape,
            rect_width_mm=old.rect_width_mm,
            rect_height_mm=old.rect_height_mm,
        )
        seg_b = DuctSegment(
            system_id=old.system_id,
            start_node_id=node.id or 0,
            end_node_id=n_end.id or 0,
            duct_catalog_id=old.duct_catalog_id,
            diameter_mm=old.diameter_mm,
            length_mm=round(max(len2, 10.0), 1),
            roughness_mm=old.roughness_mm,
            flow_m3h=old.flow_m3h,
            end_port=old.end_port,
            duct_shape=old.duct_shape,
            rect_width_mm=old.rect_width_mm,
            rect_height_mm=old.rect_height_mm,
        )
        for seg, s_n, e_n in ((seg_a, n_start, node), (seg_b, node, n_end)):
            if self.on_create_segment:
                self.on_create_segment(seg)
            self._add_duct_item(seg, s_n, e_n, color_hex)
        item_a = self._duct_items.get(seg_a.id) if seg_a.id is not None else None
        item_b = self._duct_items.get(seg_b.id) if seg_b.id is not None else None
        return (item_a, item_b)
    def _remove_node_only(self, node: NetworkNode) -> None:
        """Убрать узел, к которому не подходит ни одна труба."""
        if node.id is None:
            return
        it = self._node_items.pop(node.id, None)
        if it is not None:
            self.removeItem(it)
        if self.on_delete_node:
            self.on_delete_node(node.id)
    # ------------------------------------------------------------------ тройник и крестовина из библиотеки
    @staticmethod
    def _branch_length_mm(diameter_mm: float) -> float:
        """Длина бокового патрубка от оси трубы: 300 мм, у больших диаметров больше,
        чтобы патрубок выходил за стенку основной трубы."""
        need = math.ceil((float(diameter_mm) / 2.0 + 150.0) / 10.0) * 10.0
        return max(TEE_BRANCH_LENGTH_MM, float(need))
    def _drop_tee(self, pos: QPointF) -> bool:
        """Поставить тройник на трубу под курсором: боковой патрубок 300 мм под 90°. True — поставлен."""
        px, py = pos.x(), pos.y()
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit("Тройник нужно перетащить прямо на воздуховод.")
            return False
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        diam = float(old.diameter_mm)
        half_fit = self._fitting_dims_mm(NodeType.JUNCTION, diam, diam)[0] / 2.0
        s_min = self._fitting_end_margin_mm(d_item.start_node, diam, half_fit)
        s_max = length - self._fitting_end_margin_mm(d_item.end_node, diam, half_fit)
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для тройника: нужно не менее {s_min + (length - s_max):.0f} мм, "
                f"а есть {length:.0f} мм."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить тройник: рядом глушитель, переход или оборудование."
            )
            return False
        # Сторона бокового патрубка: по положению курсора относительно трубы
        nx, ny = -uy, ux
        off = (px - ax) * nx + (py - ay) * ny
        sign = 1.0 if off >= 0.0 else -1.0
        branch_len = self._branch_length_mm(diam)
        ex = round(cx + nx * sign * branch_len, 2)
        ey = round(cy + ny * sign * branch_len, 2)
        tee_fit = None
        if self.catalog_repo is not None:
            tees = self.catalog_repo.list_fittings(FittingKind.TEE, old.diameter_mm)
            tee_fit = tees[0] if tees else None
        color = sys_obj.color_hex
        junction = NetworkNode(
            system_id=sys_obj.id,
            node_type=NodeType.JUNCTION,
            x_mm=cx,
            y_mm=cy,
            fitting_catalog_id=tee_fit.id if tee_fit else None,
        )
        if self.on_create_node:
            self.on_create_node(junction)
        self._add_node_item(junction, color)
        self._split_duct_at_node(d_item, junction, (cx, cy), color)
        end_node = NetworkNode(
            system_id=sys_obj.id,
            node_type=NodeType.OPEN_END,
            x_mm=ex,
            y_mm=ey,
        )
        if self.on_create_node:
            self.on_create_node(end_node)
        self._add_node_item(end_node, color)
        branch = DuctSegment(
            system_id=sys_obj.id,
            start_node_id=junction.id or 0,
            end_node_id=end_node.id or 0,
            duct_catalog_id=old.duct_catalog_id,
            diameter_mm=old.diameter_mm,
            length_mm=branch_len,
            roughness_mm=old.roughness_mm,
            duct_shape=old.duct_shape,
            rect_width_mm=old.rect_width_mm,
            rect_height_mm=old.rect_height_mm,
        )
        if self.on_create_segment:
            self.on_create_segment(branch)
        self._add_duct_item(branch, junction, end_node, color)
        self.network_changed.emit()
        self.status_hint.emit(
            f"Поставлен тройник Ø{old.diameter_mm}, боковой патрубок {branch_len:.0f} мм. "
            "Продолжите трассу инструментом «Приток» или «Вытяжка» от его конца."
        )
        return True
    def _drop_cross(self, pos: QPointF) -> bool:
        """Поставить крестовину на трубу под курсором: два боковых патрубка под 90° в обе стороны."""
        px, py = pos.x(), pos.y()
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit("Крестовину нужно перетащить прямо на воздуховод.")
            return False
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        diam = float(old.diameter_mm)
        half_fit = self._fitting_dims_mm(NodeType.CROSS, diam, diam)[0] / 2.0
        s_min = self._fitting_end_margin_mm(d_item.start_node, diam, half_fit)
        s_max = length - self._fitting_end_margin_mm(d_item.end_node, diam, half_fit)
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для крестовины: нужно не менее {s_min + (length - s_max):.0f} мм, "
                f"а есть {length:.0f} мм."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить крестовину: рядом глушитель, переход или оборудование."
            )
            return False
        nx, ny = -uy, ux
        branch_len = self._branch_length_mm(diam)
        color = sys_obj.color_hex
        # В справочнике фасонных частей крестовины нет, поэтому fitting_catalog_id = None
        cross = NetworkNode(
            system_id=sys_obj.id,
            node_type=NodeType.CROSS,
            x_mm=cx,
            y_mm=cy,
            fitting_catalog_id=None,
        )
        if self.on_create_node:
            self.on_create_node(cross)
        self._add_node_item(cross, color)
        self._split_duct_at_node(d_item, cross, (cx, cy), color)
        for sign in (1.0, -1.0):
            ex = round(cx + nx * sign * branch_len, 2)
            ey = round(cy + ny * sign * branch_len, 2)
            end_node = NetworkNode(
                system_id=sys_obj.id,
                node_type=NodeType.OPEN_END,
                x_mm=ex,
                y_mm=ey,
            )
            if self.on_create_node:
                self.on_create_node(end_node)
            self._add_node_item(end_node, color)
            branch = DuctSegment(
                system_id=sys_obj.id,
                start_node_id=cross.id or 0,
                end_node_id=end_node.id or 0,
                duct_catalog_id=old.duct_catalog_id,
                diameter_mm=old.diameter_mm,
                length_mm=branch_len,
                roughness_mm=old.roughness_mm,
                duct_shape=old.duct_shape,
                rect_width_mm=old.rect_width_mm,
                rect_height_mm=old.rect_height_mm,
            )
            if self.on_create_segment:
                self.on_create_segment(branch)
            self._add_duct_item(branch, cross, end_node, color)
        self.network_changed.emit()
        self.status_hint.emit(
            f"Поставлена крестовина Ø{old.diameter_mm}, боковые патрубки по {branch_len:.0f} мм. "
            "Продолжите трассу инструментом «Приток» или «Вытяжка» от их концов."
        )
        return True
    # ------------------------------------------------------------------ переход из библиотеки
    def _drop_reducer(self, pos: QPointF) -> bool:
        """Поставить переход на трубу: дальше по ходу воздуха диаметр следующий меньший из каталога."""
        px, py = pos.x(), pos.y()
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit("Переход нужно перетащить прямо на воздуховод.")
            return False
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        d_old = int(old.diameter_mm)
        smaller = [int(x) for x in STANDARD_ROUND_DIAMETERS_MM if int(x) < d_old]
        if not smaller:
            self.status_hint.emit(f"У трубы уже наименьший диаметр Ø{d_old}, переход вниз поставить нельзя.")
            return False
        d_new = max(smaller)
        rlen = float(reducer_length_mm(d_old, d_new)[0])
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        s_min = self._end_margin_mm(d_item.start_node, float(d_old)) + rlen / 2.0
        s_max = length - self._end_margin_mm(d_item.end_node, float(d_old)) - rlen / 2.0
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для перехода: нужно не менее {s_min + (length - s_max):.0f} мм, "
                f"а есть {length:.0f} мм."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить переход: рядом глушитель, другой переход или оборудование."
            )
            return False
        downstream_is_end = self.flow_sign(old) >= 0
        color = sys_obj.color_hex
        node = self._create_reducer_node(old.system_id, (cx, cy), d_old, d_new, color)
        item_a, item_b = self._split_duct_at_node(d_item, node, (cx, cy), color)
        target = item_b if downstream_is_end else item_a
        if target is None:
            self.network_changed.emit()
            return True
        err, _shown = self.change_segment_diameter(target, d_new)
        if err:
            # Откат: убираем узел и склеиваем трубу обратно
            nit = self._node_items.get(node.id) if node.id is not None else None
            if nit is not None:
                self._remove_silencer_merge(nit)
            self.network_changed.emit()
            self.status_hint.emit(err.replace("\n", " "))
            return False
        self.network_changed.emit()
        self.status_hint.emit(
            f"Поставлен переход Ø{d_old}/Ø{d_new}. Диаметр дальше можно изменить в «Свойствах»."
        )
        return True

    def _drop_rect_round_reducer(self, pos: QPointF) -> bool:
        """Поставить переход «плоская ↔ круглая труба» на воздуховод (прямоугольный -> круглый или наоборот)."""
        px, py = pos.x(), pos.y()
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit("Переход «плоская ↔ круглая труба» нужно перетащить прямо на воздуховод.")
            return False
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        w_cur = old.plan_width_mm
        rlen = 200.0
        s_min = self._end_margin_mm(d_item.start_node, w_cur) + rlen / 2.0
        s_max = length - self._end_margin_mm(d_item.end_node, w_cur) - rlen / 2.0
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для перехода прям.↔кругл.: нужно не менее {s_min + (length - s_max):.0f} мм, "
                f"а есть {length:.0f} мм."
            )
            return False
        s_c = round(((px - ax) * ux + (py - ay) * uy) / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить переход: рядом глушитель, другой переход или оборудование."
            )
            return False

        downstream_is_end = self.flow_sign(old) >= 0
        color = sys_obj.color_hex
        old_lbl = old.section_label
        if old.is_rect:
            # Подбираем ближайший стандартный круглый диаметр по эквивалентной площади
            eq_d = old.area_equivalent_diameter_mm
            d_target = min((int(d) for d in STANDARD_ROUND_DIAMETERS_MM), key=lambda d: abs(d - eq_d))
            node = self._create_reducer_node(old.system_id, (cx, cy), int(old.rect_width_mm), d_target, color)
            item_a, item_b = self._split_duct_at_node(d_item, node, (cx, cy), color)
            target = item_b if downstream_is_end else item_a
            if target is not None:
                target.segment.duct_shape = DuctShape.ROUND
                target.segment.rect_width_mm = 0
                target.segment.rect_height_mm = 0
                target.segment.diameter_mm = d_target
                if self.on_create_segment:
                    self.on_create_segment(target.segment)
                self.sync_segment_section_reducers(target)
                new_lbl = f"Ø{d_target}"
            else:
                new_lbl = f"Ø{d_target}"
        else:
            # Из круглой трубы -> в плоскую прямоугольную трубу A×B
            rw, rh = default_radial_flange_for_diameter(int(old.diameter_mm))
            node = self._create_reducer_node(old.system_id, (cx, cy), int(old.diameter_mm), rw, color)
            item_a, item_b = self._split_duct_at_node(d_item, node, (cx, cy), color)
            target = item_b if downstream_is_end else item_a
            if target is not None:
                target.segment.duct_shape = DuctShape.RECT
                target.segment.rect_width_mm = rw
                target.segment.rect_height_mm = rh
                target.segment.diameter_mm = max(50, round(target.segment.hydraulic_diameter_mm))
                if self.on_create_segment:
                    self.on_create_segment(target.segment)
                self.sync_segment_section_reducers(target)
            new_lbl = f"{rw}×{rh}"

        self.bump_topology()
        nit = self._node_items.get(node.id) if node.id is not None else None
        if nit is not None:
            nit.refresh_label()
        self._refresh_callouts()
        self.network_changed.emit()
        self.status_hint.emit(
            f"Поставлен переход {old_lbl} → {new_lbl}. Точные размеры сечения можно изменить в «Свойствах»."
        )
        return True
    # ------------------------------------------------------------------ вентилятор на трубе
    def _drop_inline_fan(self, fan, d_item: DuctGraphicsItem, pos: QPointF) -> bool:
        """Поставить вентилятор посреди трубы (труба режется). Прежний вентилятор системы снимается."""
        px, py = pos.x(), pos.y()
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        diam = float(old.diameter_mm)
        s_min = self._end_margin_mm(d_item.start_node, diam) + FAN_INLINE_HALF_MM
        s_max = length - self._end_margin_mm(d_item.end_node, diam) - FAN_INLINE_HALF_MM
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для вентилятора: нужно не менее {s_min + (length - s_max):.0f} мм, "
                f"а есть {length:.0f} мм."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить вентилятор: рядом глушитель, переход или оборудование."
            )
            return False
        # Вентилятор системы один: прежний снимается (переносится)
        existing_fan = next(
            (
                it.node
                for it in self._node_items.values()
                if it.node.system_id == sys_obj.id and it.node.node_type == NodeType.FAN
            ),
            None,
        )
        if existing_fan is not None:
            n_ducts = len(self.incident_ducts(existing_fan.id))
            if n_ducts == 0:
                self._remove_node_only(existing_fan)
            else:
                existing_fan.node_type = NodeType.JUNCTION if n_ducts >= 3 else NodeType.OPEN_END
                existing_fan.fan_catalog_id = None
                existing_fan.label = ""
                self._save_node(existing_fan)
        node = NetworkNode(
            system_id=sys_obj.id,
            node_type=NodeType.FAN,
            x_mm=cx,
            y_mm=cy,
            fan_catalog_id=fan.id,
            flow_m3h=float(fan.max_flow_m3h or 0.0),
            label=f"{sys_obj.code} ({fan.model_name})",
        )
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, sys_obj.color_hex)
        self._split_duct_at_node(d_item, node, (cx, cy), sys_obj.color_hex)
        sys_obj.fan_catalog_id = fan.id
        if self.on_update_system:
            self.on_update_system(sys_obj)
        self.network_changed.emit()
        self.status_hint.emit(
            f"Вентилятор {fan.model_name} установлен на трубе системы {sys_obj.code}."
        )
        return True
    # ------------------------------------------------------------------ глушители и решётки
    def terminal_item(self, node: NetworkNode) -> TerminalCatalogItem | None:
        """Запись справочника для узла-воздухораспределителя (диффузора / решётки)."""
        tid = node.terminal_catalog_id
        if tid is None or self.catalog_repo is None:
            return None
        if tid not in self._terminal_cache:
            self._terminal_cache[tid] = self.catalog_repo.get_terminal(tid)
        return self._terminal_cache[tid]

    def silencer_item(self, node: NetworkNode) -> SilencerCatalogItem | None:
        """Запись справочника для узла-глушителя (None, если не найдена)."""
        sid = node.silencer_catalog_id
        if sid is None or self.catalog_repo is None:
            return None
        if sid not in self._silencer_cache:
            self._silencer_cache[sid] = self.catalog_repo.get_silencer(sid)
        return self._silencer_cache[sid]
    def silencer_dims(self, node: NetworkNode) -> tuple[float, float]:
        """(длина, диаметр присоединения) глушителя в мм."""
        info = self.silencer_item(node)
        if info is None:
            return (900.0, 160.0)
        return (float(info.length_mm), float(info.connection_diameter_mm))
    def _point_in_silencer(self, x_mm: float, y_mm: float) -> bool:
        """Попадает ли точка в зону глушителя (с небольшим запасом)."""
        for it in self._node_items.values():
            if it.node.node_type != NodeType.SILENCER:
                continue
            length, diam = self.silencer_dims(it.node)
            ux, uy = it.silencer_axis()
            dx = x_mm - it.node.x_mm
            dy = y_mm - it.node.y_mm
            along = abs(dx * ux + dy * uy)
            across = abs(-dx * uy + dy * ux)
            if along <= length / 2.0 + 100.0 and across <= diam * 0.65 + 100.0:
                return True
        return False
    def _end_margin_mm(self, node: NetworkNode, diameter_mm: float) -> float:
        """Свободная длина трубы, которую нужно оставить у конца участка рядом с узлом."""
        if node.node_type == NodeType.SILENCER:
            return self.silencer_dims(node)[0] / 2.0 + 100.0
        if node.node_type == NodeType.DAMPER:
            return damper_half_length_mm(diameter_mm) + 80.0
        if node.node_type in BOX_NODE_TYPES:
            return 100.0  # труба уже кончается на краю бокса
        if node.node_type in (NodeType.FAN, NodeType.TERMINAL, NodeType.OPEN_END):
            return 60.0
        if node.node_type == NodeType.REDUCER:
            geo = self.reducer_geometry(node)
            if geo is not None:
                return geo.length_mm / 2.0 + 100.0
        return diameter_mm + 60.0  # колено, тройник, переход без геометрии

    # ------------------------------------------------------------------ дроссель-клапаны и отводы из библиотеки
    def _drop_damper(self, pos: QPointF) -> bool:
        """Вставить круглый дроссель-клапан на прямой участок воздуховода под курсором."""
        px, py = pos.x(), pos.y()
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit("Дроссель-клапан нужно перетащить прямо на воздуховод.")
            return False
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        diam = float(old.diameter_mm)
        half = damper_half_length_mm(diam)
        s_min = self._end_margin_mm(d_item.start_node, diam) + half
        s_max = length - self._end_margin_mm(d_item.end_node, diam) - half
        if s_max < s_min:
            need = 2.0 * half + self._end_margin_mm(d_item.start_node, diam) + self._end_margin_mm(d_item.end_node, diam)
            self.status_hint.emit(
                f"Участок слишком короткий для дроссель-клапана: нужно не менее {need:.0f} мм, а есть {length:.0f} мм."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit(
                "Здесь нельзя поставить дроссель-клапан: рядом глушитель, переход или другое оборудование."
            )
            return False
        color = sys_obj.color_hex
        count = sum(1 for it in self._node_items.values() if it.node.node_type == NodeType.DAMPER) + 1
        node = NetworkNode(
            system_id=old.system_id,
            node_type=NodeType.DAMPER,
            x_mm=cx,
            y_mm=cy,
            rotation_deg=round(math.degrees(math.atan2(uy, ux)), 1),
            damper_angle_deg=0.0,
            label=f"ДК{count}",
        )
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, color)
        self._split_duct_at_node(d_item, node, (cx, cy), color)
        self.network_changed.emit()
        self.status_hint.emit(
            f"Установлен дроссель-клапан РВК-{old.diameter_mm} ({node.label}). "
            "Угол поворота заслонки настраивается в «Свойствах элемента»."
        )
        return True

    def _subtree_is_anchored(self, nodes: list[NetworkNode]) -> bool:
        """True, если поддерево содержит вентилятор или примыкает к стационарному боксу."""
        for n in nodes:
            if n.node_type == NodeType.FAN or n.node_type in BOX_NODE_TYPES:
                return True
            for d_it in self.incident_ducts(n.id):
                other = d_it.end_node if d_it.start_node.id == n.id else d_it.start_node
                if other.node_type in BOX_NODE_TYPES:
                    return True
        return False

    def _rotate_nodes_around(
        self,
        nodes: list[NetworkNode],
        pivot: tuple[float, float],
        delta_rad: float,
    ) -> None:
        """Повернуть поддерево узлов вокруг точки pivot на угол delta_rad (рад) и обновить графику."""
        cos_a = math.cos(delta_rad)
        sin_a = math.sin(delta_rad)
        delta_deg = math.degrees(delta_rad)
        px, py = pivot
        for it in self._duct_items.values():
            it.prepareGeometryChange()
        ids: set[int] = set()
        for n in nodes:
            dx = n.x_mm - px
            dy = n.y_mm - py
            n.x_mm = round(px + dx * cos_a - dy * sin_a, 2)
            n.y_mm = round(py + dx * sin_a + dy * cos_a, 2)
            if n.node_type in (NodeType.DAMPER, NodeType.SILENCER):
                n.rotation_deg = round((float(n.rotation_deg or 0.0) + delta_deg) % 360.0, 1)
            if n.id is not None:
                ids.add(n.id)
            if self.on_update_node:
                self.on_update_node(n)
            self._rebuild_node_item(n)
        self.topology_version += 1
        for d in self._duct_items.values():
            if d.segment.start_node_id in ids or d.segment.end_node_id in ids:
                new_len = round(max(self._seg_length_mm(d.segment, d.start_node, d.end_node), 10.0), 1)
                if abs(new_len - d.segment.length_mm) > 0.05:
                    d.segment.length_mm = new_len
                    if self.on_create_segment:
                        self.on_create_segment(d.segment)
                d.update_geometry()

    def _drop_elbow_on_free_end(self, end_node: NetworkNode, angle_deg: int, px: float, py: float) -> bool:
        """Превратить свободный конец трубы OPEN_END в отвод angle_deg° с выпускным патрубком."""
        ducts = self.incident_ducts(end_node.id)
        if len(ducts) != 1:
            return False
        d_item = ducts[0]
        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        a, b = d_item.end_points()
        prev_pt = a if d_item.end_node.id == end_node.id else b
        end_pt = (end_node.x_mm, end_node.y_mm)
        seg_len = math.hypot(end_pt[0] - prev_pt[0], end_pt[1] - prev_pt[1])
        if seg_len < 1.0:
            return False
        ux, uy = (end_pt[0] - prev_pt[0]) / seg_len, (end_pt[1] - prev_pt[1]) / seg_len
        nx, ny = -uy, ux
        off = (px - end_pt[0]) * nx + (py - end_pt[1]) * ny
        sign = (1.0 if off >= 0.0 else -1.0) if abs(off) > 5.0 else 1.0
        rot_rad = math.radians(sign * float(angle_deg))
        vx = ux * math.cos(rot_rad) - uy * math.sin(rot_rad)
        vy = ux * math.sin(rot_rad) + uy * math.cos(rot_rad)
        diam = int(old.diameter_mm)
        stub_len = max(400.0, math.ceil((elbow_length_mm(angle_deg, diam) + 250.0) / 50.0) * 50.0)
        fit = resolve_elbow_fitting(float(angle_deg), diam, self.catalog_repo)
        end_node.node_type = NodeType.ELBOW
        end_node.fitting_catalog_id = fit.id if fit else None
        self._save_node(end_node)
        self._rebuild_node_item(end_node)

        ex = round(end_pt[0] + vx * stub_len, 2)
        ey = round(end_pt[1] + vy * stub_len, 2)
        new_end = NetworkNode(
            system_id=sys_obj.id,
            node_type=NodeType.OPEN_END,
            x_mm=ex,
            y_mm=ey,
        )
        if self.on_create_node:
            self.on_create_node(new_end)
        self._add_node_item(new_end, sys_obj.color_hex)
        stub_seg = DuctSegment(
            system_id=sys_obj.id,
            start_node_id=end_node.id or 0,
            end_node_id=new_end.id or 0,
            duct_catalog_id=old.duct_catalog_id,
            diameter_mm=diam,
            length_mm=stub_len,
            roughness_mm=old.roughness_mm,
            duct_shape=old.duct_shape,
            rect_width_mm=old.rect_width_mm,
            rect_height_mm=old.rect_height_mm,
        )
        if self.on_create_segment:
            self.on_create_segment(stub_seg)
        self._add_duct_item(stub_seg, end_node, new_end, sys_obj.color_hex)
        self.network_changed.emit()
        self.status_hint.emit(
            f"Добавлен отвод {angle_deg}° Ø{diam} (КО-У-{angle_deg}-{diam}), выпуск {stub_len:.0f} мм."
        )
        return True

    def _drop_elbow(self, angle_deg: int, pos: QPointF) -> bool:
        """Поставить отвод 15°/30°/45°/60°/90° на конец трубы, на существующий отвод или на участок."""
        px, py = pos.x(), pos.y()
        # 1. Свободный конец трубы рядом с курсором
        best_open: NetworkNode | None = None
        best_open_d = 350.0
        for it in self._node_items.values():
            n = it.node
            if n.node_type == NodeType.OPEN_END and len(self.incident_ducts(n.id)) == 1:
                dist = math.hypot(n.x_mm - px, n.y_mm - py)
                if dist <= best_open_d:
                    best_open_d = dist
                    best_open = n
        if best_open is not None:
            return self._drop_elbow_on_free_end(best_open, angle_deg, px, py)

        # 2. Существующий отвод рядом с курсором — меняем угол поворота
        for it in list(self._node_items.values()):
            n = it.node
            if n.node_type != NodeType.ELBOW or math.hypot(n.x_mm - px, n.y_mm - py) > 250.0:
                continue
            ducts = self.incident_ducts(n.id)
            if len(ducts) != 2:
                continue
            d0, d1 = ducts
            # Подвижная сторона (свободная от вентилятора и стационарных боксов)
            f0, f1 = self._far_node(d0, n), self._far_node(d1, n)
            c1 = self._far_component(n, d1, f1) if f1.node_type not in BOX_NODE_TYPES else None
            c0 = self._far_component(n, d0, f0) if f0.node_type not in BOX_NODE_TYPES else None
            c1_free = c1 is not None and not self._subtree_is_anchored(c1)
            c0_free = c0 is not None and not self._subtree_is_anchored(c0)
            if c1_free:
                fixed_d, mov_far, comp = d0, f1, c1
            elif c0_free:
                fixed_d, mov_far, comp = d1, f0, c0
            elif c1 is not None:
                fixed_d, mov_far, comp = d0, f1, c1
            elif c0 is not None:
                fixed_d, mov_far, comp = d1, f0, c0
            else:
                continue
            a_f, b_f = fixed_d.end_points()
            prev_pt = a_f if fixed_d.end_node.id == n.id else b_f
            in_rad = math.atan2(n.y_mm - prev_pt[1], n.x_mm - prev_pt[0])
            cur_out_rad = math.atan2(mov_far.y_mm - n.y_mm, mov_far.x_mm - n.x_mm)
            cur_turn = math.atan2(math.sin(cur_out_rad - in_rad), math.cos(cur_out_rad - in_rad))
            sign = 1.0 if cur_turn >= 0.0 else -1.0
            want_out_rad = in_rad + sign * math.radians(float(angle_deg))
            delta_rad = want_out_rad - cur_out_rad
            diam = max(int(d0.segment.diameter_mm), int(d1.segment.diameter_mm))
            fit = resolve_elbow_fitting(float(angle_deg), diam, self.catalog_repo)
            n.fitting_catalog_id = fit.id if fit else None
            self._save_node(n)
            self._rotate_nodes_around(comp, (n.x_mm, n.y_mm), delta_rad)
            self.network_changed.emit()
            self.status_hint.emit(f"Угол отвода изменён на {angle_deg}° (КО-У-{angle_deg}-{diam}).")
            return True

        # 3. Прямой участок трубы под курсором — режем трубу и поворачиваем свободную часть трассы
        d_item = self._duct_under_point(px, py)
        if d_item is None:
            self.status_hint.emit(
                f"Отвод {angle_deg}° перетащите на свободный конец воздуховода или на прямой участок трубы."
            )
            return False
        for cand_end in (d_item.start_node, d_item.end_node):
            if (
                cand_end.node_type == NodeType.OPEN_END
                and len(self.incident_ducts(cand_end.id)) == 1
                and math.hypot(cand_end.x_mm - px, cand_end.y_mm - py) <= 300.0
            ):
                return self._drop_elbow_on_free_end(cand_end, angle_deg, px, py)

        old = d_item.segment
        sys_obj = self._systems_by_id.get(old.system_id)
        if sys_obj is None or sys_obj.id is None:
            return False
        (ax, ay), (bx, by) = d_item.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        diam = int(old.diameter_mm)
        trim_need = float(elbow_length_mm(angle_deg, diam)) + 80.0
        s_min = max(self._end_margin_mm(d_item.start_node, float(diam)), trim_need)
        s_max = length - max(self._end_margin_mm(d_item.end_node, float(diam)), trim_need)
        if s_max < s_min:
            self.status_hint.emit(
                f"Участок слишком короткий для врезки отвода {angle_deg}°: перетащите отвод на конец трубы."
            )
            return False
        s_c = round(((px - ax) * ux + (py - ay) * uy) / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        if self._split_blocked(d_item, (cx, cy)):
            self.status_hint.emit("Здесь нельзя поставить отвод: рядом другое оборудование или переход.")
            return False

        # Определяем, какой конец участка можно повернуть (не закреплён на боксе/петле)
        n_start, n_end = d_item.start_node, d_item.end_node
        end_ok = n_end.node_type not in BOX_NODE_TYPES and n_end.node_type != NodeType.FAN
        start_ok = n_start.node_type not in BOX_NODE_TYPES and n_start.node_type != NodeType.FAN
        if not end_ok and not start_ok:
            self.status_hint.emit(
                "Оба конца участка закреплены на оборудовании/вентиляторе: перетащите отвод на свободный конец трассы."
            )
            return False

        fit = resolve_elbow_fitting(float(angle_deg), diam, self.catalog_repo)
        elbow = NetworkNode(
            system_id=old.system_id,
            node_type=NodeType.ELBOW,
            x_mm=cx,
            y_mm=cy,
            fitting_catalog_id=fit.id if fit else None,
        )
        if self.on_create_node:
            self.on_create_node(elbow)
        self._add_node_item(elbow, sys_obj.color_hex)
        item_a, item_b = self._split_duct_at_node(d_item, elbow, (cx, cy), sys_obj.color_hex)
        if item_a is None or item_b is None:
            return False

        prefer_b = self.flow_sign(old) >= 0
        raw_candidates = [(item_a, item_b, n_end), (item_b, item_a, n_start)] if prefer_b else [(item_b, item_a, n_start), (item_a, item_b, n_end)]
        comp = None
        fixed_item = item_a
        fallback_choice: tuple[DuctGraphicsItem, list[NetworkNode]] | None = None
        for fix_it, mov_it, mov_node in raw_candidates:
            if mov_node.node_type in BOX_NODE_TYPES or mov_node.node_type == NodeType.FAN:
                continue
            c = self._far_component(elbow, mov_it, mov_node)
            if c is None:
                continue
            if not self._subtree_is_anchored(c):
                comp = c
                fixed_item = fix_it
                break
            if fallback_choice is None:
                fallback_choice = (fix_it, c)
        if comp is None and fallback_choice is not None:
            fixed_item, comp = fallback_choice
        if comp is None:
            nit = self._node_items.get(elbow.id) if elbow.id is not None else None
            if nit is not None:
                self._remove_silencer_merge(nit)
            self.status_hint.emit("Не удалось повернуть участок (замкнутый контур или оборудование).")
            return False

        fa, fb = fixed_item.end_points()
        prev_pt = fa if fixed_item.end_node.id == elbow.id else fb
        in_ux, in_uy = cx - prev_pt[0], cy - prev_pt[1]
        in_len = math.hypot(in_ux, in_uy)
        in_ux, in_uy = (in_ux / in_len, in_uy / in_len) if in_len > 1e-6 else (ux, uy)
        nx, ny = -in_uy, in_ux
        off = (px - cx) * nx + (py - cy) * ny
        sign = (1.0 if off >= 0.0 else -1.0) if abs(off) > 5.0 else 1.0
        self._rotate_nodes_around(comp, (cx, cy), math.radians(sign * float(angle_deg)))
        self.network_changed.emit()
        self.status_hint.emit(f"Вставлен отвод {angle_deg}° Ø{diam} (КО-У-{angle_deg}-{diam}).")
        return True
    def _seg_length_mm(self, seg: DuctSegment, start_node: NetworkNode, end_node: NetworkNode) -> float:
        """Длина трубы между фактическими концами (у бокса — по его краю)."""
        a, b = segment_end_points(start_node, end_node, seg.start_port, seg.end_port)
        return calc_segment_length_mm(a, b)
    @staticmethod
    def _port_at(seg: DuctSegment, node_id: int | None) -> UnitPort | None:
        """Патрубок, к которому участок подходит у указанного узла."""
        return seg.start_port if seg.start_node_id == node_id else seg.end_port
    def _drop_silencer(self, catalog_id: int, pos: QPointF) -> bool:
        """Вставить глушитель в трубу под курсором. True — если вставлен."""
        if self.catalog_repo is None:
            return False
        sil = self.catalog_repo.get_silencer(catalog_id)
        if sil is None:
            return False
        px, py = pos.x(), pos.y()
        # Труба под курсором
        best: DuctGraphicsItem | None = None
        best_dist = 0.0
        for d_item in self._duct_items.values():
            (ax, ay), (bx, by) = d_item.end_points()
            vx, vy = bx - ax, by - ay
            l2 = vx * vx + vy * vy
            if l2 < 1.0:
                continue
            t = max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / l2))
            dist = math.hypot(px - (ax + t * vx), py - (ay + t * vy))
            reach = max(150.0, d_item.segment.diameter_mm / 2.0 + 100.0)
            if dist <= reach and (best is None or dist < best_dist):
                best = d_item
                best_dist = dist
        if best is None:
            self.status_hint.emit("Глушитель нужно перетащить прямо на воздуховод.")
            return False
        old_seg = best.segment
        if old_seg.diameter_mm != sil.connection_diameter_mm:
            self.status_hint.emit(
                f"Диаметр трубы Ø{old_seg.diameter_mm}, а глушителя Ø{sil.connection_diameter_mm}. "
                "Выберите глушитель того же диаметра."
            )
            return False
        n_start = best.start_node
        n_end = best.end_node
        (ax, ay), (bx, by) = best.end_points()
        length = math.hypot(bx - ax, by - ay)
        if length < 1.0:
            return False
        ux, uy = (bx - ax) / length, (by - ay) / length
        sil_len = float(sil.length_mm)
        m_start = self._end_margin_mm(n_start, float(old_seg.diameter_mm))
        m_end = self._end_margin_mm(n_end, float(old_seg.diameter_mm))
        s_min = m_start + sil_len / 2.0
        s_max = length - m_end - sil_len / 2.0
        if s_max < s_min:
            need = sil_len + m_start + m_end
            self.status_hint.emit(
                f"Участок слишком короткий для глушителя: нужно не менее {need:.0f} мм, "
                f"а есть {length:.0f} мм (рядом колено, тройник или другое оборудование)."
            )
            return False
        s_c = (px - ax) * ux + (py - ay) * uy
        s_c = round(s_c / 10.0) * 10.0
        s_c = max(s_min, min(s_max, s_c))
        cx = round(ax + ux * s_c, 2)
        cy = round(ay + uy * s_c, 2)
        sys_obj = self._systems_by_id.get(old_seg.system_id)
        color = sys_obj.color_hex if sys_obj is not None else SUPPLY_COLOR_HEX
        count = sum(1 for it in self._node_items.values() if it.node.node_type == NodeType.SILENCER) + 1
        node = NetworkNode(
            system_id=old_seg.system_id,
            node_type=NodeType.SILENCER,
            x_mm=cx,
            y_mm=cy,
            rotation_deg=round(math.degrees(math.atan2(uy, ux)), 1),
            silencer_catalog_id=sil.id,
            label=f"Ш{count}",
        )
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, color)
        # Убрать старую трубу
        self.removeItem(best)
        if old_seg.id is not None:
            self._duct_items.pop(old_seg.id, None)
            if self.on_delete_segment:
                self.on_delete_segment(old_seg.id)
        len1 = calc_segment_length_mm((ax, ay), (cx, cy))
        len2 = calc_segment_length_mm((cx, cy), (bx, by))
        seg_a = DuctSegment(
            system_id=old_seg.system_id,
            start_node_id=n_start.id or 0,
            end_node_id=node.id or 0,
            duct_catalog_id=old_seg.duct_catalog_id,
            diameter_mm=old_seg.diameter_mm,
            length_mm=round(max(len1, 10.0), 1),
            roughness_mm=old_seg.roughness_mm,
            flow_m3h=old_seg.flow_m3h,
            zeta_extra=old_seg.zeta_extra,
            start_port=old_seg.start_port,
            duct_shape=old_seg.duct_shape,
            rect_width_mm=old_seg.rect_width_mm,
            rect_height_mm=old_seg.rect_height_mm,
        )
        seg_b = DuctSegment(
            system_id=old_seg.system_id,
            start_node_id=node.id or 0,
            end_node_id=n_end.id or 0,
            duct_catalog_id=old_seg.duct_catalog_id,
            diameter_mm=old_seg.diameter_mm,
            length_mm=round(max(len2, 10.0), 1),
            roughness_mm=old_seg.roughness_mm,
            flow_m3h=old_seg.flow_m3h,
            end_port=old_seg.end_port,
            duct_shape=old_seg.duct_shape,
            rect_width_mm=old_seg.rect_width_mm,
            rect_height_mm=old_seg.rect_height_mm,
        )
        for seg, s_n, e_n in ((seg_a, n_start, node), (seg_b, node, n_end)):
            if self.on_create_segment:
                self.on_create_segment(seg)
            self._add_duct_item(seg, s_n, e_n, color)
        self.status_hint.emit(f"Установлен глушитель {sil.model_name} (L={sil_len:.0f} мм).")
        self.network_changed.emit()
        return True
    def _remove_silencer_merge(self, item: NodeGraphicsItem) -> bool:
        """Удалить глушитель и склеить две трубы обратно в одну. False — если склеить нельзя."""
        node = item.node
        if node.id is None:
            return False
        attached = [
            d for d in self._duct_items.values()
            if d.segment.start_node_id == node.id or d.segment.end_node_id == node.id
        ]
        if len(attached) != 2:
            return False
        d1, d2 = attached
        def other_node(d: DuctGraphicsItem) -> NetworkNode:
            return d.end_node if d.segment.start_node_id == node.id else d.start_node
        n1, n2 = other_node(d1), other_node(d2)
        if n1.id is None or n2.id is None or n1.id == n2.id:
            return False
        sys_obj = self._systems_by_id.get(d1.segment.system_id)
        color = sys_obj.color_hex if sys_obj is not None else SUPPLY_COLOR_HEX
        merged = DuctSegment(
            system_id=d1.segment.system_id,
            start_node_id=n1.id,
            end_node_id=n2.id,
            duct_catalog_id=d1.segment.duct_catalog_id,
            diameter_mm=d1.segment.diameter_mm,
            length_mm=10.0,
            roughness_mm=d1.segment.roughness_mm,
            flow_m3h=max(d1.segment.flow_m3h, d2.segment.flow_m3h),
            zeta_extra=d1.segment.zeta_extra + d2.segment.zeta_extra,
            start_port=self._port_at(d1.segment, n1.id),
            end_port=self._port_at(d2.segment, n2.id),
            duct_shape=d1.segment.duct_shape,
            rect_width_mm=d1.segment.rect_width_mm,
            rect_height_mm=d1.segment.rect_height_mm,
        )
        merged.length_mm = round(max(self._seg_length_mm(merged, n1, n2), 10.0), 1)
        for d in (d1, d2):
            self.removeItem(d)
            if d.segment.id is not None:
                self._duct_items.pop(d.segment.id, None)
                if self.on_delete_segment:
                    self.on_delete_segment(d.segment.id)
        self.removeItem(item)
        self._node_items.pop(node.id, None)
        if self.on_delete_node:
            self.on_delete_node(node.id)
        if self.on_create_segment:
            self.on_create_segment(merged)
        self._add_duct_item(merged, n1, n2, color)
        return True
    # ------------------------------------------------------------------ боксы (коллектор, ПВУ, установка)
    def _find_box_near(self, x_mm: float, y_mm: float) -> NetworkNode | None:
        """Бокс, в который (или рядом с краем которого) попала точка."""
        for it in self._node_items.values():
            if it.node.node_type in BOX_NODE_TYPES and point_in_box(it.node, x_mm, y_mm, BOX_CLICK_MARGIN_MM):
                return it.node
        return None
    def _system_has_root(self, system_id: int) -> bool:
        """Есть ли в системе вентилятор или установка (корень сети)."""
        for it in self._node_items.values():
            n = it.node
            if n.node_type in (NodeType.FAN, NodeType.RADIAL_FAN) and n.system_id == system_id:
                return True
            if n.node_type in UNIT_NODE_TYPES and system_id in (n.system_id, n.exhaust_system_id):
                return True
        return False
    def _box_system_error(self, box: NetworkNode, sys_obj: VentSystem, port: UnitPort | None) -> str:
        """Пустая строка — подключать можно; иначе понятное объяснение, почему нельзя."""
        if box.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
            if box.system_id != sys_obj.id:
                title = "зонт" if box.node_type == NodeType.UMBRELLA else "коллектор"
                return f"Этот {title} принадлежит другой системе. Переключите инструмент (Приток/Вытяжка)."
            return ""
        if port is None:
            return "Не удалось определить патрубок."
        if is_open_port(box, port):
            return f"«{PORT_TITLES[port]}» — открытый патрубок: трубы к нему не подключаются."
        if box.node_type == NodeType.RADIAL_FAN:
            if box.system_id != sys_obj.id:
                return (
                    f"Эта «улитка» принадлежит системе #{box.system_id}. "
                    "Выберите соответствующую вытяжную систему на панели."
                )
            for d_it in self.incident_ducts(box.id):
                s = d_it.segment
                p_used = s.start_port if s.start_node_id == box.id else s.end_port
                if p_used == port:
                    return f"К патрубку «{port_title(box, port)}» уже подключён воздуховод."
            return ""
        want_id = box.exhaust_system_id if port == UnitPort.EXHAUST else box.system_id
        if sys_obj.id != want_id:
            if port == UnitPort.EXHAUST:
                return "К патрубку «Вытяжка» подключается вытяжная система: включите инструмент «Вытяжка (В1)»."
            return "К патрубку «Приток» подключается приточная система: включите инструмент «Приток (П1)»."
        return ""
    def _resolve_box_target(self, box: NetworkNode, x: float, y: float, sys_obj: VentSystem) -> _Target:
        start = self._draw_start_node
        if start is not None and start.id == box.id:
            return _Target(x, y, error="Труба уже начинается от этого оборудования. Укажите следующую точку в стороне от него.")
        if start is not None and start.node_type in BOX_NODE_TYPES:
            return _Target(x, y, error="Оборудование нельзя соединять напрямую: сначала поставьте точку трассы.")
        port: UnitPort | None = None
        if box.node_type in PORTED_BOX_TYPES:
            port, _dist = nearest_port(box, x, y)
        err = self._box_system_error(box, sys_obj, port)
        if err:
            return _Target(x, y, error=err)
        if start is None:  # трасса начинается у бокса
            if box.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
                return _Target(box.x_mm, box.y_mm, box, None, True)
            pt, _n = box_ports(box)[port]  # type: ignore[index]
            return _Target(pt[0], pt[1], box, port, True)
        # трасса заканчивается у бокса
        s_xy = (start.x_mm, start.y_mm)
        if box.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
            att = collector_attach(box, s_xy)
            if att is None:
                title = "зонту" if box.node_type == NodeType.UMBRELLA else "коллектору"
                return _Target(
                    x, y,
                    error=f"К {title} труба подходит прямо к стороне: поставьте точку трассы напротив нужной стороны.",
                )
            return _Target(att[0][0], att[0][1], box, None, True)
        (px, py), (nx, ny) = box_ports(box)[port]  # type: ignore[index]
        if (s_xy[0] - px) * nx + (s_xy[1] - py) * ny <= 1.0:
            return _Target(x, y, error="К патрубку труба подходит снаружи: поставьте точку трассы с его стороны.")
        if not is_angle_multiple(s_xy, (px, py)):
            # Проверяем, можно ли автоматически согнуть трассу одним коленом 90° прямо в патрубок
            knee_xy = (px, s_xy[1]) if abs(ny) > 0.5 else (s_xy[0], py)
            if (
                calc_segment_length_mm(s_xy, knee_xy) >= 25.0
                and calc_segment_length_mm(knee_xy, (px, py)) >= 25.0
                and (knee_xy[0] - px) * nx + (knee_xy[1] - py) * ny > 1.0
            ):
                return _Target(px, py, box, port, True)
            return _Target(
                x, y,
                error="К патрубку труба подходит под углом, кратным 15°: выровняйте точку трассы.",
            )
        return _Target(px, py, box, port, True)
    def _draw_start_point(self, tx: float, ty: float) -> tuple[float, float]:
        """Фактическое начало текущей трубы (у бокса — точка на его краю)."""
        s = self._draw_start_node
        if s is None:
            return (tx, ty)
        if s.node_type in BOX_NODE_TYPES:
            return attach_point(s, (tx, ty), self._draw_start_port)
        return (s.x_mm, s.y_mm)
    def _start_link_ok(self, tx: float, ty: float) -> bool:
        """Можно ли провести трубу от начала цепочки к точке (с учётом углов, кратных 15°)."""
        s = self._draw_start_node
        if s is None:
            return True
        if s.node_type not in BOX_NODE_TYPES:
            return is_angle_multiple((s.x_mm, s.y_mm), (tx, ty))
        if s.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
            return collector_attach(s, (tx, ty)) is not None
        if self._draw_start_port is None:
            return False
        (px, py), (nx, ny) = box_ports(s)[self._draw_start_port]
        if (tx - px) * nx + (ty - py) * ny <= 1.0:
            return False
        return is_angle_multiple((px, py), (tx, ty))
    def _snap_from_box_start(self, x: float, y: float, system_id: int) -> tuple[float, float, NetworkNode | None]:
        """Привязка точки, когда трасса начата от коллектора, зонта или установки."""
        start = self._draw_start_node
        assert start is not None
        existing = self._find_nearest_node(x, y, system_id)
        if existing is not None:
            if self._start_link_ok(existing.x_mm, existing.y_mm):
                return (existing.x_mm, existing.y_mm, existing)
            self.status_hint.emit("Труба от оборудования идёт под углом, кратным 15°.")
        if self.snap_grid_enabled:
            x, y = snap_to_grid(x, y, self.grid_step_mm)
        if start.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
            x0, y0, x1, y1 = box_rect(start)
            w, h = box_size(start)
            dx, dy = x - start.x_mm, y - start.y_mm
            if abs(dx) / (w / 2.0) >= abs(dy) / (h / 2.0):
                lo, hi = y0 + 50.0, y1 - 50.0
                yy = min(max(y, lo), hi)
                if self.snap_grid_enabled:
                    ys = snap_to_grid(0.0, yy, self.grid_step_mm)[1]
                    if lo <= ys <= hi:
                        yy = ys
                xx = max(x, x1 + 200.0) if dx >= 0 else min(x, x0 - 200.0)
                return (xx, yy, None)
            lo, hi = x0 + 50.0, x1 - 50.0
            xx = min(max(x, lo), hi)
            if self.snap_grid_enabled:
                xs = snap_to_grid(xx, 0.0, self.grid_step_mm)[0]
                if lo <= xs <= hi:
                    xx = xs
            yy = max(y, y1 + 200.0) if dy >= 0 else min(y, y0 - 200.0)
            return (xx, yy, None)
        port = self._draw_start_port
        if port is None:
            return (x, y, None)
        (ox, oy), (nx, ny) = box_ports(start)[port]
        x, y = snap_ortho_angle((ox, oy), (x, y), step_deg=15.0)
        if (x - ox) * nx + (y - oy) * ny <= 0:
            x, y = ox + nx * 250.0, oy + ny * 250.0
        return (x, y, None)
    def _box_placement_error(
        self,
        node: NetworkNode,
        ignore_node_id: int | None = None,
        ignore_seg_id: int | None = None,
    ) -> str:
        """Пустая строка — бокс можно поставить; иначе причина отказа."""
        x0, y0, x1, y1 = box_rect(node)
        for it in self._node_items.values():
            o = it.node
            if ignore_node_id is not None and o.id == ignore_node_id:
                continue
            if o.node_type in BOX_NODE_TYPES:
                ox0, oy0, ox1, oy1 = box_rect(o)
                if x0 < ox1 and ox0 < x1 and y0 < oy1 and oy0 < y1:
                    return "Здесь уже стоит другое оборудование. Выберите свободное место."
            elif x0 < o.x_mm < x1 and y0 < o.y_mm < y1:
                return "В этом месте уже есть элементы трассы. Выберите свободное место."
        for d in self._duct_items.values():
            if ignore_seg_id is not None and d.segment.id == ignore_seg_id:
                continue
            (ax, ay), (bx, by) = d.end_points()
            steps = max(2, int(math.hypot(bx - ax, by - ay) / 50.0))
            for i in range(steps + 1):
                t = i / steps
                px, py = ax + (bx - ax) * t, ay + (by - ay) * t
                if x0 + 5.0 < px < x1 - 5.0 and y0 + 5.0 < py < y1 - 5.0:
                    return "Здесь проходит воздуховод. Выберите свободное место."
        return ""
    def _drop_box(
        self,
        category: str,
        x_mm: float,
        y_mm: float,
        heater: bool,
        raw_pos: QPointF | None = None,
    ) -> bool:
        """Поставить коллектор, вытяжной зонт, ПВУ или приточную установку. True — если поставлено."""
        sup = self._active_system_for_type(SystemType.SUPPLY)
        exh = self._active_system_for_type(SystemType.EXHAUST)
        if category == "collector":
            owner = self._active_system_for_type(self.active_drop_system)
            node_type = NodeType.COLLECTOR
            prefix = "К"
        elif category == "umbrella":
            owner = exh or self._active_system_for_type(self.active_drop_system)
            node_type = NodeType.UMBRELLA
            prefix = "ЗВ"
        elif category == "erv":
            owner = sup
            node_type = NodeType.ERV
            prefix = "ПВУ"
            if sup is None or exh is None or sup.id is None or exh.id is None:
                self.status_hint.emit("Для ПВУ нужны приточная и вытяжная системы.")
                return False
        else:
            owner = sup
            node_type = NodeType.SUPPLY_UNIT
            prefix = "ПУ"
        if owner is None or owner.id is None:
            self.status_hint.emit("Не найдена система для этого оборудования.")
            return False
        count = sum(1 for it in self._node_items.values() if it.node.node_type == node_type) + 1

        # Если зонт вытяжной перетащили прямо на свободный конец вытяжной трубы — сразу подключаем к нему!
        if node_type == NodeType.UMBRELLA and raw_pos is not None:
            rx, ry = raw_pos.x(), raw_pos.y()
            best_open: NetworkNode | None = None
            best_d = 350.0
            for it in self._node_items.values():
                cand = it.node
                if (
                    cand.system_id == owner.id
                    and cand.node_type == NodeType.OPEN_END
                    and len(self.incident_ducts(cand.id)) == 1
                ):
                    dist = math.hypot(cand.x_mm - rx, cand.y_mm - ry)
                    if dist <= best_d:
                        best_d = dist
                        best_open = cand
            if best_open is not None:
                d_item = self.incident_ducts(best_open.id)[0]
                a, b = d_item.end_points()
                prev_pt = a if d_item.end_node.id == best_open.id else b
                end_pt = (best_open.x_mm, best_open.y_mm)
                dx, dy = end_pt[0] - prev_pt[0], end_pt[1] - prev_pt[1]
                ln = math.hypot(dx, dy)
                if ln > 1.0:
                    ux, uy = dx / ln, dy / ln
                    probe = NetworkNode(system_id=owner.id, node_type=NodeType.UMBRELLA)
                    apply_box_defaults(probe)
                    half_w, half_h = probe.width_mm / 2.0, probe.height_mm / 2.0
                    tx = half_w / abs(ux) if abs(ux) > 1e-6 else 1e9
                    ty = half_h / abs(uy) if abs(uy) > 1e-6 else 1e9
                    shift = min(tx, ty)
                    probe.x_mm = round(end_pt[0] + ux * shift, 2)
                    probe.y_mm = round(end_pt[1] + uy * shift, 2)
                    if not self._box_placement_error(probe, best_open.id, d_item.segment.id):
                        best_open.node_type = NodeType.UMBRELLA
                        best_open.x_mm = probe.x_mm
                        best_open.y_mm = probe.y_mm
                        apply_box_defaults(best_open)
                        best_open.label = f"{prefix}{count}"
                        self._save_node(best_open)
                        self._rebuild_node_item(best_open)
                        d_item.update_geometry()
                        self.refresh_box_attachments(best_open)
                        self.status_hint.emit(
                            f"Подключён Зонт вытяжной {best_open.label} "
                            f"({best_open.width_mm:.0f}×{best_open.height_mm:.0f} мм, L={best_open.flow_m3h:.0f} м³/ч)."
                        )
                        return True

        node = NetworkNode(system_id=owner.id, node_type=node_type, x_mm=x_mm, y_mm=y_mm)
        if node_type == NodeType.ERV and exh is not None:
            node.exhaust_system_id = exh.id
        apply_box_defaults(node, with_heater=heater)
        err = self._box_placement_error(node)
        if err:
            self.status_hint.emit(err)
            return False
        node.label = f"{prefix}{count}"
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, owner.color_hex)
        if node_type == NodeType.UMBRELLA:
            self.status_hint.emit(
                f"Размещён Зонт вытяжной {node.label} ({node.width_mm:.0f}×{node.height_mm:.0f} мм, "
                f"L={node.flow_m3h:.0f} м³/ч). Подведите воздуховод инструментом «Вытяжка (В1)»."
            )
        else:
            self.status_hint.emit(
                f"Размещено: {BOX_TITLES[node_type]}. Трубы подводятся инструментом «Приток» или «Вытяжка»: "
                "кликните по оборудованию (у патрубка), затем ведите трассу."
            )
        self.network_changed.emit()
        return True

    def _drop_radial_fan(
        self,
        catalog_id: int,
        x_mm: float,
        y_mm: float,
        raw_pos: QPointF | None = None,
    ) -> bool:
        """Поставить центробежный радиальный вытяжной вентилятор («улитка», выброс вверх ↑)."""
        exh = self._active_system_for_type(SystemType.EXHAUST) or self._active_system_for_type(self.active_drop_system)
        if exh is None or exh.id is None:
            self.status_hint.emit("Для вытяжной «улитка» нужна вытяжная система (В1, В2…).")
            return False

        fan = self.catalog_repo.get_fan(catalog_id) if (self.catalog_repo and catalog_id > 0) else None
        count = sum(1 for it in self._node_items.values() if it.node.node_type == NodeType.RADIAL_FAN) + 1

        def _configure_radial_node(target: NetworkNode) -> None:
            apply_box_defaults(target)
            if fan is not None:
                target.fan_catalog_id = fan.id
                d_in = max(100, int(fan.connection_diameter_mm))
                fw, fh = default_radial_flange_for_diameter(d_in)
                target.inlet_shape = DuctShape.ROUND
                target.inlet_diameter_mm = d_in
                target.inlet_width_mm = fw
                target.inlet_height_mm = fh
                target.outlet_shape = DuctShape.RECT
                target.outlet_diameter_mm = d_in
                target.outlet_width_mm = fw
                target.outlet_height_mm = fh
                target.stack_diameter_mm = d_in
                if fan.nominal_flow_m3h > 0:
                    target.flow_m3h = float(fan.nominal_flow_m3h)
                target.label = f"ВР{count} ({fan.model_name.split('(')[0].strip()})"
            else:
                target.label = f"ВР{count}"

        # Если перетащили прямо на свободный конец вытяжного воздуховода — разворачиваем всасом к трубе и стыкуем!
        if raw_pos is not None:
            rx, ry = raw_pos.x(), raw_pos.y()
            best_open: NetworkNode | None = None
            best_d = 380.0
            for it in self._node_items.values():
                cand = it.node
                cand_sys = self._systems_by_id.get(cand.system_id)
                if (
                    cand_sys is not None
                    and cand_sys.system_type == SystemType.EXHAUST
                    and cand.node_type == NodeType.OPEN_END
                    and len(self.incident_ducts(cand.id)) == 1
                ):
                    dist = math.hypot(cand.x_mm - rx, cand.y_mm - ry)
                    if dist <= best_d:
                        best_d = dist
                        best_open = cand
            if best_open is not None:
                owner_sys = self._systems_by_id.get(best_open.system_id) or exh
                d_item = self.incident_ducts(best_open.id)[0]
                a, b = d_item.end_points()
                prev_pt = a if d_item.end_node.id == best_open.id else b
                end_pt = (best_open.x_mm, best_open.y_mm)
                dx, dy = end_pt[0] - prev_pt[0], end_pt[1] - prev_pt[1]
                if abs(dx) >= abs(dy) and abs(dx) > 1.0:
                    rot_deg = 0.0 if dx > 0 else 180.0
                    ux, uy = (1.0, 0.0) if dx > 0 else (-1.0, 0.0)
                elif abs(dy) > 1.0:
                    rot_deg = 90.0 if dy > 0 else 270.0
                    ux, uy = (0.0, 1.0) if dy > 0 else (0.0, -1.0)
                else:
                    rot_deg = 0.0
                    ux, uy = (1.0, 0.0)

                probe = NetworkNode(
                    system_id=owner_sys.id or exh.id,
                    node_type=NodeType.RADIAL_FAN,
                    rotation_deg=rot_deg,
                )
                _configure_radial_node(probe)
                if fan is None:
                    if d_item.segment.is_rect:
                        probe.inlet_shape = DuctShape.RECT
                        probe.inlet_width_mm = int(d_item.segment.rect_width_mm)
                        probe.inlet_height_mm = int(d_item.segment.rect_height_mm)
                        d_eq = max(100, round(d_item.segment.area_equivalent_diameter_mm))
                        d_std = min((int(d) for d in STANDARD_ROUND_DIAMETERS_MM), key=lambda d: abs(d - d_eq))
                        probe.stack_diameter_mm = d_std
                        fw, fh = default_radial_flange_for_diameter(d_std)
                        probe.outlet_width_mm, probe.outlet_height_mm = fw, fh
                    else:
                        d_seg = int(d_item.segment.diameter_mm)
                        probe.inlet_diameter_mm = d_seg
                        probe.stack_diameter_mm = d_seg
                        fw, fh = default_radial_flange_for_diameter(d_seg)
                        probe.outlet_width_mm, probe.outlet_height_mm = fw, fh

                bw, bh = box_size(probe)
                shift = bw / 2.0 if abs(ux) > 0.5 else bh / 2.0
                probe.x_mm = round(end_pt[0] + ux * shift, 2)
                probe.y_mm = round(end_pt[1] + uy * shift, 2)
                if not self._box_placement_error(probe, best_open.id, d_item.segment.id):
                    best_open.node_type = NodeType.RADIAL_FAN
                    best_open.x_mm = probe.x_mm
                    best_open.y_mm = probe.y_mm
                    best_open.rotation_deg = probe.rotation_deg
                    best_open.fan_catalog_id = probe.fan_catalog_id
                    best_open.width_mm = probe.width_mm
                    best_open.height_mm = probe.height_mm
                    best_open.inlet_shape = probe.inlet_shape
                    best_open.inlet_diameter_mm = probe.inlet_diameter_mm
                    best_open.inlet_width_mm = probe.inlet_width_mm
                    best_open.inlet_height_mm = probe.inlet_height_mm
                    best_open.outlet_shape = probe.outlet_shape
                    best_open.outlet_diameter_mm = probe.outlet_diameter_mm
                    best_open.outlet_width_mm = probe.outlet_width_mm
                    best_open.outlet_height_mm = probe.outlet_height_mm
                    best_open.vertical_rise_mm = probe.vertical_rise_mm
                    best_open.stack_diameter_mm = probe.stack_diameter_mm
                    best_open.discharge_cap = probe.discharge_cap
                    best_open.flex_inlet = probe.flex_inlet
                    best_open.flex_outlet = probe.flex_outlet
                    if probe.flow_m3h > 0:
                        best_open.flow_m3h = probe.flow_m3h
                    best_open.label = probe.label
                    if d_item.segment.start_node_id == best_open.id:
                        d_item.segment.start_port = UnitPort.EXHAUST
                    else:
                        d_item.segment.end_port = UnitPort.EXHAUST
                    self._save_node(best_open)
                    if self.on_create_segment:
                        self.on_create_segment(d_item.segment)
                    self._rebuild_node_item(best_open)
                    d_item.update_geometry()
                    self.refresh_box_attachments(best_open)
                    self.status_hint.emit(
                        f"Подключена «улитка» {best_open.label}: всас {best_open.inlet_section_label}, "
                        f"выброс вверх ↑ {best_open.outlet_section_label} → Ø{best_open.stack_diameter_mm} "
                        f"(H={best_open.vertical_rise_mm / 1000.0:g} м)."
                    )
                    return True

        node = NetworkNode(system_id=exh.id, node_type=NodeType.RADIAL_FAN, x_mm=x_mm, y_mm=y_mm)
        _configure_radial_node(node)
        err = self._box_placement_error(node)
        if err:
            self.status_hint.emit(err)
            return False
        if self.on_create_node:
            self.on_create_node(node)
        self._add_node_item(node, exh.color_hex)
        self.status_hint.emit(
            f"Размещена вытяжная «улитка» {node.label}: всас {node.inlet_section_label}, "
            f"выброс вверх ↑ {node.outlet_section_label} → стояк Ø{node.stack_diameter_mm} "
            f"(или потяните трассу от порта «Выброс ↑»)."
        )
        self.network_changed.emit()
        return True

    def refresh_box_attachments(self, node: NetworkNode) -> None:
        """Размеры или поворот бокса изменились: пересчитать длины подходящих труб и перерисовать."""
        if node.id is None:
            return
        self.bump_topology()
        for d in list(self._duct_items.values()):
            seg = d.segment
            if seg.start_node_id != node.id and seg.end_node_id != node.id:
                continue
            d.update_geometry()
            new_len = round(max(self._seg_length_mm(seg, d.start_node, d.end_node), 10.0), 1)
            if abs(new_len - seg.length_mm) > 0.05:
                seg.length_mm = new_len
                if self.on_create_segment:
                    self.on_create_segment(seg)
        item = self._node_items.get(node.id)
        if item is not None:
            item.refresh_label()
        self.network_changed.emit()
    # ------------------------------------------------------------------ setup
    def set_catalog_repo(self, repo: CatalogRepository) -> None:
        self.catalog_repo = repo
        self._silencer_cache.clear()
    def set_systems(self, systems: list[VentSystem]) -> None:
        self._systems_by_id = {s.id: s for s in systems if s.id is not None}
        self._systems_by_type = {}
        for s in systems:
            if s.system_type not in self._systems_by_type:
                self._systems_by_type[s.system_type] = s
        if self.active_supply_system_id not in self._systems_by_id:
            sup0 = self._systems_by_type.get(SystemType.SUPPLY)
            self.active_supply_system_id = sup0.id if sup0 is not None else None
        if self.active_exhaust_system_id not in self._systems_by_id:
            exh0 = self._systems_by_type.get(SystemType.EXHAUST)
            self.active_exhaust_system_id = exh0.id if exh0 is not None else None
        # Refresh existing item colors if user changed system color
        for dit in self._duct_items.values():
            s_obj = self._systems_by_id.get(dit.segment.system_id)
            if s_obj is not None:
                dit.color = QColor(s_obj.color_hex)
                dit.update()
        for nit in self._node_items.values():
            if nit.node.node_type == NodeType.ERV:
                continue
            s_obj = self._systems_by_id.get(nit.node.system_id)
            if s_obj is not None:
                nit.color = QColor(s_obj.color_hex)
                nit.refresh_label()

    def set_active_system(self, system_id: int | None) -> VentSystem | None:
        """Выбрать активную приточную или вытяжную систему (П1, П2, В1, В2, В3…)."""
        if system_id is None or system_id not in self._systems_by_id:
            return None
        sys_obj = self._systems_by_id[system_id]
        if sys_obj.system_type == SystemType.SUPPLY:
            self.active_supply_system_id = sys_obj.id
            self.active_drop_system = SystemType.SUPPLY
        else:
            self.active_exhaust_system_id = sys_obj.id
            self.active_drop_system = SystemType.EXHAUST
        return sys_obj

    def _active_system_for_type(self, stype: SystemType) -> VentSystem | None:
        if stype == SystemType.SUPPLY:
            if self.active_supply_system_id in self._systems_by_id:
                return self._systems_by_id[self.active_supply_system_id]  # type: ignore[index]
            return self._systems_by_type.get(SystemType.SUPPLY)
        if self.active_exhaust_system_id in self._systems_by_id:
            return self._systems_by_id[self.active_exhaust_system_id]  # type: ignore[index]
        return self._systems_by_type.get(SystemType.EXHAUST)

    def load_underlay(self, plan: UnderlayPlan) -> bool:
        if self._underlay_item is not None:
            self.removeItem(self._underlay_item)
            self._underlay_item = None
        self._underlay_plan = plan
        pixmap = QPixmap()
        if getattr(plan, "image_blob", None):
            pixmap.loadFromData(plan.image_blob)
        if pixmap.isNull() and plan.image_path:
            pixmap = QPixmap(plan.image_path)
        if pixmap.isNull():
            return False
        plan.image_width_px = pixmap.width()
        plan.image_height_px = pixmap.height()
        item = QGraphicsPixmapItem(pixmap)
        item.setZValue(-100)
        item.setOpacity(0.85)
        item.setScale(plan.mm_per_px)
        self.addItem(item)
        self._underlay_item = item
        return True
    def apply_underlay_scale(self, mm_per_px: float) -> None:
        if self._underlay_plan is not None:
            self._underlay_plan.mm_per_px = mm_per_px
        if self._underlay_item is not None:
            self._underlay_item.setScale(mm_per_px)
    def clear_underlay(self) -> None:
        """Убирает подложку со сцены (например, при открытии проекта без подложки)."""
        if self._underlay_item is not None:
            self.removeItem(self._underlay_item)
            self._underlay_item = None
        self._underlay_plan = None
    def clear_network_items(self) -> None:
        for item in list(self._duct_items.values()):
            self.removeItem(item)
        for item in list(self._node_items.values()):
            self.removeItem(item)
        self._duct_items.clear()
        self._node_items.clear()
        self._incident_index = None
        self._flow_cache = None
        self._silencer_cache.clear()
        self._reducer_cache.clear()
        self._applied_shift.clear()
        self.topology_version += 1
    def load_network(self, nodes: list[NetworkNode], segments: list[DuctSegment]) -> None:
        self.clear_network_items()
        self._bulk_loading = True
        try:
            nodes_by_id = {n.id: n for n in nodes if n.id is not None}
            for n in nodes_by_id.values():  # без дублей (ПВУ может прийти из двух систем)
                sys_obj = self._systems_by_id.get(n.system_id)
                color = sys_obj.color_hex if sys_obj else SUPPLY_COLOR_HEX
                self._add_node_item(n, color)
            for seg in segments:
                if seg.id is not None and seg.start_node_id in nodes_by_id and seg.end_node_id in nodes_by_id:
                    sys_obj = self._systems_by_id.get(seg.system_id)
                    color = sys_obj.color_hex if sys_obj else SUPPLY_COLOR_HEX
                    self._add_duct_item(
                        seg,
                        nodes_by_id[seg.start_node_id],
                        nodes_by_id[seg.end_node_id],
                        color,
                    )
        finally:
            self._bulk_loading = False
        self.bump_topology()
    def refresh_labels(self) -> None:
        self.bump_topology()
        for n_item in self._node_items.values():
            n_item.refresh_label()
        self._refresh_callouts()
    def set_render_mode(self, mode: DuctRenderMode) -> None:
        self.render_mode = mode
        for item in self._duct_items.values():
            item.set_render_mode(mode)
        for nit in self._node_items.values():
            nit.refresh_reducer_geometry()
    def set_tool_mode(self, mode: ToolMode) -> None:
        self._cancel_active_operation()
        self.tool_mode = mode
        if mode == ToolMode.CALIBRATE:
            self.status_hint.emit("Калибровка: кликните 1-ю точку на подложке.")
        elif mode == ToolMode.MEASURE:
            self.status_hint.emit("Линейка: кликните 1-ю точку для измерения расстояния на плане (ПКМ/Esc — сброс).")
        elif mode == ToolMode.DRAW_SUPPLY:
            self.active_drop_system = SystemType.SUPPLY
            sys_s = self._active_system_for_type(SystemType.SUPPLY)
            code = sys_s.code if sys_s else "П1"
            self.status_hint.emit(f"Приток ({code}, {self.active_section_label()}): кликните точку, трубу или оборудование. ПКМ/Esc — завершить.")
        elif mode == ToolMode.DRAW_EXHAUST:
            self.active_drop_system = SystemType.EXHAUST
            sys_e = self._active_system_for_type(SystemType.EXHAUST)
            code = sys_e.code if sys_e else "В1"
            self.status_hint.emit(f"Вытяжка ({code}, {self.active_section_label()}): кликните точку, трубу или оборудование. ПКМ/Esc — завершить.")
        else:
            self.status_hint.emit("Выбор: кликните элемент или перетащите оборудование из библиотеки.")

    def _clear_measure_overlay(self) -> None:
        self._measure_p1 = None
        self._measure_pinned = False
        if self._measure_overlay is not None:
            self.removeItem(self._measure_overlay)
            self._measure_overlay = None
        if self._measure_badge is not None:
            self.removeItem(self._measure_badge)
            self._measure_badge = None

    def _update_measure_overlay(self, p1: QPointF, p2: QPointF) -> str:
        """Обновить графику линейки и вернуть текст измерения."""
        dx = p2.x() - p1.x()
        dy = p2.y() - p1.y()
        dist_mm = math.hypot(dx, dy)
        dist_m = dist_mm / 1000.0
        angle_deg = abs(math.degrees(math.atan2(-dy, dx)))
        path = QPainterPath()
        tick = 90.0
        for pt in (p1, p2):
            path.moveTo(pt.x() - tick, pt.y())
            path.lineTo(pt.x() + tick, pt.y())
            path.moveTo(pt.x(), pt.y() - tick)
            path.lineTo(pt.x(), pt.y() + tick)
            # Архитектурная засечка 45° по ГОСТ
            path.moveTo(pt.x() - tick * 0.65, pt.y() + tick * 0.65)
            path.lineTo(pt.x() + tick * 0.65, pt.y() - tick * 0.65)
        path.moveTo(p1)
        path.lineTo(p2)
        if self._measure_overlay is None:
            self._measure_overlay = QGraphicsPathItem()
            pen = QPen(QColor("#7B1FA2"))
            pen.setWidthF(2.2)
            pen.setStyle(Qt.PenStyle.DashLine)
            pen.setCosmetic(True)
            self._measure_overlay.setPen(pen)
            self._measure_overlay.setZValue(94)
            self.addItem(self._measure_overlay)
        self._measure_overlay.setPath(path)

        dist_fmt = f"{dist_mm:,.0f}".replace(",", " ")
        m_fmt = f"{dist_m:.2f}".replace(".", ",")
        txt = f"{dist_fmt} мм ({m_fmt} м)  |  ΔX={abs(dx):.0f}, ΔY={abs(dy):.0f} мм, ∠{angle_deg:.0f}°"
        if self._measure_badge is None:
            self._measure_badge = RulerBadgeItem()
            self.addItem(self._measure_badge)
        self._measure_badge.set_text(txt)
        self._measure_badge.setPos((p1.x() + p2.x()) * 0.5, (p1.y() + p2.y()) * 0.5)
        return txt

    def _snap_measure_point(self, pos: QPointF, shift_ortho: bool = False) -> QPointF:
        """Привязать точку линейки к ближайшему узлу сети (если рядом), при Shift — ортогонально."""
        near = self._find_nearest_node(pos.x(), pos.y(), None)
        if near is not None:
            return QPointF(near.x_mm, near.y_mm)
        x, y = pos.x(), pos.y()
        if shift_ortho and self._measure_p1 is not None and not self._measure_pinned:
            sx, sy = snap_ortho_angle((self._measure_p1.x(), self._measure_p1.y()), (x, y), step_deg=15.0)
            return QPointF(sx, sy)
        return QPointF(x, y)

    def _cancel_active_operation(self) -> None:
        self._calib_p1_scene = None
        if self._calib_overlay is not None:
            self.removeItem(self._calib_overlay)
            self._calib_overlay = None
        self._clear_measure_overlay()
        self._draw_start_node = None
        self._draw_start_port = None
        self._draw_prev_node = None
        self._draw_prev_diameter_mm = None
        self._draw_prev_duct_shape = DuctShape.ROUND
        self._draw_prev_rect_width_mm = 200
        self._draw_prev_rect_height_mm = 100
        if self._preview_line is not None:
            self.removeItem(self._preview_line)
            self._preview_line = None

    def _active_draw_system(self) -> VentSystem | None:
        if self.tool_mode == ToolMode.DRAW_SUPPLY:
            return self._active_system_for_type(SystemType.SUPPLY)
        if self.tool_mode == ToolMode.DRAW_EXHAUST:
            return self._active_system_for_type(SystemType.EXHAUST)
        return None
    def _find_nearest_node(
        self,
        x_mm: float,
        y_mm: float,
        system_id: int | None = None,
    ) -> NetworkNode | None:
        best_node: NetworkNode | None = None
        best_dist = self.node_snap_radius_mm
        for item in self._node_items.values():
            if item.node.node_type in (NodeType.SILENCER, NodeType.DAMPER):
                continue  # к глушителю и дросселю боковые трубы не подключаются
            if item.node.node_type in BOX_NODE_TYPES:
                continue  # к боксам подключаются через _resolve_box_target
            if system_id is not None and item.node.system_id != system_id:
                continue
            d = math.hypot(item.node.x_mm - x_mm, item.node.y_mm - y_mm)
            if d <= best_dist:
                best_dist = d
                best_node = item.node
        return best_node
    def _find_segment_to_split(
        self,
        x_mm: float,
        y_mm: float,
        system_id: int,
    ) -> tuple[DuctGraphicsItem, tuple[float, float]] | None:
        """If click falls close to an existing segment (away from endpoints), return (item, split_xy)."""
        best_hit: tuple[DuctGraphicsItem, tuple[float, float]] | None = None
        best_dist = self.node_snap_radius_mm
        for d_item in self._duct_items.values():
            if d_item.segment.system_id != system_id:
                continue
            a, b = d_item.end_points()
            proj, dist = project_point_onto_segment((x_mm, y_mm), a, b)
            # Не вставлять тройник в зону глушителя, перехода и вплотную к боксу
            if self._split_blocked(d_item, proj):
                continue
            if dist <= best_dist:
                best_dist = dist
                best_hit = (d_item, proj)
        return best_hit
    def _split_segment_with_tee(
        self,
        d_item: DuctGraphicsItem,
        split_xy: tuple[float, float],
        sys_obj: VentSystem,
    ) -> NetworkNode:
        """Split an existing segment at `split_xy` and insert a JUNCTION (tee) node."""
        old_seg = d_item.segment
        n_start = d_item.start_node
        n_end = d_item.end_node
        a, b = d_item.end_points()
        tee_fit = None
        if self.catalog_repo is not None:
            tees = self.catalog_repo.list_fittings(FittingKind.TEE, old_seg.diameter_mm)
            tee_fit = tees[0] if tees else None
        junction = NetworkNode(
            system_id=sys_obj.id or 0,
            node_type=NodeType.JUNCTION,
            x_mm=split_xy[0],
            y_mm=split_xy[1],
            fitting_catalog_id=tee_fit.id if tee_fit else None,
        )
        if self.on_create_node:
            self.on_create_node(junction)
        self._add_node_item(junction, sys_obj.color_hex)
        # Remove old segment
        self.removeItem(d_item)
        if old_seg.id is not None:
            self._duct_items.pop(old_seg.id, None)
            if self.on_delete_segment:
                self.on_delete_segment(old_seg.id)
        # Create 2 replacement segments
        len1 = calc_segment_length_mm(a, split_xy)
        len2 = calc_segment_length_mm(split_xy, b)
        seg_a = DuctSegment(
            system_id=sys_obj.id or 0,
            start_node_id=n_start.id or 0,
            end_node_id=junction.id or 0,
            diameter_mm=old_seg.diameter_mm,
            length_mm=round(max(len1, 10.0), 1),
            roughness_mm=old_seg.roughness_mm,
            start_port=old_seg.start_port,
            duct_shape=old_seg.duct_shape,
            rect_width_mm=old_seg.rect_width_mm,
            rect_height_mm=old_seg.rect_height_mm,
        )
        seg_b = DuctSegment(
            system_id=sys_obj.id or 0,
            start_node_id=junction.id or 0,
            end_node_id=n_end.id or 0,
            diameter_mm=old_seg.diameter_mm,
            length_mm=round(max(len2, 10.0), 1),
            roughness_mm=old_seg.roughness_mm,
            end_port=old_seg.end_port,
            duct_shape=old_seg.duct_shape,
            rect_width_mm=old_seg.rect_width_mm,
            rect_height_mm=old_seg.rect_height_mm,
        )
        for seg, s_n, e_n in ((seg_a, n_start, junction), (seg_b, junction, n_end)):
            if self.on_create_segment:
                self.on_create_segment(seg)
            self._add_duct_item(seg, s_n, e_n, sys_obj.color_hex)
        self.status_hint.emit(f"Автоматически вставлен тройник Ø{old_seg.diameter_mm}.")
        return junction
    def _snap_draw_point(self, scene_pos: QPointF, system_id: int) -> tuple[float, float, NetworkNode | None]:
        """Привязка точки: к узлу (если угол допустим), затем к углам поворота 15°/30°/45°/60°/90° и сетке."""
        x, y = scene_pos.x(), scene_pos.y()
        start = self._draw_start_node
        if start is not None and start.node_type in BOX_NODE_TYPES:
            return self._snap_from_box_start(x, y, system_id)
        existing = self._find_nearest_node(x, y, system_id)
        if existing is not None:
            if start is None or existing is start:
                return (existing.x_mm, existing.y_mm, existing)
            if is_angle_multiple((start.x_mm, start.y_mm), (existing.x_mm, existing.y_mm), step_deg=15.0):
                return (existing.x_mm, existing.y_mm, existing)
            self.status_hint.emit("Подключение к узлу под углом, не кратным 15°, невозможно.")
        if start is None:
            if self.snap_grid_enabled:
                x, y = snap_to_grid(x, y, self.grid_step_mm)
            return (x, y, None)

        s_xy = (start.x_mm, start.y_mm)
        if self._draw_prev_node is not None:
            p_xy = (self._draw_prev_node.x_mm, self._draw_prev_node.y_mm)
            if self._draw_prev_node.node_type in BOX_NODE_TYPES and start.id is not None:
                for dit in self.incident_ducts(start.id):
                    seg = dit.segment
                    if seg.start_node_id == self._draw_prev_node.id:
                        p_xy, _ = segment_end_points(self._draw_prev_node, start, seg.start_port, seg.end_port)
                        break
                    if seg.end_node_id == self._draw_prev_node.id:
                        _, p_xy = segment_end_points(start, self._draw_prev_node, seg.start_port, seg.end_port)
                        break
            x, y = snap_continuation_point(p_xy, s_xy, (x, y))
        else:
            x, y = snap_ortho_angle(s_xy, (x, y), step_deg=15.0)

        if self.snap_grid_enabled:
            dx, dy = x - s_xy[0], y - s_xy[1]
            dist = math.hypot(dx, dy)
            if dist > 1e-6:
                ux, uy = dx / dist, dy / dist
                if abs(uy) < 1e-4:
                    # Строго горизонтальная труба: привязываем к сетке только X, сохраняя точный Y старта
                    x = snap_to_grid(x, 0.0, self.grid_step_mm)[0]
                    y = s_xy[1]
                elif abs(ux) < 1e-4:
                    # Строго вертикальная труба: привязываем к сетке только Y, сохраняя точный X старта
                    x = s_xy[0]
                    y = snap_to_grid(0.0, y, self.grid_step_mm)[1]
                else:
                    snapped_dist = round(dist / self.grid_step_mm) * self.grid_step_mm
                    x = round(s_xy[0] + ux * snapped_dist, 4)
                    y = round(s_xy[1] + uy * snapped_dist, 4)
        return (x, y, None)
    def _resolve_target(self, scene_pos: QPointF, sys_obj: VentSystem) -> _Target:
        """Куда придёт труба: на бокс (с учётом патрубка) или в обычную точку трассы."""
        x, y = scene_pos.x(), scene_pos.y()
        box = self._find_box_near(x, y)
        if box is not None:
            return self._resolve_box_target(box, x, y, sys_obj)
        sx, sy, node = self._snap_draw_point(scene_pos, sys_obj.id or 0)
        return _Target(sx, sy, node)
    def mouseMoveEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        pos = event.scenePos()
        self.cursor_moved_mm.emit(pos.x(), pos.y())
        if self.tool_mode == ToolMode.CALIBRATE and self._calib_p1_scene is not None:
            if self._calib_overlay is None:
                self._calib_overlay = QGraphicsPathItem()
                pen = QPen(QColor("#00AA44"))
                pen.setWidthF(2.0)
                pen.setCosmetic(True)
                self._calib_overlay.setPen(pen)
                self._calib_overlay.setZValue(100)
                self.addItem(self._calib_overlay)
            self._calib_overlay.setPath(build_calibration_marker_path(self._calib_p1_scene, pos))
            event.accept()
            return
        if self.tool_mode == ToolMode.MEASURE and self._measure_p1 is not None and not self._measure_pinned:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            p2 = self._snap_measure_point(pos, shift_ortho=shift)
            txt = self._update_measure_overlay(self._measure_p1, p2)
            self.status_hint.emit(f"Линейка: {txt} (клик — зафиксировать, Shift — угол 15°, ПКМ/Esc — сброс)")
            event.accept()
            return
        if self.tool_mode in (ToolMode.DRAW_SUPPLY, ToolMode.DRAW_EXHAUST) and self._draw_start_node is not None:
            sys_obj = self._active_draw_system()
            if sys_obj is not None and sys_obj.id is not None:
                tgt = self._resolve_target(pos, sys_obj)
                if self._preview_line is None:
                    self._preview_line = QGraphicsLineItem()
                    color = sys_obj.color_hex or (
                        SUPPLY_COLOR_HEX if self.tool_mode == ToolMode.DRAW_SUPPLY else EXHAUST_COLOR_HEX
                    )
                    pen = QPen(QColor(color))
                    pen.setStyle(Qt.PenStyle.DashLine)
                    pen.setWidthF(2.0)
                    pen.setCosmetic(True)
                    self._preview_line.setPen(pen)
                    self._preview_line.setZValue(50)
                    self.addItem(self._preview_line)
                x0, y0 = self._draw_start_point(tgt.x, tgt.y)
                self._preview_line.setLine(x0, y0, tgt.x, tgt.y)
                if tgt.error:
                    self.status_hint.emit(tgt.error)
                else:
                    length = calc_segment_length_mm((x0, y0), (tgt.x, tgt.y))
                    turn_txt = ""
                    if self._draw_prev_node is not None and length >= 10.0:
                        ang = detect_turn_angle_deg(
                            (self._draw_prev_node.x_mm, self._draw_prev_node.y_mm),
                            (x0, y0),
                            (tgt.x, tgt.y),
                        )
                        if ang >= 10.0:
                            turn_txt = f", поворот {ang:.0f}°"
                    self.status_hint.emit(
                        f"Длина участка ({sys_obj.code}): {length:.0f} мм{turn_txt} ({self.active_section_label()})"
                    )
        super().mouseMoveEvent(event)
    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            if self.tool_mode != ToolMode.SELECT:
                self._cancel_active_operation()
                self.set_tool_mode(self.tool_mode)
                event.accept()
                return
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.scenePos()
            # Ruler (Линейка) mode
            if self.tool_mode == ToolMode.MEASURE:
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                if self._measure_p1 is None or self._measure_pinned:
                    self._clear_measure_overlay()
                    p1 = self._snap_measure_point(pos, shift_ortho=False)
                    self._measure_p1 = p1
                    self._measure_pinned = False
                    self._update_measure_overlay(p1, p1)
                    self.status_hint.emit(
                        "Линейка: укажите 2-ю точку (Shift — привязка угла 15°, ПКМ/Esc — сброс)."
                    )
                else:
                    p2 = self._snap_measure_point(pos, shift_ortho=shift)
                    txt = self._update_measure_overlay(self._measure_p1, p2)
                    self._measure_pinned = True
                    self.status_hint.emit(
                        f"Измерено: {txt} (кликните снова для нового замера, ПКМ/Esc — очистить)"
                    )
                event.accept()
                return
            # Calibration mode
            if self.tool_mode == ToolMode.CALIBRATE:
                if self._calib_p1_scene is None:
                    self._calib_p1_scene = pos
                    self._calib_overlay = QGraphicsPathItem(build_calibration_marker_path(pos))
                    pen = QPen(QColor("#00AA44"))
                    pen.setWidthF(2.0)
                    pen.setCosmetic(True)
                    self._calib_overlay.setPen(pen)
                    self._calib_overlay.setZValue(100)
                    self.addItem(self._calib_overlay)
                    self.status_hint.emit("Калибровка: кликните 2-ю точку на подложке.")
                else:
                    p1_scene = self._calib_p1_scene
                    p2_scene = pos
                    scale = self._underlay_plan.mm_per_px if self._underlay_plan else 10.0
                    p1_px = (p1_scene.x() / scale, p1_scene.y() / scale)
                    p2_px = (p2_scene.x() / scale, p2_scene.y() / scale)
                    self._cancel_active_operation()
                    self.calibration_picked.emit(p1_px, p2_px)
                event.accept()
                return
            # Smart duct drawing mode
            if self.tool_mode in (ToolMode.DRAW_SUPPLY, ToolMode.DRAW_EXHAUST):
                sys_obj = self._active_draw_system()
                if sys_obj is None or sys_obj.id is None:
                    return
                if self._point_in_silencer(pos.x(), pos.y()):
                    self.status_hint.emit(
                        "Здесь стоит глушитель: к нему нельзя подключать трубы. Выберите другую точку."
                    )
                    event.accept()
                    return
                tgt = self._resolve_target(pos, sys_obj)
                if tgt.error:
                    self.status_hint.emit(tgt.error)
                    event.accept()
                    return
                sx, sy = tgt.x, tgt.y
                # --- первая точка трассы ---
                if self._draw_start_node is None:
                    if tgt.is_box and tgt.node is not None:
                        self._draw_start_node = tgt.node
                        self._draw_start_port = tgt.port
                        if tgt.port is not None:
                            self.status_hint.emit(
                                f"Патрубок «{port_title(tgt.node, tgt.port)}»: укажите следующую точку трассы "
                                "или кликните по существующему воздуховоду для врезки (ПКМ — завершить)."
                            )
                        else:
                            box_title = BOX_TITLES.get(tgt.node.node_type, "Оборудование")
                            self.status_hint.emit(
                                f"{box_title}: укажите точку напротив нужной стороны, труба выйдет прямо от неё."
                            )
                        event.accept()
                        return
                    if tgt.node is not None:
                        self._draw_start_node = tgt.node
                        inc0 = self.incident_ducts(tgt.node.id)
                        if len(inc0) == 1:
                            s0 = inc0[0].segment
                            self._draw_prev_diameter_mm = s0.diameter_mm
                            self._draw_prev_duct_shape = s0.duct_shape
                            self._draw_prev_rect_width_mm = s0.rect_width_mm
                            self._draw_prev_rect_height_mm = s0.rect_height_mm
                    else:
                        # Check if user clicked on an existing straight segment -> auto-insert tee!
                        hit = self._find_segment_to_split(pos.x(), pos.y(), sys_obj.id)
                        if hit is not None:
                            d_item, split_xy = hit
                            self._draw_start_node = self._split_segment_with_tee(d_item, split_xy, sys_obj)
                            self._draw_prev_diameter_mm = d_item.segment.diameter_mm
                            self._draw_prev_duct_shape = d_item.segment.duct_shape
                            self._draw_prev_rect_width_mm = d_item.segment.rect_width_mm
                            self._draw_prev_rect_height_mm = d_item.segment.rect_height_mm
                        else:
                            first_type = (
                                NodeType.JUNCTION if self._system_has_root(sys_obj.id) else NodeType.FAN
                            )
                            new_node = NetworkNode(
                                system_id=sys_obj.id,
                                node_type=first_type,
                                x_mm=sx,
                                y_mm=sy,
                                label=sys_obj.code if first_type == NodeType.FAN else "",
                            )
                            if self.on_create_node:
                                self.on_create_node(new_node)
                            self._add_node_item(new_node, sys_obj.color_hex)
                            self._draw_start_node = new_node
                    self.status_hint.emit("Укажите следующую точку трассы (ПКМ — завершить).")
                    event.accept()
                    return
                # --- очередной участок ---
                start_pt = self._draw_start_point(sx, sy)
                joined_existing_seg = False
                # Если пользователь ведёт трубу (например, от «улитки») и кликает прямо по существующему воздуховоду —
                # автоматически врезаем тройник на пересечении луча с этой трубой!
                if tgt.node is None and not tgt.is_box:
                    hit_end = self._find_segment_to_split(pos.x(), pos.y(), sys_obj.id)
                    if hit_end is not None:
                        d_hit, raw_split = hit_end
                        ha, hb = d_hit.end_points()
                        cand_xy = raw_split
                        if abs(sx - start_pt[0]) < 1e-3 and abs(hb[0] - ha[0]) > 1.0:
                            t_seg = (start_pt[0] - ha[0]) / (hb[0] - ha[0])
                            if 0.02 < t_seg < 0.98:
                                cand_xy = (start_pt[0], round(ha[1] + t_seg * (hb[1] - ha[1]), 2))
                        elif abs(sy - start_pt[1]) < 1e-3 and abs(hb[1] - ha[1]) > 1.0:
                            t_seg = (start_pt[1] - ha[1]) / (hb[1] - ha[1])
                            if 0.02 < t_seg < 0.98:
                                cand_xy = (round(ha[0] + t_seg * (hb[0] - ha[0]), 2), start_pt[1])
                        if not self._split_blocked(d_hit, cand_xy) and self._start_link_ok(cand_xy[0], cand_xy[1]):
                            tee_end = self._split_segment_with_tee(d_hit, cand_xy, sys_obj)
                            tgt = _Target(cand_xy[0], cand_xy[1], tee_end, None, False)
                            sx, sy = cand_xy
                            start_pt = self._draw_start_point(sx, sy)
                            joined_existing_seg = True

                # Если пользователь кликнул на патрубок бокса («улитки» / установки), который смещён вбок, —
                # автоматически доводим трассу через аккуратный отвод 90°!
                if (
                    tgt.is_box
                    and tgt.node is not None
                    and tgt.port is not None
                    and not is_angle_multiple(start_pt, (sx, sy))
                ):
                    (_p_xy, (p_nx, p_ny)) = box_ports(tgt.node)[tgt.port]
                    knee_xy = (sx, start_pt[1]) if abs(p_ny) > 0.5 else (start_pt[0], sy)
                    elbow_fit = None
                    if self.catalog_repo is not None:
                        ebs = self.catalog_repo.list_fittings(FittingKind.ELBOW_90, self.active_diameter_mm)
                        elbow_fit = ebs[0] if ebs else None
                    knee_node = NetworkNode(
                        system_id=sys_obj.id,
                        node_type=NodeType.ELBOW,
                        x_mm=knee_xy[0],
                        y_mm=knee_xy[1],
                        fitting_catalog_id=elbow_fit.id if elbow_fit else None,
                    )
                    if self.on_create_node:
                        self.on_create_node(knee_node)
                    self._add_node_item(knee_node, sys_obj.color_hex)
                    seg1 = DuctSegment(
                        system_id=sys_obj.id,
                        start_node_id=self._draw_start_node.id or 0,
                        end_node_id=knee_node.id or 0,
                        diameter_mm=self.active_diameter_mm,
                        duct_shape=self.active_duct_shape,
                        rect_width_mm=self.active_rect_width_mm,
                        rect_height_mm=self.active_rect_height_mm,
                        start_port=self._draw_start_port if self._draw_start_node.node_type in BOX_NODE_TYPES else None,
                    )
                    seg1.length_mm = round(max(self._seg_length_mm(seg1, self._draw_start_node, knee_node), 10.0), 1)
                    seg2 = DuctSegment(
                        system_id=sys_obj.id,
                        start_node_id=knee_node.id or 0,
                        end_node_id=tgt.node.id or 0,
                        diameter_mm=self.active_diameter_mm,
                        duct_shape=self.active_duct_shape,
                        rect_width_mm=self.active_rect_width_mm,
                        rect_height_mm=self.active_rect_height_mm,
                        end_port=tgt.port,
                    )
                    seg2.length_mm = round(max(self._seg_length_mm(seg2, knee_node, tgt.node), 10.0), 1)
                    for seg_k, sn_k, en_k in ((seg1, self._draw_start_node, knee_node), (seg2, knee_node, tgt.node)):
                        if self.on_create_segment:
                            self.on_create_segment(seg_k)
                        self._add_duct_item(seg_k, sn_k, en_k, sys_obj.color_hex)
                    self._cancel_active_operation()
                    self.status_hint.emit("Труба подключена к патрубку через автоматический отвод 90°.")
                    self.network_changed.emit()
                    event.accept()
                    return

                length = calc_segment_length_mm(start_pt, (sx, sy))
                if length < 10.0:
                    event.accept()
                    return
                step = plan_smart_extension(
                    system_id=sys_obj.id,
                    prev_node=self._draw_prev_node,
                    start_node=self._draw_start_node,
                    prev_diameter_mm=self._draw_prev_diameter_mm,
                    target_xy_mm=(sx, sy),
                    new_diameter_mm=self.active_diameter_mm,
                    existing_end_node=tgt.node,
                    catalog_repo=self.catalog_repo,
                    prev_duct_shape=self._draw_prev_duct_shape,
                    prev_rect_width_mm=self._draw_prev_rect_width_mm,
                    prev_rect_height_mm=self._draw_prev_rect_height_mm,
                    new_duct_shape=self.active_duct_shape,
                    new_rect_width_mm=self.active_rect_width_mm,
                    new_rect_height_mm=self.active_rect_height_mm,
                )
                # Persist new and updated nodes
                for upd_node in step.updated_nodes:
                    if self.on_update_node:
                        self.on_update_node(upd_node)
                    if upd_node.id in self._node_items:
                        self._node_items[upd_node.id].refresh_label()
                for n in step.new_nodes:
                    if self.on_create_node:
                        self.on_create_node(n)
                    self._add_node_item(n, sys_obj.color_hex)
                # Resolve segment node IDs when an intermediate REDUCER was inserted
                if len(step.new_segments) == 2 and len(step.new_nodes) >= 1:
                    red_node = next(n for n in step.new_nodes if n.node_type == NodeType.REDUCER)
                    step.new_segments[0].start_node_id = self._draw_start_node.id or 0
                    step.new_segments[0].end_node_id = red_node.id or 0
                    step.new_segments[1].start_node_id = red_node.id or 0
                    step.new_segments[1].end_node_id = step.end_node.id or 0
                    pairs = [
                        (step.new_segments[0], self._draw_start_node, red_node),
                        (step.new_segments[1], red_node, step.end_node),
                    ]
                else:
                    step.new_segments[0].start_node_id = self._draw_start_node.id or 0
                    step.new_segments[0].end_node_id = step.end_node.id or 0
                    pairs = [(step.new_segments[0], self._draw_start_node, step.end_node)]
                # Патрубки и длины у боксов
                if self._draw_start_node.node_type in BOX_NODE_TYPES:
                    pairs[0][0].start_port = self._draw_start_port
                if tgt.is_box:
                    pairs[-1][0].end_port = tgt.port
                for seg, s_n, e_n in pairs:
                    if s_n.node_type in BOX_NODE_TYPES or e_n.node_type in BOX_NODE_TYPES:
                        seg.length_mm = round(max(self._seg_length_mm(seg, s_n, e_n), 10.0), 1)
                for seg, s_n, e_n in pairs:
                    if self.on_create_segment:
                        self.on_create_segment(seg)
                    self._add_duct_item(seg, s_n, e_n, sys_obj.color_hex)
                hint_parts: list[str] = []
                if step.inserted_elbow:
                    hint_parts.append(f"вставлен {step.inserted_elbow.name}")
                if step.inserted_reducer:
                    hint_parts.append(f"вставлен {step.inserted_reducer.name}")
                if tgt.is_box or joined_existing_seg:
                    # Труба дошла до оборудования или врезалась в магистраль: цепочка закончена.
                    self._cancel_active_operation()
                    hint_parts.append(
                        "труба подключена к магистрали через тройник"
                        if joined_existing_seg
                        else "труба подключена к оборудованию, можно начать новую"
                    )
                else:
                    if self._draw_start_node.node_type in BOX_NODE_TYPES:
                        # Для расчёта поворота на следующем узле нужна точка, где труба вышла из бокса
                        self._draw_prev_node = NetworkNode(
                            system_id=sys_obj.id,
                            node_type=NodeType.OPEN_END,
                            x_mm=start_pt[0],
                            y_mm=start_pt[1],
                        )
                    else:
                        self._draw_prev_node = self._draw_start_node
                    self._draw_start_port = None
                    self._draw_start_node = step.end_node
                    self._draw_prev_diameter_mm = self.active_diameter_mm
                    self._draw_prev_duct_shape = self.active_duct_shape
                    self._draw_prev_rect_width_mm = self.active_rect_width_mm
                    self._draw_prev_rect_height_mm = self.active_rect_height_mm
                if hint_parts:
                    self.status_hint.emit("Умное рисование: " + ", ".join(hint_parts))
                self.network_changed.emit()
                event.accept()
                return
        super().mousePressEvent(event)
    # --- Drag-and-Drop from LibraryDock ---
    def dragEnterEvent(self, event: QGraphicsSceneDragDropEvent) -> None:
        if event.mimeData().hasFormat(HVAC_MIME_TYPE):
            event.acceptProposedAction()
        else:
            event.ignore()
    def dragMoveEvent(self, event: QGraphicsSceneDragDropEvent) -> None:
        if event.mimeData().hasFormat(HVAC_MIME_TYPE):
            event.acceptProposedAction()
        else:
            event.ignore()
    def dropEvent(self, event: QGraphicsSceneDragDropEvent) -> None:
        if not event.mimeData().hasFormat(HVAC_MIME_TYPE) or self.catalog_repo is None:
            event.ignore()
            return
        payload = json.loads(bytes(event.mimeData().data(HVAC_MIME_TYPE)).decode("utf-8"))
        category = payload.get("category")
        catalog_id = int(payload.get("catalog_id", 0) or 0)
        if category == "silencer":
            if self._drop_silencer(catalog_id, event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "damper":
            if self._drop_damper(event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "elbow":
            angle = int(payload.get("angle", 90) or 90)
            if self._drop_elbow(angle, event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "tee":
            if self._drop_tee(event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "cross":
            if self._drop_cross(event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "reducer":
            if self._drop_reducer(event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category == "rect_round_reducer":
            if self._drop_rect_round_reducer(event.scenePos()):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        pos = event.scenePos()
        x_mm, y_mm = snap_to_grid(pos.x(), pos.y(), self.grid_step_mm) if self.snap_grid_enabled else (pos.x(), pos.y())
        if category == "radial_fan":
            if self._drop_radial_fan(catalog_id, x_mm, y_mm, raw_pos=pos):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        if category in ("collector", "umbrella", "erv", "supply_unit"):
            if self._drop_box(str(category), x_mm, y_mm, bool(payload.get("heater", False)), raw_pos=pos):
                event.acceptProposedAction()
            else:
                event.ignore()
            return
        sys_obj = self._active_system_for_type(self.active_drop_system)
        if sys_obj is None or sys_obj.id is None:
            event.ignore()
            return
        if category == "terminal":
            term = self.catalog_repo.get_terminal(catalog_id)
            if term is None:
                return
            low_name = term.model_name.lower()
            nearest_any = self._find_nearest_node(pos.x(), pos.y(), None)
            if nearest_any is not None and nearest_any.node_type in (NodeType.OPEN_END, NodeType.TERMINAL):
                target_sys = self._systems_by_id.get(nearest_any.system_id) or sys_obj
                nearest = nearest_any
            else:
                if "приточ" in low_name and self._active_system_for_type(SystemType.SUPPLY) is not None:
                    target_sys = self._active_system_for_type(SystemType.SUPPLY)  # type: ignore[assignment]
                elif ("вытяж" in low_name or "амр" in low_name) and self._active_system_for_type(SystemType.EXHAUST) is not None:
                    target_sys = self._active_system_for_type(SystemType.EXHAUST)  # type: ignore[assignment]
                else:
                    target_sys = sys_obj
                nearest = self._find_nearest_node(pos.x(), pos.y(), target_sys.id)

            nom_flow = round((term.min_flow_m3h + term.max_flow_m3h) / 2.0, 0)
            term_count = sum(
                1 for it in self._node_items.values()
                if it.node.system_id == target_sys.id and it.node.node_type == NodeType.TERMINAL
            ) + 1
            if term.kind == TerminalKind.DIFFUSER:
                prefix = "Д"
            elif term.kind == TerminalKind.GRILLE:
                if "зонт" in low_name:
                    prefix = "ЗК"
                else:
                    prefix = "РП" if target_sys.system_type == SystemType.SUPPLY else "РВ"
            else:
                prefix = "К"

            if nearest is not None and nearest.node_type in (NodeType.OPEN_END, NodeType.TERMINAL):
                nearest.node_type = NodeType.TERMINAL
                nearest.terminal_catalog_id = term.id
                if nearest.flow_m3h <= 0:
                    nearest.flow_m3h = nom_flow
                if not nearest.label:
                    nearest.label = f"{prefix}{term_count}"
                if self.on_update_node:
                    self.on_update_node(nearest)
                self._node_items[nearest.id].refresh_label()  # type: ignore[index]
                self._node_items[nearest.id].update()  # type: ignore[index]
            else:
                node = NetworkNode(
                    system_id=target_sys.id,  # type: ignore[arg-type]
                    node_type=NodeType.TERMINAL,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    terminal_catalog_id=term.id,
                    flow_m3h=nom_flow,
                    label=f"{prefix}{term_count}",
                )
                if self.on_create_node:
                    self.on_create_node(node)
                self._add_node_item(node, target_sys.color_hex)
            self.status_hint.emit(
                f"Размещён элемент {term.model_name} в системе {target_sys.code} (L={nom_flow:.0f} м³/ч)."
            )
            self.network_changed.emit()
            event.acceptProposedAction()
            return
        if category == "fan":
            fan = self.catalog_repo.get_fan(catalog_id)
            if fan is None:
                return
            if fan.fan_type == FanType.RADIAL:
                if self._drop_radial_fan(catalog_id, x_mm, y_mm, raw_pos=pos):
                    event.acceptProposedAction()
                else:
                    event.ignore()
                return
            # Отпустили на трубу: вентилятор встаёт посреди трубы
            hit_duct = self._duct_under_point(pos.x(), pos.y())
            if hit_duct is not None:
                if self._drop_inline_fan(fan, hit_duct, pos):
                    event.acceptProposedAction()
                else:
                    event.ignore()
                return
            existing_fan = next(
                (
                    it.node
                    for it in self._node_items.values()
                    if it.node.system_id == sys_obj.id and it.node.node_type == NodeType.FAN
                ),
                None,
            )
            # Свободный вентилятор без труб переставляем на новое место
            if (
                existing_fan is not None
                and not self.incident_ducts(existing_fan.id)
                and math.hypot(existing_fan.x_mm - x_mm, existing_fan.y_mm - y_mm) > 300.0
            ):
                self._remove_node_only(existing_fan)
                existing_fan = None
            if existing_fan is not None:
                existing_fan.fan_catalog_id = fan.id
                if existing_fan.flow_m3h <= 0 and fan.max_flow_m3h > 0:
                    existing_fan.flow_m3h = float(fan.max_flow_m3h)
                existing_fan.label = f"{sys_obj.code} ({fan.model_name})"
                if self.on_update_node:
                    self.on_update_node(existing_fan)
                self._node_items[existing_fan.id].refresh_label()  # type: ignore[index]
            else:
                node = NetworkNode(
                    system_id=sys_obj.id,
                    node_type=NodeType.FAN,
                    x_mm=x_mm,
                    y_mm=y_mm,
                    fan_catalog_id=fan.id,
                    flow_m3h=float(fan.max_flow_m3h or 0.0),
                    label=f"{sys_obj.code} ({fan.model_name})",
                )
                if self.on_create_node:
                    self.on_create_node(node)
                self._add_node_item(node, sys_obj.color_hex)
            sys_obj.fan_catalog_id = fan.id
            if self.on_update_system:
                self.on_update_system(sys_obj)
            self.status_hint.emit(f"Назначен вентилятор {fan.model_name} на систему {sys_obj.code}.")
            self.network_changed.emit()
            event.acceptProposedAction()
    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self._cancel_active_operation()
            self.set_tool_mode(ToolMode.SELECT)
            event.accept()
            return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace) and self.tool_mode == ToolMode.SELECT:
            self.delete_selected_items()
            event.accept()
            return
        super().keyPressEvent(event)
    def delete_selected_items(self) -> None:
        """Delete selected duct segments and/or nodes (cascading attached segments).
        Глушитель при удалении не рвёт трубу: две трубы склеиваются обратно в одну.
        """
        selected = list(self.selectedItems())
        if not selected:
            return
        for item in selected:
            if isinstance(item, DuctGraphicsItem):
                seg_id = item.segment.id
                self.removeItem(item)
                if seg_id is not None:
                    self._duct_items.pop(seg_id, None)
                    if self.on_delete_segment:
                        self.on_delete_segment(seg_id)
        for item in selected:
            if isinstance(item, NodeGraphicsItem):
                if item.node.node_type in (NodeType.SILENCER, NodeType.DAMPER) and self._remove_silencer_merge(item):
                    continue
                node_id = item.node.id
                # Remove any attached duct graphics items first
                attached = [
                    d_it for d_it in list(self._duct_items.values())
                    if d_it.segment.start_node_id == node_id or d_it.segment.end_node_id == node_id
                ]
                for d_it in attached:
                    self.removeItem(d_it)
                    if d_it.segment.id is not None:
                        self._duct_items.pop(d_it.segment.id, None)
                        if self.on_delete_segment:
                            self.on_delete_segment(d_it.segment.id)
                self.removeItem(item)
                if node_id is not None:
                    self._node_items.pop(node_id, None)
                    if self.on_delete_node:
                        self.on_delete_node(node_id)
        self.bump_topology()
        self.network_changed.emit()
        self.status_hint.emit("Выбранные элементы удалены.")
    def _add_node_item(self, node: NetworkNode, color_hex: str) -> None:
        if node.id is not None:
            if node.node_type == NodeType.ERV:
                color_hex = ERV_COLOR_HEX
            item = NodeGraphicsItem(node, color_hex)
            self.addItem(item)
            self._node_items[node.id] = item
    def _add_duct_item(
        self,
        seg: DuctSegment,
        start_node: NetworkNode,
        end_node: NetworkNode,
        color_hex: str,
    ) -> None:
        if seg.id is not None:
            item = DuctGraphicsItem(seg, start_node, end_node, color_hex, self.render_mode)
            self.addItem(item)
            self._duct_items[seg.id] = item
            self.bump_topology()
