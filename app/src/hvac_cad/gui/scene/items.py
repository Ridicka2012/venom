"""QGraphicsItem implementations for ducts, GOST network nodes, and calibration overlays.

Воздуховод рисуется двумя линиями реальной ширины. Повороты (отводы) рисуются дугами,
тройники и крестовины — как врезка, а сам фитинг обозначен линиями стыков по размерам Арктос.
Гибкие воздуховоды — волнистыми стенками. Шумоглушитель — прямоугольник с перегородками
на месте трубы. Переход между диаметрами — трапеция длиной L из каталога со сноской;
у одностороннего перехода труба на малом конце смещена на (Ø1 − Ø2)/2.
Коллектор, ПВУ и приточная установка — прямоугольники, труба подходит к их краю.
Форма зависит от соседних труб, поэтому геометрия считается через
сцену (PlanScene.incident_ducts) и кэшируется до изменения топологии.
"""
from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
    QTransform,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsSimpleTextItem,
    QStyleOptionGraphicsItem,
    QWidget,
)

from hvac_cad.domain.duct_kinds import is_flexible_segment
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    PORTED_BOX_TYPES,
    UNIT_NODE_TYPES,
    DuctRenderMode,
    NodeType,
    TerminalKind,
    UnitPort,
)
from hvac_cad.domain.project_models import DuctSegment, NetworkNode
from hvac_cad.gui.scene.box_geometry import (
    BOX_TITLES,
    box_ports,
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
    reducer_callout_anchor,
    reducer_callout_text,
    reducer_small_shift,
)

Point = tuple[float, float]


def _qpoly(points: list[Point]) -> QPolygonF:
    return QPolygonF([QPointF(p[0], p[1]) for p in points])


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


class _ScreenLabel(QGraphicsSimpleTextItem):
    """Подпись постоянного экранного размера.

    Рисуется только если подпись помещается на видимой части трубы при текущем масштабе,
    поэтому на коротких участках подписи не накладываются друг на друга.
    """

    def __init__(self, parent: QGraphicsItem) -> None:
        super().__init__(parent)
        self.room_mm: float = 1.0e9  # длина видимой части трубы, мм

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        sc = self.scene()
        if sc is not None and getattr(sc, "hide_all_labels", False):
            return
        scale = 1.0
        if widget is not None:
            view = widget.parentWidget()
            if view is not None and hasattr(view, "transform"):
                scale = max(view.transform().m11(), 1e-9)
        need_px = self.boundingRect().width() + 12.0
        if self.room_mm * scale < need_px:
            return
        super().paint(painter, option, widget)


class _ReducerCallout(QGraphicsItem):
    """Сноска-выноска перехода: тонкая линия под 45°, полка и подпись (размеры в пикселях экрана)."""

    LEADER_PX = 26.0

    def __init__(self, parent: QGraphicsItem) -> None:
        super().__init__(parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(5)
        self._text = ""
        self._color = QColor("#000000")
        self._font = QFont("Segoe UI", 8)
        self._text_w = 0.0
        self._text_h = 12.0
        self._dx_px = self.LEADER_PX
        self._dy_px = -self.LEADER_PX

    def set_content(
        self,
        text: str,
        color: QColor,
        dx_px: float | None = None,
        dy_px: float | None = None,
    ) -> None:
        self.prepareGeometryChange()
        self._text = text
        self._color = QColor(color)
        if dx_px is not None:
            self._dx_px = float(dx_px)
        if dy_px is not None:
            self._dy_px = float(dy_px)
        fm = QFontMetricsF(self._font)
        self._text_w = fm.horizontalAdvance(text)
        self._text_h = fm.height()
        self.update()

    def _shelf_endpoints(self) -> tuple[float, float, float]:
        shelf_w = self._text_w + 8.0
        if self._dx_px >= 0.0:
            return self._dx_px, self._dx_px + shelf_w, self._dx_px
        return self._dx_px, self._dx_px - shelf_w, self._dx_px - shelf_w

    def boundingRect(self) -> QRectF:
        x1, x2, _sleft = self._shelf_endpoints()
        y1 = self._dy_px
        min_x = min(0.0, x1, x2) - 4.0
        max_x = max(0.0, x1, x2) + 6.0
        min_y = min(0.0, y1 - self._text_h - 6.0) - 3.0
        max_y = max(0.0, y1 + 4.0) + 3.0
        return QRectF(min_x, min_y, max_x - min_x, max_y - min_y)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget
        sc = self.scene()
        if sc is not None and getattr(sc, "hide_all_labels", False):
            return
        if not self._text:
            return
        x1, x2, s_left = self._shelf_endpoints()
        y1 = self._dy_px
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255, 215)))
        painter.drawRoundedRect(
            QRectF(s_left + 1.0, y1 - self._text_h - 1.0, self._text_w + 6.0, self._text_h),
            2.0,
            2.0,
        )
        pen = QPen(self._color)
        pen.setWidthF(1.1)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(QBrush(self._color))
        painter.drawEllipse(QPointF(0.0, 0.0), 2.0, 2.0)
        painter.drawLine(QPointF(0.0, 0.0), QPointF(x1, y1))
        painter.drawLine(QPointF(x1, y1), QPointF(x2, y1))
        painter.setFont(self._font)
        painter.setPen(QPen(QColor("#111111")))
        painter.drawText(QPointF(s_left + 4.0, y1 - 3.0), self._text)


class _DuctGeom:
    """Готовая геометрия одного участка (в мм)."""

    __slots__ = (
        "bodies",
        "walls",
        "polylines",
        "axis_lines",
        "arcs",
        "arrow",
        "rect",
        "label_anchor",
        "label_shift",
        "label_len",
    )

    def __init__(self) -> None:
        self.bodies: list[list[Point]] = []
        self.walls: list[tuple[Point, Point]] = []
        self.polylines: list[list[Point]] = []  # волнистые стенки гибких воздуховодов
        self.axis_lines: list[tuple[Point, Point]] = []
        self.arcs: list[ElbowGeometry] = []
        self.arrow: list[Point] | None = None
        self.rect: QRectF = QRectF()
        self.label_anchor: Point = (0.0, 0.0)
        self.label_shift: tuple[float, float] = (4.0, -15.0)
        self.label_len: float = 0.0


class DuctGraphicsItem(QGraphicsItem):
    """Graphical representation of a straight round duct segment in mm coordinates."""

    def __init__(
        self,
        segment: DuctSegment,
        start_node: NetworkNode,
        end_node: NetworkNode,
        color_hex: str,
        render_mode: DuctRenderMode = DuctRenderMode.DOUBLE_LINE,
    ) -> None:
        super().__init__()
        self._busy = False  # защита от зацикливания при расчёте смещения у перехода
        self.segment = segment
        self.start_node = start_node
        self.end_node = end_node
        self.color = QColor(color_hex)
        self.render_mode = render_mode
        self._geom_cache: _DuctGeom | None = None
        self._geom_version: int = -2
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(10)
        self._label_item = _ScreenLabel(self)
        self._label_item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        font = QFont("Segoe UI", 8)
        font.setBold(True)
        self._label_item.setFont(font)
        self._label_item.setBrush(QBrush(self.color.darker(125)))
        self.refresh_label_text()

    # ------------------------------------------------------------------ helpers
    def raw_end_points(self) -> tuple[Point, Point]:
        """Концы трубы без учёта смещения у одностороннего перехода."""
        return segment_end_points(
            self.start_node,
            self.end_node,
            self.segment.start_port,
            self.segment.end_port,
        )

    def _reducer_shift_at(self, node: NetworkNode, p_node: Point, p_far: Point) -> Point:
        """Смещение конца трубы у одностороннего перехода.

        Ненулевое только у трубы малого диаметра, примыкающей к переходу Тип 2:
        её ось смещена на (Ø1 − Ø2) / 2 в сторону прямой стенки.
        """
        zero: Point = (0.0, 0.0)
        if node.node_type != NodeType.REDUCER or node.id is None:
            return zero
        type_raw = getattr(node.reducer_type, "value", node.reducer_type)
        if type_raw != "side":
            return zero
        sc = self.scene()
        if sc is None or not hasattr(sc, "incident_ducts"):
            return zero
        incident = sc.incident_ducts(node.id)
        if len(incident) != 2 or not any(it is self for it in incident):
            return zero
        other = incident[0] if incident[1] is self else incident[1]
        if other is self:
            return zero
        d_me = self.segment.plan_width_mm
        d_ot = other.segment.plan_width_mm
        if d_me >= d_ot - 0.5:
            return zero  # это труба большой ширины: смещения нет
        big_dir = other.dir_from_node(node.id)
        if big_dir is None:
            return zero
        u: Point = (-big_dir[0], -big_dir[1])
        flat_raw = getattr(node.reducer_flat_side, "value", node.reducer_flat_side)
        shift = reducer_small_shift(u, d_ot, d_me, True, str(flat_raw))
        # Переход рисуется только на прямом участке
        vx = p_far[0] - (p_node[0] + shift[0])
        vy = p_far[1] - (p_node[1] + shift[1])
        hyp = math.hypot(vx, vy)
        if hyp < 1e-6:
            return zero
        if (vx / hyp) * big_dir[0] + (vy / hyp) * big_dir[1] > -0.94:
            return zero
        return shift

    def end_points(self) -> tuple[Point, Point]:
        """Фактические концы трубы.

        У коллектора, ПВУ и установки — точка на краю бокса;
        у одностороннего перехода малая труба сдвинута вбок.
        """
        a, b = self.raw_end_points()
        if self._busy:
            return a, b
        self._busy = True
        try:
            if self.start_node.node_type == NodeType.REDUCER:
                s = self._reducer_shift_at(self.start_node, a, b)
                a = (a[0] + s[0], a[1] + s[1])
            if self.end_node.node_type == NodeType.REDUCER:
                s = self._reducer_shift_at(self.end_node, b, a)
                b = (b[0] + s[0], b[1] + s[1])
        finally:
            self._busy = False
        return a, b

    def axis_length(self) -> float:
        a, b = self.end_points()
        return math.hypot(b[0] - a[0], b[1] - a[1])

    def dir_from_node(self, node_id: int | None) -> Point | None:
        """Единичный вектор от указанного узла к другому концу участка."""
        p1, p2 = self.end_points()
        if self.start_node.id == node_id:
            return unit_vector(p1, p2)
        return unit_vector(p2, p1)

    def _single_line_trim(self, a: Point, b: Point) -> tuple[Point, Point]:
        """Однолинейный режим: у переходов трубу обрезаем по половине длины перехода."""
        sc = self.scene()
        if sc is None or not hasattr(sc, "reducer_geometry"):
            return a, b
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        if length < 1.0:
            return a, b
        u = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        ta = 0.0
        tb = 0.0
        if self.start_node.node_type == NodeType.REDUCER:
            rg = sc.reducer_geometry(self.start_node)
            if rg is not None:
                ta = min(rg.length_mm / 2.0, length * 0.45)
        elif self.start_node.node_type == NodeType.DAMPER:
            ta = min(damper_half_length_mm(self.segment.plan_width_mm, True), length * 0.4)
        if self.end_node.node_type == NodeType.REDUCER:
            rg = sc.reducer_geometry(self.end_node)
            if rg is not None:
                tb = min(rg.length_mm / 2.0, length * 0.45)
        elif self.end_node.node_type == NodeType.DAMPER:
            tb = min(damper_half_length_mm(self.segment.plan_width_mm, True), length * 0.4)
        return (
            (a[0] + u[0] * ta, a[1] + u[1] * ta),
            (b[0] - u[0] * tb, b[1] - u[1] * tb),
        )

    # ------------------------------------------------------------------ geometry
    def _geom(self) -> _DuctGeom:
        sc = self.scene()
        version = getattr(sc, "topology_version", -1) if sc is not None else -1
        if self._geom_cache is None or self._geom_version != version:
            try:
                self._geom_cache = self._compute_geom(use_topology=True)
            except Exception:
                # Запасной вариант: простой прямоугольник без отводов и врезок.
                self._geom_cache = self._compute_geom(use_topology=False)
            self._geom_version = version
        return self._geom_cache

    def _analyse_end(
        self,
        at_start: bool,
        a: Point,
        u: Point,
        n: Point,
        diam: float,
    ) -> dict:
        """Что происходит на конце участка: отвод, врезка тройника или крестовины, глушитель, переход или просто конец."""
        res: dict = {"trim": 0.0, "arc": None, "wall": {}, "gaps": []}
        node = self.start_node if at_start else self.end_node
        sc = self.scene()
        if sc is None or node.id is None or not hasattr(sc, "incident_ducts"):
            return res
        if node.node_type in (NodeType.FAN, NodeType.TERMINAL):
            return res
        if node.node_type in BOX_NODE_TYPES:
            # Труба уже заканчивается на краю бокса (см. end_points), обрезать нечего.
            return res
        if node.node_type == NodeType.SILENCER:
            # В зоне глушителя трубу не рисуем: там стоит прямоугольник глушителя.
            half = 450.0
            if hasattr(sc, "silencer_dims"):
                half = sc.silencer_dims(node)[0] / 2.0
            res["trim"] = min(half, self.axis_length() * 0.9)
            return res
        if node.node_type == NodeType.DAMPER:
            # В зоне дроссель-клапана трубу обрезаем до фланцев клапана.
            half = damper_half_length_mm(diam, False)
            res["trim"] = min(half, self.axis_length() * 0.4)
            return res
        if node.node_type == NodeType.REDUCER and hasattr(sc, "reducer_geometry"):
            # В зоне перехода трубу не рисуем: там стоит трапеция перехода.
            rg = sc.reducer_geometry(node)
            if rg is not None:
                res["trim"] = min(rg.length_mm / 2.0, self.axis_length() * 0.9)
                return res
        incident = sc.incident_ducts(node.id)
        if not any(it is self for it in incident):
            return res
        corner = (node.x_mm, node.y_mm)
        length = self.axis_length()
        # --- Два участка в узле: поворот (отвод) ---
        if len(incident) == 2:
            other = incident[0] if incident[1] is self else incident[1]
            my_dir = u if at_start else (-u[0], -u[1])
            other_dir = other.dir_from_node(node.id)
            if other_dir is None:
                return res
            my_id = self.segment.id or 0
            other_id = other.segment.id or 0
            if my_id <= other_id:
                dir_a, dir_b, la, lb = my_dir, other_dir, length, other.axis_length()
            else:
                dir_a, dir_b, la, lb = other_dir, my_dir, other.axis_length(), length
            dmin = min(self.segment.plan_width_mm, other.segment.plan_width_mm)
            eg = elbow_bend_geometry(corner, dir_a, dir_b, dmin, la, lb)
            if eg is not None:
                res["trim"] = eg.trim_mm
                if my_id <= other_id:
                    res["arc"] = eg  # дугу рисует только один из двух участков
            return res
        # --- Три и больше участков: тройник или крестовина (врезка) ---
        if len(incident) >= 3:
            dirs: list[Point] = []
            for it in incident:
                d = it.dir_from_node(node.id)
                if d is None:
                    return res
                dirs.append(d)
            diams = [it.segment.plan_width_mm for it in incident]
            ids = [it.segment.id or 0 for it in incident]
            pair = _pick_main_pair(dirs, diams, ids)
            if pair is None:
                return res
            i, j = pair
            mx = dirs[i][0] - dirs[j][0]
            my = dirs[i][1] - dirs[j][1]
            ml = math.hypot(mx, my)
            if ml < 1e-9:
                return res
            main_axis = (mx / ml, my / ml)
            main_d = max(diams[i], diams[j])
            idx_self = next(k for k, it in enumerate(incident) if it is self)
            if idx_self in (i, j):
                # Мы — основная труба: в стенке делаем «окна» под отводы.
                for k, it in enumerate(incident):
                    if k in (i, j):
                        continue
                    op = tee_opening(
                        corner, main_axis, main_d, dirs[k], it.segment.plan_width_mm
                    )
                    if op is None:
                        continue
                    mp, p1, p2 = op
                    s1 = (p1[0] - a[0]) * u[0] + (p1[1] - a[1]) * u[1]
                    s2 = (p2[0] - a[0]) * u[0] + (p2[1] - a[1]) * u[1]
                    side = 1 if (mp[0] * n[0] + mp[1] * n[1]) > 0 else -1
                    res["gaps"].append((side, min(s1, s2), max(s1, s2)))
            else:
                # Мы — отвод: стенки начинаются на стенке основной трубы.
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

    def _compute_geom(self, use_topology: bool) -> _DuctGeom:
        g = _DuctGeom()
        seg = self.segment
        a, b = self.end_points()
        length = math.hypot(b[0] - a[0], b[1] - a[1])
        diam = seg.plan_width_mm
        half = diam / 2.0
        margin = half + 80.0
        if length < 1.0:
            g.rect = QRectF(a[0] - margin, a[1] - margin, 2 * margin, 2 * margin)
            g.label_anchor = a
            g.label_len = 0.0
            return g
        u: Point = ((b[0] - a[0]) / length, (b[1] - a[1]) / length)
        n: Point = (-u[1], u[0])

        def pt(sign: int, s: float) -> Point:
            return (
                a[0] + u[0] * s + n[0] * half * sign,
                a[1] + u[1] * s + n[1] * half * sign,
            )

        if use_topology:
            res_s = self._analyse_end(True, a, u, n, diam)
            res_e = self._analyse_end(False, a, u, n, diam)
        else:
            res_s = {"trim": 0.0, "arc": None, "wall": {}, "gaps": []}
            res_e = {"trim": 0.0, "arc": None, "wall": {}, "gaps": []}
        lo = {1: res_s["trim"], -1: res_s["trim"]}
        hi = {1: length - res_e["trim"], -1: length - res_e["trim"]}
        for side, s in res_s["wall"].items():
            lo[side] = max(lo[side], s)
        for side, s in res_e["wall"].items():
            hi[side] = min(hi[side], s)
        gaps: dict[int, list[tuple[float, float]]] = {1: [], -1: []}
        for side, s0, s1 in res_s["gaps"] + res_e["gaps"]:
            gaps[side].append((s0, s1))
        flexible = is_flexible_segment(seg) and not seg.is_rect
        wave_amp = diam * 0.10
        wave_len = max(diam * 0.55, 40.0)
        if hi[1] - lo[1] > 1.0 and hi[-1] - lo[-1] > 1.0:
            g.bodies.append([pt(1, lo[1]), pt(1, hi[1]), pt(-1, hi[-1]), pt(-1, lo[-1])])
        for sign in (1, -1):
            if hi[sign] - lo[sign] <= 1.0:
                continue
            for s0, s1 in subtract_intervals(lo[sign], hi[sign], gaps[sign]):
                p0 = pt(sign, s0)
                p1 = pt(sign, s1)
                if flexible:
                    g.polylines.append(wavy_polyline(p0, p1, wave_amp, wave_len))
                else:
                    g.walls.append((p0, p1))
        axis_lo = res_s["trim"]
        axis_hi = length - res_e["trim"]
        if axis_hi - axis_lo > 1.0:
            g.axis_lines.append(
                (
                    (a[0] + u[0] * axis_lo, a[1] + u[1] * axis_lo),
                    (a[0] + u[0] * axis_hi, a[1] + u[1] * axis_hi),
                )
            )
        for res in (res_s, res_e):
            if res["arc"] is not None:
                g.arcs.append(res["arc"])
        # Стрелка направления потока
        sc = self.scene()
        sign_flow = 0
        if use_topology and sc is not None and hasattr(sc, "flow_sign"):
            sign_flow = sc.flow_sign(seg)
        vis = axis_hi - axis_lo
        g.label_len = max(vis, 0.0)
        arrow_len = min(max(diam * 0.9, 110.0), 320.0)
        s_mid = (axis_lo + axis_hi) / 2.0
        if sign_flow != 0 and vis >= arrow_len * 3.0:
            d = (u[0] * sign_flow, u[1] * sign_flow)
            cx = a[0] + u[0] * s_mid
            cy = a[1] + u[1] * s_mid
            tip = (cx + d[0] * arrow_len * 0.5, cy + d[1] * arrow_len * 0.5)
            back = (cx - d[0] * arrow_len * 0.5, cy - d[1] * arrow_len * 0.5)
            w = min(half * 0.7, arrow_len * 0.38)
            g.arrow = [
                tip,
                (back[0] + n[0] * w, back[1] + n[1] * w),
                (back[0] - n[0] * w, back[1] - n[1] * w),
            ]
        # Положение подписи: над трубой
        n_up = n if n[1] < 0 else (-n[0], -n[1])
        if abs(n[1]) < 1e-6:
            n_up = n if n[0] > 0 else (-n[0], -n[1])
        off = half + 30.0
        g.label_anchor = (
            a[0] + u[0] * s_mid + n_up[0] * off,
            a[1] + u[1] * s_mid + n_up[1] * off,
        )
        g.label_shift = (4.0, -15.0) if n_up[1] < -0.3 else (4.0, -7.0)
        # Ограничивающий прямоугольник
        xs = [a[0], b[0]]
        ys = [a[1], b[1]]
        for arc in g.arcs:
            for p in arc.outer_pts + arc.inner_pts:
                xs.append(p[0])
                ys.append(p[1])
        g.rect = QRectF(
            min(xs) - margin,
            min(ys) - margin,
            max(xs) - min(xs) + 2 * margin,
            max(ys) - min(ys) + 2 * margin,
        )
        return g

    # ------------------------------------------------------------------ labels / updates
    def refresh_label_text(self) -> None:
        txt = self.segment.short_section_label
        if self.segment.flow_m3h > 0:
            txt += f" / L{self.segment.flow_m3h:.0f}"
        self._label_item.setText(txt)
        g = self._geom()
        self._label_item.room_mm = g.label_len
        self._label_item.setPos(g.label_anchor[0], g.label_anchor[1])
        self._label_item.setTransform(QTransform.fromTranslate(g.label_shift[0], g.label_shift[1]))

    def _refresh_label(self) -> None:
        self.refresh_label_text()

    def set_render_mode(self, mode: DuctRenderMode) -> None:
        if self.render_mode != mode:
            self.prepareGeometryChange()
            self.render_mode = mode
            self.update()

    def update_geometry(self) -> None:
        sc = self.scene()
        if sc is not None and hasattr(sc, "bump_topology"):
            sc.bump_topology()
        else:
            self.prepareGeometryChange()
            self._geom_cache = None
            self.refresh_label_text()
            self.update()

    # ------------------------------------------------------------------ Qt API
    def boundingRect(self) -> QRectF:
        return self._geom().rect

    def shape(self) -> QPainterPath:
        a, b = self.end_points()
        path = QPainterPath()
        path.moveTo(a[0], a[1])
        path.lineTo(b[0], b[1])
        stroker = QPainterPathStroker()
        stroker.setWidth(max(self.segment.plan_width_mm, 160.0))
        return stroker.createStroke(path)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget
        selected = self.isSelected()
        if self.render_mode == DuctRenderMode.SINGLE_LINE:
            pen = QPen(QColor("#FF9900") if selected else self.color)
            pen.setWidthF(3.5 if selected else 2.5)
            pen.setCosmetic(True)
            if is_flexible_segment(self.segment):
                pen.setStyle(Qt.PenStyle.DashLine)
            else:
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            a, b = self.end_points()
            a, b = self._single_line_trim(a, b)
            painter.drawLine(QPointF(a[0], a[1]), QPointF(b[0], b[1]))
            return
        g = self._geom()
        # Заливка
        fill = QColor(self.color)
        fill.setAlpha(100 if selected else 60)
        painter.setBrush(QBrush(fill))
        painter.setPen(Qt.PenStyle.NoPen)
        for poly in g.bodies:
            painter.drawPolygon(_qpoly(poly))
        for arc in g.arcs:
            painter.drawPolygon(_qpoly(arc.outer_pts + list(reversed(arc.inner_pts))))
        # Стенки
        painter.setBrush(Qt.BrushStyle.NoBrush)
        wall_pen = QPen(QColor("#FF9900") if selected else self.color)
        wall_pen.setWidthF(2.4 if selected else 1.6)
        wall_pen.setCosmetic(True)
        painter.setPen(wall_pen)
        for p, q in g.walls:
            painter.drawLine(QPointF(*p), QPointF(*q))
        for pl in g.polylines:
            painter.drawPolyline(_qpoly(pl))
        for arc in g.arcs:
            painter.drawPolyline(_qpoly(arc.outer_pts))
            painter.drawPolyline(_qpoly(arc.inner_pts))
        # Осевая штриховая
        axis_pen = QPen(self.color.darker(110))
        axis_pen.setWidthF(1.0)
        axis_pen.setStyle(Qt.PenStyle.DashDotLine)
        axis_pen.setCosmetic(True)
        painter.setPen(axis_pen)
        for p, q in g.axis_lines:
            painter.drawLine(QPointF(*p), QPointF(*q))
        for arc in g.arcs:
            painter.drawPolyline(_qpoly(arc.axis_pts))
        # Стрелка потока
        if g.arrow is not None:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QBrush(self.color.darker(150)))
            painter.drawPolygon(_qpoly(g.arrow))


class NodeGraphicsItem(QGraphicsItem):
    """Graphical representation of a network node using GOST 21.602-2016 symbols."""

    def __init__(self, node: NetworkNode, color_hex: str) -> None:
        super().__init__()
        self.node = node
        self.color = QColor(color_hex)
        # Параметры глушителя (уточняются сценой в refresh_silencer_geometry)
        self._sil_len: float = 900.0
        self._sil_diam: float = 160.0
        ang = math.radians(node.rotation_deg or 0.0)
        self._sil_dir: Point = (math.cos(ang), math.sin(ang))
        # Параметры перехода (уточняются сценой в refresh_reducer_geometry)
        self._red_real: ReducerGeometry | None = None
        self._red_single: ReducerGeometry | None = None
        self._red_extent: float = 115.0
        self._callout: _ReducerCallout | None = None
        # Параметры тройника и крестовины (уточняются в refresh_fitting_geometry)
        self._fit_real: FittingGeometry | None = None
        self._fit_single: FittingGeometry | None = None
        self._fit_extent: float = 90.0
        self._fit_path: QPainterPath | None = None
        self.setPos(node.x_mm, node.y_mm)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(20)
        self._text = QGraphicsSimpleTextItem(self)
        self._text.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        font = QFont("Segoe UI", 8)
        font.setBold(True)
        self._text.setFont(font)
        self._text.setBrush(QBrush(self.color.darker(140)))
        # Подписи патрубков и нагревателя (у установок и радиальной «улитки»)
        self._port_labels: dict[UnitPort, _ScreenLabel] = {}
        self._heater_label: _ScreenLabel | None = None
        if node.node_type in PORTED_BOX_TYPES:
            for port in box_ports(node):
                self._port_labels[port] = self._make_small_label()
            if node.node_type in UNIT_NODE_TYPES:
                self._heater_label = self._make_small_label()
        self.refresh_label()

    def _make_small_label(self) -> _ScreenLabel:
        lab = _ScreenLabel(self)
        lab.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        lab.setFont(QFont("Segoe UI", 7))
        lab.setBrush(QBrush(self.color.darker(140)))
        return lab

    # ------------------------------------------------------------------ глушитель
    def _is_silencer(self) -> bool:
        return self.node.node_type == NodeType.SILENCER

    def _is_damper(self) -> bool:
        return self.node.node_type == NodeType.DAMPER

    def _is_box(self) -> bool:
        return self.node.node_type in BOX_NODE_TYPES

    def _is_reducer(self) -> bool:
        return self.node.node_type == NodeType.REDUCER

    def _is_fitting(self) -> bool:
        return self.node.node_type in (NodeType.JUNCTION, NodeType.CROSS)

    def _damper_axis_and_diam(self) -> tuple[Point, float]:
        """Единичный вектор оси и ширина трубы под дроссель-клапаном."""
        sc = self.scene()
        diam = 160.0
        if sc is not None and self.node.id is not None and hasattr(sc, "incident_ducts"):
            ducts = sc.incident_ducts(self.node.id)
            if ducts:
                diam = max(it.segment.plan_width_mm for it in ducts)
                d = ducts[0].dir_from_node(self.node.id)
                if d is not None:
                    return d, diam
        ang = math.radians(self.node.rotation_deg or 0.0)
        return (math.cos(ang), math.sin(ang)), diam

    def silencer_axis(self) -> Point:
        """Единичный вектор оси глушителя."""
        return self._sil_dir

    def _sil_width(self) -> float:
        return max(self._sil_diam * 1.3, self._sil_diam + 80.0)

    def _silencer_corners(self) -> list[Point]:
        ux, uy = self._sil_dir
        nx, ny = -uy, ux
        hl = self._sil_len / 2.0
        hw = self._sil_width() / 2.0
        out: list[Point] = []
        for sl, sw in ((hl, hw), (hl, -hw), (-hl, -hw), (-hl, hw)):
            out.append((ux * sl + nx * sw, uy * sl + ny * sw))
        return out

    def refresh_silencer_geometry(self) -> None:
        """Взять размеры глушителя из справочника и направление — из подходящих труб."""
        if not self._is_silencer():
            return
        sc = self.scene()
        new_len, new_diam = 900.0, 160.0
        if sc is not None and hasattr(sc, "silencer_dims"):
            new_len, new_diam = sc.silencer_dims(self.node)
        new_dir = self._sil_dir
        if sc is not None and self.node.id is not None and hasattr(sc, "incident_ducts"):
            ducts = sc.incident_ducts(self.node.id)
            fallback_dir: Point | None = None
            for it in ducts:
                d = it.dir_from_node(self.node.id)
                if d is None:
                    continue
                if fallback_dir is None:
                    fallback_dir = d
                other = it.end_node if it.start_node.id == self.node.id else it.start_node
                if other.node_type != NodeType.REDUCER:
                    new_dir = d
                    fallback_dir = None
                    break
            if fallback_dir is not None:
                new_dir = fallback_dir
        changed = (
            abs(new_len - self._sil_len) > 1e-6
            or abs(new_diam - self._sil_diam) > 1e-6
            or abs(new_dir[0] - self._sil_dir[0]) > 1e-6
            or abs(new_dir[1] - self._sil_dir[1]) > 1e-6
        )
        if changed:
            self.prepareGeometryChange()
            self._sil_len = float(new_len)
            self._sil_diam = float(new_diam)
            self._sil_dir = new_dir
            self.refresh_label()
        else:
            self.update()

    # ------------------------------------------------------------------ переход
    def _is_single_line(self) -> bool:
        sc = self.scene()
        return sc is not None and getattr(sc, "render_mode", None) == DuctRenderMode.SINGLE_LINE

    def _active_red(self) -> ReducerGeometry | None:
        """Геометрия перехода для текущего режима (двухлинейный или однолинейный)."""
        if not self._is_reducer():
            return None
        return self._red_single if self._is_single_line() else self._red_real

    def _local_polygon(self, g: ReducerGeometry) -> list[Point]:
        cx, cy = self.node.x_mm, self.node.y_mm
        return [(p[0] - cx, p[1] - cy) for p in g.polygon]

    def _ensure_callout(self) -> _ReducerCallout:
        if self._callout is None:
            self._callout = _ReducerCallout(self)
        return self._callout

    def apply_scene_callout(
        self,
        anchor: Point | None,
        text: str,
        dx_px: float = 26.0,
        dy_px: float = -26.0,
        visible: bool = True,
    ) -> None:
        """Установить универсальную выносную сноску по расчёту сцены."""
        sc = self.scene()
        hide_all = bool(sc is not None and getattr(sc, "hide_all_labels", False))
        if not visible or not text or anchor is None:
            if self._callout is not None:
                self._callout.setVisible(False)
            if not self._is_box():
                self._text.setVisible((not visible) and (not hide_all))
            else:
                self._text.setVisible(not hide_all)
            return
        co = self._ensure_callout()
        co.setPos(anchor[0] - self.node.x_mm, anchor[1] - self.node.y_mm)
        co.set_content(text, self.color.darker(145), dx_px, dy_px)
        co.setVisible(not hide_all)
        if not self._is_box():
            self._text.setVisible(False)

    def _update_callout(self) -> None:
        sc = self.scene()
        if sc is not None and hasattr(sc, "show_callouts") and not getattr(sc, "show_callouts", True):
            if self._callout is not None:
                self._callout.setVisible(False)
            return
        if sc is not None and hasattr(sc, "has_universal_callouts"):
            # Универсальная раскладка сносок управляется на уровне PlanScene
            return
        g = self._active_red()
        if g is None:
            if self._callout is not None:
                self._callout.setVisible(False)
            return
        co = self._ensure_callout()
        ax, ay = reducer_callout_anchor(g)
        co.setPos(ax - self.node.x_mm, ay - self.node.y_mm)
        co.set_content(reducer_callout_text(g), self.color.darker(140))
        co.setVisible(True)

    def refresh_reducer_geometry(self) -> None:
        """Взять трапецию перехода у сцены (по соседним трубам) и обновить сноску.

        Для тройника и крестовины здесь же пересчитывается геометрия фитинга
        (сцена вызывает этот метод у всех узлов при любой смене топологии)."""
        if self._is_fitting():
            self.refresh_fitting_geometry()
            return
        if not self._is_reducer():
            if self._red_real is not None or self._red_single is not None or self._callout is not None:
                self.prepareGeometryChange()
                self._red_real = None
                self._red_single = None
                self._red_extent = 115.0
                if self._callout is not None:
                    self._callout.setVisible(False)
            return
        sc = self.scene()
        real = single = None
        if sc is not None and hasattr(sc, "reducer_geometry"):
            real = sc.reducer_geometry(self.node, False)
            single = sc.reducer_geometry(self.node, True)
        self.prepareGeometryChange()
        self._red_real = real
        self._red_single = single
        cx, cy = self.node.x_mm, self.node.y_mm
        ext = 115.0
        for g in (real, single):
            if g is None:
                continue
            for p in g.polygon:
                ext = max(ext, math.hypot(p[0] - cx, p[1] - cy) + 60.0)
        self._red_extent = ext
        self._update_callout()
        self.update()

    def _paint_reducer(self, painter: QPainter, selected: bool) -> None:
        g = self._active_red()
        if g is None:
            # Нет двух труб разных диаметров на одной прямой: нейтральная точка
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            painter.drawEllipse(QPointF(0, 0), 45.0, 45.0)
            if selected:
                self._paint_selection_ring(painter)
            return
        single = self._is_single_line()
        poly = _qpoly(self._local_polygon(g))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawPolygon(poly)
        if not single:
            tint = QColor(self.color)
            tint.setAlpha(100 if selected else 60)
            painter.setBrush(QBrush(tint))
            painter.drawPolygon(poly)
        outline = QPen(QColor("#FF9900") if selected else self.color)
        outline.setWidthF(2.4 if selected else 1.6)
        outline.setCosmetic(True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(outline)
        painter.drawPolygon(poly)
        sc = self.scene()
        is_shape_trans = False
        if sc is not None and self.node.id is not None and hasattr(sc, "incident_ducts"):
            inc = sc.incident_ducts(self.node.id)
            if len(inc) == 2 and inc[0].segment.is_rect != inc[1].segment.is_rect:
                is_shape_trans = True
        cx, cy = self.node.x_mm, self.node.y_mm
        if is_shape_trans and not single and len(g.polygon) == 4:
            # Грани пирамидально-конического перехода прям.↔кругл. по ГОСТ 21.205
            crease = QPen(self.color.darker(115))
            crease.setWidthF(1.0)
            crease.setCosmetic(True)
            painter.setPen(crease)
            lp = self._local_polygon(g)
            mid_end = ((lp[2][0] + lp[3][0]) * 0.5, (lp[2][1] + lp[3][1]) * 0.5)
            painter.drawLine(QPointF(*lp[0]), QPointF(*mid_end))
            painter.drawLine(QPointF(*lp[1]), QPointF(*mid_end))
        p, q = g.axis_line
        if single:
            axis_pen = QPen(QColor("#FF9900") if selected else self.color)
            axis_pen.setWidthF(3.5 if selected else 2.5)
            axis_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        else:
            axis_pen = QPen(self.color.darker(110))
            axis_pen.setWidthF(1.0)
            axis_pen.setStyle(Qt.PenStyle.DashDotLine)
        axis_pen.setCosmetic(True)
        painter.setPen(axis_pen)
        painter.drawLine(QPointF(p[0] - cx, p[1] - cy), QPointF(q[0] - cx, q[1] - cy))

    # ------------------------------------------------------------------ тройник и крестовина
    def _active_fit(self) -> FittingGeometry | None:
        """Геометрия тройника или крестовины для текущего режима."""
        if not self._is_fitting():
            return None
        return self._fit_single if self._is_single_line() else self._fit_real

    def _build_fitting(self, single_line: bool) -> FittingGeometry | None:
        """Построить геометрию фитинга по трубам, подходящим к узлу."""
        sc = self.scene()
        node = self.node
        if sc is None or node.id is None or not hasattr(sc, "incident_ducts"):
            return None
        arms: list[FittingArm] = []
        for it in sc.incident_ducts(node.id):
            d = it.dir_from_node(node.id)
            if d is None:
                return None
            arms.append(FittingArm(d, it.segment.plan_width_mm, it.segment.id or 0))
        try:
            return build_fitting_geometry(
                node.node_type,
                (node.x_mm, node.y_mm),
                arms,
                single_line,
            )
        except Exception:
            return None

    def refresh_fitting_geometry(self) -> None:
        """Пересчитать линии стыков и область выбора тройника или крестовины."""
        if not self._is_fitting():
            return
        real = self._build_fitting(False)
        single = self._build_fitting(True)
        self.prepareGeometryChange()
        self._fit_real = real
        self._fit_single = single
        cx, cy = self.node.x_mm, self.node.y_mm
        ext = 90.0
        path: QPainterPath | None = None
        if real is not None:
            path = QPainterPath()
            for poly in real.polygons:
                local = [(p[0] - cx, p[1] - cy) for p in poly]
                for p in local:
                    ext = max(ext, math.hypot(p[0], p[1]) + 60.0)
                part = QPainterPath()
                part.addPolygon(_qpoly(local))
                part.closeSubpath()
                path = part if path.isEmpty() else path.united(part)
        self._fit_path = path
        self._fit_extent = ext
        self.update()

    def _paint_fitting(self, painter: QPainter, selected: bool) -> None:
        g = self._active_fit()
        if g is None:
            # Нет тройника или крестовины (меньше трёх труб или нет прямой пары): небольшая точка
            painter.setBrush(QBrush(self.color))
            painter.drawEllipse(QPointF(0, 0), 45.0, 45.0)
            if selected:
                self._paint_selection_ring(painter)
            return
        single = self._is_single_line()
        cx, cy = self.node.x_mm, self.node.y_mm
        if selected and not single and self._fit_path is not None:
            glow = QColor("#FF9900")
            glow.setAlpha(45)
            outline = QPen(QColor("#FF9900"))
            outline.setWidthF(2.0)
            outline.setCosmetic(True)
            painter.setPen(outline)
            painter.setBrush(QBrush(glow))
            painter.drawPath(self._fit_path)
        pen = QPen(QColor("#FF9900") if selected else self.color)
        pen.setWidthF(2.4 if selected else 1.8)
        pen.setCosmetic(True)
        pen.setCapStyle(Qt.PenCapStyle.FlatCap)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        for p, q in g.joints:
            painter.drawLine(QPointF(p[0] - cx, p[1] - cy), QPointF(q[0] - cx, q[1] - cy))
        if selected and single:
            self._paint_selection_ring(painter)

    # ------------------------------------------------------------------ геометрия
    def _symbol_radius(self) -> float:
        if self._is_box():
            w, h = box_size(self.node)
            return max(w, h) / 2.0
        if self.node.node_type == NodeType.FAN:
            return 220.0
        if self.node.node_type == NodeType.TERMINAL:
            return 160.0
        if self.node.node_type in (NodeType.REDUCER, NodeType.ELBOW):
            return 95.0
        if self.node.node_type == NodeType.DAMPER:
            _axis, diam = self._damper_axis_and_diam()
            return max(diam / 2.0 + 75.0, 145.0)
        if self.node.node_type == NodeType.SILENCER:
            return max(self._sil_len, self._sil_width()) / 2.0
        return 70.0

    def _has_two_ducts(self) -> bool:
        sc = self.scene()
        if sc is None or self.node.id is None or not hasattr(sc, "incident_ducts"):
            return False
        return len(sc.incident_ducts(self.node.id)) == 2

    def boundingRect(self) -> QRectF:
        if self._is_box():
            w, h = box_size(self.node)
            m = 60.0
            return QRectF(-w / 2.0 - m, -h / 2.0 - m, w + 2 * m, h + 2 * m)
        if self._is_silencer():
            pts = self._silencer_corners()
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            m = 40.0
            return QRectF(min(xs) - m, min(ys) - m, max(xs) - min(xs) + 2 * m, max(ys) - min(ys) + 2 * m)
        if self._is_reducer():
            r = max(self._red_extent, 115.0)
            return QRectF(-r, -r, 2 * r, 2 * r)
        if self._is_fitting():
            r = max(self._fit_extent, 90.0)
            return QRectF(-r, -r, 2 * r, 2 * r)
        r = self._symbol_radius() + 20.0
        return QRectF(-r, -r, 2 * r, 2 * r)

    def shape(self) -> QPainterPath:
        if self._is_box():
            w, h = box_size(self.node)
            path = QPainterPath()
            path.addRect(QRectF(-w / 2.0, -h / 2.0, w, h))
            return path
        if self._is_silencer():
            path = QPainterPath()
            path.addPolygon(_qpoly(self._silencer_corners()))
            path.closeSubpath()
            return path
        if self._is_reducer():
            path = QPainterPath()
            g = self._active_red()
            if g is not None:
                path.addPolygon(_qpoly(self._local_polygon(g)))
                path.closeSubpath()
            path.addEllipse(QPointF(0.0, 0.0), 60.0, 60.0)
            return path
        if self._is_fitting() and self._fit_path is not None:
            # Область выбора — тело фитинга между линиями стыков
            return QPainterPath(self._fit_path)
        return super().shape()

    def _paint_selection_ring(self, painter: QPainter) -> None:
        ring = QPen(QColor("#FF9900"))
        ring.setWidthF(1.8)
        ring.setCosmetic(True)
        ring.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(ring)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(0, 0), 105.0, 105.0)

    def _paint_silencer(self, painter: QPainter, selected: bool) -> None:
        corners = self._silencer_corners()
        poly = _qpoly(corners)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawPolygon(poly)
        tint = QColor(self.color)
        tint.setAlpha(55)
        painter.setBrush(QBrush(tint))
        painter.drawPolygon(poly)
        ux, uy = self._sil_dir
        nx, ny = -uy, ux
        hl = self._sil_len / 2.0
        hw = self._sil_width() / 2.0

        def P(sl: float, sw: float) -> QPointF:
            return QPointF(ux * sl + nx * sw, uy * sl + ny * sw)

        inner = QPen(QColor("#FF9900") if selected else self.color.darker(120))
        inner.setWidthF(1.1)
        inner.setCosmetic(True)
        painter.setPen(inner)
        # Фланцы по краям
        for sl in (-hl * 0.88, hl * 0.88):
            painter.drawLine(P(sl, -hw), P(sl, hw))
        # Перегородки (кулисы) вдоль потока
        for sw in (-hw * 0.5, hw * 0.5):
            painter.drawLine(P(-hl * 0.88, sw), P(hl * 0.88, sw))
        # Ось потока
        axis = QPen(self.color.darker(110))
        axis.setWidthF(1.0)
        axis.setStyle(Qt.PenStyle.DashDotLine)
        axis.setCosmetic(True)
        painter.setPen(axis)
        painter.drawLine(P(-hl, 0.0), P(hl, 0.0))

    # ------------------------------------------------------------------ боксы (коллектор, ПВУ, установка)
    def _heater_row_y(self, h: float) -> float:
        """Вертикальное положение «приточной» линии внутри установки (локальные координаты)."""
        if self.node.node_type == NodeType.ERV:
            return -port_offset_mm(h)
        return 0.0

    def _arrow_head(self, painter: QPainter, x: float, y: float, direction: int, size: float) -> None:
        poly = QPolygonF(
            [
                QPointF(x + direction * size, y),
                QPointF(x - direction * size * 0.6, y - size * 0.6),
                QPointF(x - direction * size * 0.6, y + size * 0.6),
            ]
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(self.color.darker(150)))
        painter.drawPolygon(poly)

    def _zigzag(self, painter: QPainter, x_from: float, x_to: float, y: float, amp: float) -> None:
        teeth = 6
        step = (x_to - x_from) / teeth
        pts = [QPointF(x_from, y)]
        for i in range(teeth):
            pts.append(QPointF(x_from + (i + 0.5) * step, y + (amp if i % 2 == 0 else -amp)))
        pts.append(QPointF(x_to, y))
        pen = QPen(self.color.darker(120))
        pen.setWidthF(2.0)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(QPolygonF(pts))

    def _paint_box(self, painter: QPainter, selected: bool) -> None:
        node = self.node
        nt = node.node_type
        w, h = box_size(node)
        rect = QRectF(-w / 2.0, -h / 2.0, w, h)
        border = QPen(QColor("#FF9900") if selected else self.color.darker(120))
        border.setWidthF(2.4 if selected else 2.0)
        border.setCosmetic(True)
        painter.setPen(border)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawRect(rect)
        tint = QColor(self.color)
        tint.setAlpha(40)
        painter.setBrush(QBrush(tint))
        painter.drawRect(rect)
        thin = QPen(self.color.darker(120))
        thin.setWidthF(1.2)
        thin.setCosmetic(True)
        flow_pen = QPen(self.color.darker(110))
        flow_pen.setWidthF(1.0)
        flow_pen.setStyle(Qt.PenStyle.DashDotLine)
        flow_pen.setCosmetic(True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if nt == NodeType.COLLECTOR:
            inset = min(w, h) * 0.08
            painter.setPen(thin)
            painter.drawRect(rect.adjusted(inset, inset, -inset, -inset))
            return
        if nt == NodeType.UMBRELLA:
            # Зонт вытяжной в плане: центральный круглый патрубок и 4 грани пирамиды из углов
            r = max(40.0, min(w, h) * 0.14)
            painter.setPen(thin)
            for kx, ky in ((-w / 2.0, -h / 2.0), (w / 2.0, -h / 2.0), (w / 2.0, h / 2.0), (-w / 2.0, h / 2.0)):
                dist = math.hypot(kx, ky)
                if dist > r + 1.0:
                    painter.drawLine(QPointF(kx, ky), QPointF(kx / dist * r, ky / dist * r))
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            painter.drawEllipse(QPointF(0.0, 0.0), r, r)
            return
        if nt == NodeType.RADIAL_FAN:
            rf_lines, rf_circles, rf_polys = radial_fan_plan_primitives(node, local_coords=True)
            painter.setPen(thin)
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            for (cx_m, cy_m), rad in rf_circles:
                painter.drawEllipse(QPointF(cx_m, cy_m), rad, rad)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for (ax, ay), (bx, by) in rf_lines:
                painter.drawLine(QPointF(ax, ay), QPointF(bx, by))
            painter.setBrush(QBrush(self.color))
            for poly_pts in rf_polys:
                painter.drawPolygon(_qpoly(poly_pts))
            return
        row_y = self._heater_row_y(h)
        arrow_size = max(min(w, h) * 0.06, 30.0)
        if nt == NodeType.ERV:
            off = port_offset_mm(h)
            painter.setPen(flow_pen)
            for ry in (-off, off):
                painter.drawLine(QPointF(-w / 2.0, ry), QPointF(w / 2.0, ry))
            s = w * 0.12
            painter.setPen(thin)
            painter.drawLine(QPointF(-s, -off), QPointF(s, off))
            painter.drawLine(QPointF(-s, off), QPointF(s, -off))
            painter.drawRect(QRectF(-s, -off - 40.0, 2 * s, 2 * off + 80.0))
            self._arrow_head(painter, -w * 0.28, -off, 1, arrow_size)
            self._arrow_head(painter, w * 0.28, off, -1, arrow_size)
        else:  # приточная установка
            painter.setPen(flow_pen)
            painter.drawLine(QPointF(-w / 2.0, 0.0), QPointF(w / 2.0, 0.0))
            r = min(h * 0.22, w * 0.08)
            cx = -w * 0.2
            painter.setPen(thin)
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            painter.drawEllipse(QPointF(cx, 0.0), r, r)
            tri = QPolygonF(
                [
                    QPointF(cx - r * 0.5, -r * 0.55),
                    QPointF(cx + r * 0.7, 0.0),
                    QPointF(cx - r * 0.5, r * 0.55),
                ]
            )
            painter.setBrush(QBrush(self.color))
            painter.drawPolygon(tri)
            self._arrow_head(painter, 0.0, 0.0, 1, arrow_size)
        if node.heater_enabled:
            amp = max(20.0, min(h * 0.05, 50.0))
            self._zigzag(painter, w * 0.16, w * 0.32, row_y, amp)

    def _paint_damper(self, painter: QPainter, selected: bool) -> None:
        axis, diam = self._damper_axis_and_diam()
        single = self._is_single_line()
        dg = damper_symbol_geometry((0.0, 0.0), axis, diam, self.node.damper_angle_deg, single)
        poly = _qpoly(dg.body_corners)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawPolygon(poly)
        tint = QColor(self.color)
        tint.setAlpha(95 if selected else 50)
        painter.setBrush(QBrush(tint))
        painter.drawPolygon(poly)

        outline = QPen(QColor("#FF9900") if selected else self.color.darker(125))
        outline.setWidthF(2.2 if selected else 1.6)
        outline.setCosmetic(True)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(outline)
        painter.drawPolygon(poly)
        for p, q in dg.flange_lines:
            painter.drawLine(QPointF(*p), QPointF(*q))
        for p, q in dg.handle_lines:
            painter.drawLine(QPointF(*p), QPointF(*q))

        blade_pen = QPen(QColor("#FF9900") if selected else self.color.darker(160))
        blade_pen.setWidthF(2.6 if selected else 2.2)
        blade_pen.setCosmetic(True)
        painter.setPen(blade_pen)
        bp, bq = dg.blade_line
        painter.drawLine(QPointF(*bp), QPointF(*bq))

        painter.setPen(outline)
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        pr = dg.pivot_radius_mm
        painter.drawEllipse(QPointF(0.0, 0.0), pr, pr)

    def _box_title(self) -> str:
        node = self.node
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

    def _place_box_labels(self) -> None:
        node = self.node
        if node.node_type not in PORTED_BOX_TYPES:
            return
        w, h = box_size(node)
        ports = box_ports(node)
        heater = bool(node.heater_enabled) and node.node_type in UNIT_NODE_TYPES
        row_y = self._heater_row_y(h)
        left_room = 0.2 if node.node_type == NodeType.SUPPLY_UNIT else 0.38
        for port, lab in self._port_labels.items():
            if port not in ports:
                continue
            (px, py), (nx, ny) = ports[port]
            lx, ly = px - node.x_mm, py - node.y_mm
            lab.setText(port_title(node, port))
            width = lab.boundingRect().width()
            if nx > 0.5:
                lab.setPos(lx - 26.0, ly)
                lab.setTransform(QTransform.fromTranslate(-width, -17.0))
                lab.room_mm = w * (0.16 if (heater and abs(ly - row_y) < 1.0) else 0.38)
            elif nx < -0.5:
                lab.setPos(lx + 26.0, ly)
                lab.setTransform(QTransform.fromTranslate(0.0, -17.0))
                lab.room_mm = w * left_room
            elif ny < -0.5:  # верхняя грань
                lab.setPos(lx, ly + 22.0)
                lab.setTransform(QTransform.fromTranslate(-width / 2.0, 2.0))
                lab.room_mm = w * 0.46
            else:  # нижняя грань
                lab.setPos(lx, ly - 22.0)
                lab.setTransform(QTransform.fromTranslate(-width / 2.0, -18.0))
                lab.room_mm = w * 0.46
        hl = self._heater_label
        if hl is not None:
            hl.setVisible(heater)
            if heater:
                kind_raw = getattr(node.heater_type, "value", node.heater_type)
                kind = "вод." if kind_raw == "water" else "эл."
                hl.setText(f"{node.heater_power_kw:g} кВт ({kind})")
                width = hl.boundingRect().width()
                hl.setPos(w * 0.24, row_y)
                hl.setTransform(QTransform.fromTranslate(-width / 2.0, 8.0))
                hl.room_mm = w * 0.30

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget
        selected = self.isSelected()
        pen = QPen(QColor("#FF9900") if selected else self.color.darker(120))
        pen.setWidthF(2.2 if selected else 1.6)
        pen.setCosmetic(True)
        painter.setPen(pen)
        nt = self.node.node_type
        if nt in BOX_NODE_TYPES:
            self._paint_box(painter, selected)
        elif nt == NodeType.FAN:
            r = 200.0
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            painter.drawEllipse(QPointF(0, 0), r, r)
            tri = QPolygonF([QPointF(-r * 0.65, -r * 0.65), QPointF(r * 0.85, 0), QPointF(-r * 0.65, r * 0.65)])
            painter.setBrush(QBrush(self.color))
            painter.drawPolygon(tri)
        elif nt == NodeType.TERMINAL:
            sc = self.scene()
            t_info = sc.terminal_item(self.node) if (sc is not None and hasattr(sc, "terminal_item")) else None
            painter.setBrush(QBrush(QColor("#FFFFFF")))
            if t_info is not None and t_info.kind == TerminalKind.GRILLE:
                hw, hh = 150.0, 95.0
                painter.drawRect(QRectF(-hw, -hh, 2 * hw, 2 * hh))
                for y_slat in (-hh * 0.45, 0.0, hh * 0.45):
                    painter.drawLine(QPointF(-hw * 0.78, y_slat), QPointF(hw * 0.78, y_slat))
                if sc is not None and hasattr(sc, "is_node_auto_end_elbow") and sc.is_node_auto_end_elbow(self.node):
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QPointF(0, 0), hh * 0.72, hh * 0.72)
            else:
                r = 140.0
                painter.drawRect(QRectF(-r, -r, 2 * r, 2 * r))
                painter.drawLine(QPointF(-r, -r), QPointF(r, r))
                painter.drawLine(QPointF(-r, r), QPointF(r, -r))
                if sc is not None and hasattr(sc, "is_node_auto_end_elbow") and sc.is_node_auto_end_elbow(self.node):
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawEllipse(QPointF(0, 0), r * 0.62, r * 0.62)
        elif nt == NodeType.REDUCER:
            self._paint_reducer(painter, selected)
        elif nt == NodeType.SILENCER:
            self._paint_silencer(painter, selected)
        elif nt == NodeType.DAMPER:
            self._paint_damper(painter, selected)
        elif nt == NodeType.ELBOW:
            if self._has_two_ducts():
                # Отвод нарисован дугой на самих трубах — точку не показываем.
                if selected:
                    self._paint_selection_ring(painter)
            else:
                r = 60.0
                painter.setBrush(QBrush(QColor("#FFFFFF")))
                painter.drawEllipse(QPointF(0, 0), r, r)
        elif nt in (NodeType.JUNCTION, NodeType.CROSS):
            self._paint_fitting(painter, selected)
        else:
            sc = self.scene()
            if sc is not None and hasattr(sc, "is_node_auto_end_elbow") and sc.is_node_auto_end_elbow(self.node):
                # Вертикальный отвод 90° на конце ветки (опуск/подъём по ГОСТ 21.602)
                r_out = 85.0
                painter.setBrush(QBrush(QColor("#FFFFFF")))
                painter.drawEllipse(QPointF(0, 0), r_out, r_out)
                painter.setBrush(QBrush(self.color))
                painter.drawEllipse(QPointF(0, 0), 30.0, 30.0)
            else:
                r = 50.0
                painter.setBrush(QBrush(self.color.lighter(150)))
                painter.drawEllipse(QPointF(0, 0), r, r)

    def _place_label(self) -> None:
        if self._is_box():
            w, h = box_size(self.node)
            self._text.setPos(-w / 2.0, -h / 2.0)
            self._text.setTransform(QTransform.fromTranslate(0.0, -18.0))
        elif self._is_silencer():
            pts = self._silencer_corners()
            self._text.setPos(min(p[0] for p in pts), min(p[1] for p in pts) - 90.0)
        elif self._is_damper():
            _axis, diam = self._damper_axis_and_diam()
            off = max(diam / 2.0, 65.0) + 55.0
            self._text.setPos(14.0, -off)
        else:
            self._text.setPos(10, -16)

    def refresh_label(self) -> None:
        sc = self.scene()
        hide_all = bool(sc is not None and getattr(sc, "hide_all_labels", False))
        if self._is_box():
            self.prepareGeometryChange()
            self._text.setText(self._box_title())
            self._place_label()
            self._place_box_labels()
            self._text.setVisible(not hide_all)
            self.update()
            return
        parts: list[str] = []
        if self.node.label:
            parts.append(self.node.label)
        elif self.node.node_type == NodeType.FAN:
            parts.append("Вент.")
        elif self.node.node_type == NodeType.SILENCER:
            parts.append("Глушитель")
        elif self.node.node_type == NodeType.DAMPER:
            parts.append("ДК")
        # У перехода подпись — это сноска «Переход Ø/Ø» (см. _update_callout)
        if self.node.flow_m3h > 0 and self.node.node_type == NodeType.TERMINAL:
            parts.append(f"{self.node.flow_m3h:.0f} м³/ч")
        if self.node.node_type == NodeType.SILENCER:
            parts.append(f"ø{self._sil_diam:.0f}×{self._sil_len:.0f}")
        elif self.node.node_type == NodeType.DAMPER and self.node.damper_angle_deg > 0.0:
            parts.append(f"{self.node.damper_angle_deg:.0f}°")
        self._text.setText(": ".join(parts) if parts else "")
        self._place_label()
        if hide_all:
            self._text.setVisible(False)
        if self._is_reducer():
            self.refresh_reducer_geometry()
        else:
            if self._is_fitting():
                self.refresh_fitting_geometry()
            self._update_callout()
        self.update()


def build_calibration_marker_path(p1: QPointF, p2: QPointF | None = None) -> QPainterPath:
    """Create helper painter path for calibration markers."""
    path = QPainterPath()
    cross = 120.0
    path.moveTo(p1.x() - cross, p1.y())
    path.lineTo(p1.x() + cross, p1.y())
    path.moveTo(p1.x(), p1.y() - cross)
    path.lineTo(p1.x(), p1.y() + cross)
    if p2 is not None:
        path.moveTo(p1)
        path.lineTo(p2)
        path.moveTo(p2.x() - cross, p2.y())
        path.lineTo(p2.x() + cross, p2.y())
        path.moveTo(p2.x(), p2.y() - cross)
        path.lineTo(p2.x(), p2.y() + cross)
    return path


class RulerBadgeItem(QGraphicsItem):
    """Screen-space pill badge showing live distance, meters, ΔX/ΔY, and angle for the Ruler tool."""

    def __init__(self, parent: QGraphicsItem | None = None) -> None:
        super().__init__(parent)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(95)
        self._text = ""
        self._font = QFont("Segoe UI", 9, QFont.Weight.Bold)
        self._w = 0.0
        self._h = 18.0

    def set_text(self, text: str) -> None:
        self.prepareGeometryChange()
        self._text = text
        fm = QFontMetricsF(self._font)
        self._w = fm.horizontalAdvance(text) + 16.0
        self._h = fm.height() + 8.0
        self.update()

    def boundingRect(self) -> QRectF:
        return QRectF(-self._w / 2.0 - 4.0, -self._h - 14.0, self._w + 8.0, self._h + 18.0)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionGraphicsItem,
        widget: QWidget | None = None,
    ) -> None:
        del option, widget
        if not self._text:
            return
        rect = QRectF(-self._w / 2.0, -self._h - 10.0, self._w, self._h)
        painter.setPen(QPen(QColor("#7B1FA2"), 1.4))
        painter.setBrush(QBrush(QColor(255, 250, 255, 238)))
        painter.drawRoundedRect(rect, 5.0, 5.0)
        painter.setFont(self._font)
        painter.setPen(QColor("#4A148C"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._text)

