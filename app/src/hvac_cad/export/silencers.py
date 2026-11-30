"""Геометрия шумоглушителей для экспорта (без Qt).

Длина трубы в базе считается от центра глушителя, поэтому при отрисовке
трубы у глушителя обрезаются на половину его длины (как на экране).
"""
from __future__ import annotations

import math
from collections import defaultdict

from hvac_cad.domain.catalog_models import SilencerCatalogItem
from hvac_cad.domain.enums import NodeType
from hvac_cad.domain.project_models import DuctSegment, NetworkNode

Point = tuple[float, float]

DEFAULT_LENGTH_MM = 900.0
DEFAULT_DIAMETER_MM = 160.0


def silencer_width_mm(diameter_mm: float) -> float:
    """Ширина корпуса глушителя на плане (как на экране)."""
    return max(diameter_mm * 1.3, diameter_mm + 80.0)


class SilencerGeometry:
    """Размеры, ось и контур глушителей проекта."""

    def __init__(
        self,
        nodes: list[NetworkNode],
        segments: list[DuctSegment],
        silencers_by_id: dict[int, SilencerCatalogItem] | None = None,
    ) -> None:
        self.nodes_by_id = {n.id: n for n in nodes if n.id is not None}
        self.silencers_by_id = silencers_by_id or {}
        self._segs_by_node: dict[int, list[DuctSegment]] = defaultdict(list)
        for s in segments:
            self._segs_by_node[s.start_node_id].append(s)
            self._segs_by_node[s.end_node_id].append(s)

    def dims(self, node: NetworkNode) -> tuple[float, float]:
        """(длина, диаметр) глушителя, мм."""
        sil = None
        if node.silencer_catalog_id is not None:
            sil = self.silencers_by_id.get(node.silencer_catalog_id)
        if sil is not None:
            return (float(sil.length_mm), float(sil.connection_diameter_mm))
        diameter = DEFAULT_DIAMETER_MM
        adj = self._segs_by_node.get(node.id) if node.id is not None else None
        if adj:
            diameter = float(adj[0].diameter_mm)
        return (DEFAULT_LENGTH_MM, diameter)

    def half_length(self, node: NetworkNode | None) -> float:
        if node is None or node.node_type != NodeType.SILENCER:
            return 0.0
        return self.dims(node)[0] / 2.0

    def axis(self, node: NetworkNode) -> Point:
        """Единичный вектор вдоль трубы."""
        adj = self._segs_by_node.get(node.id) if node.id is not None else None
        if adj:
            seg = adj[0]
            other_id = seg.end_node_id if seg.start_node_id == node.id else seg.start_node_id
            other = self.nodes_by_id.get(other_id)
            if other is not None:
                dx = other.x_mm - node.x_mm
                dy = other.y_mm - node.y_mm
                norm = math.hypot(dx, dy)
                if norm > 1e-6:
                    return (dx / norm, dy / norm)
        ang = math.radians(node.rotation_deg or 0.0)
        return (math.cos(ang), math.sin(ang))

    def _frame(self, node: NetworkNode) -> tuple[float, float, float, float, float, float, float]:
        length, diameter = self.dims(node)
        ux, uy = self.axis(node)
        nx, ny = -uy, ux
        return (length / 2.0, silencer_width_mm(diameter) / 2.0, ux, uy, nx, ny, diameter)

    def corners(self, node: NetworkNode) -> list[Point]:
        hl, hw, ux, uy, nx, ny, _ = self._frame(node)
        cx, cy = node.x_mm, node.y_mm
        return [
            (cx - ux * hl - nx * hw, cy - uy * hl - ny * hw),
            (cx + ux * hl - nx * hw, cy + uy * hl - ny * hw),
            (cx + ux * hl + nx * hw, cy + uy * hl + ny * hw),
            (cx - ux * hl + nx * hw, cy - uy * hl + ny * hw),
        ]

    def flange_lines(self, node: NetworkNode) -> list[tuple[Point, Point]]:
        hl, hw, ux, uy, nx, ny, _ = self._frame(node)
        cx, cy = node.x_mm, node.y_mm
        lines: list[tuple[Point, Point]] = []
        for sign in (-1.0, 1.0):
            bx = cx + ux * hl * 0.88 * sign
            by = cy + uy * hl * 0.88 * sign
            lines.append(((bx - nx * hw, by - ny * hw), (bx + nx * hw, by + ny * hw)))
        return lines

    def baffle_lines(self, node: NetworkNode) -> list[tuple[Point, Point]]:
        hl, hw, ux, uy, nx, ny, _ = self._frame(node)
        cx, cy = node.x_mm, node.y_mm
        lines: list[tuple[Point, Point]] = []
        for sign in (-0.5, 0.5):
            ox = cx + nx * hw * sign
            oy = cy + ny * hw * sign
            lines.append((
                (ox - ux * hl * 0.88, oy - uy * hl * 0.88),
                (ox + ux * hl * 0.88, oy + uy * hl * 0.88),
            ))
        return lines

    def label_text(self, node: NetworkNode) -> str:
        length, diameter = self.dims(node)
        return f"{node.label or 'Ш'}: ø{diameter:.0f}×{length:.0f}"

    def trimmed_points(self, seg: DuctSegment) -> tuple[Point, Point] | None:
        """Концы трубы без зоны глушителей; None, если рисовать нечего."""
        n1 = self.nodes_by_id.get(seg.start_node_id)
        n2 = self.nodes_by_id.get(seg.end_node_id)
        if n1 is None or n2 is None:
            return None
        dx = n2.x_mm - n1.x_mm
        dy = n2.y_mm - n1.y_mm
        length = math.hypot(dx, dy)
        t1 = self.half_length(n1)
        t2 = self.half_length(n2)
        if length <= 1e-6:
            return ((n1.x_mm, n1.y_mm), (n2.x_mm, n2.y_mm)) if t1 + t2 == 0 else None
        t1 = min(t1, length * 0.9)
        t2 = min(t2, length * 0.9)
        if t1 + t2 >= length:
            return None
        ux, uy = dx / length, dy / length
        return (
            (n1.x_mm + ux * t1, n1.y_mm + uy * t1),
            (n2.x_mm - ux * t2, n2.y_mm - uy * t2),
        )


def build_silencer_geometry(project, catalog_repo=None) -> SilencerGeometry:
    """Собирает геометрию глушителей проекта (справочник можно не передавать)."""
    silencers: dict[int, SilencerCatalogItem] = {}
    if catalog_repo is not None:
        try:
            silencers = {s.id: s for s in catalog_repo.list_silencers() if s.id is not None}
        except Exception:
            silencers = {}
    return SilencerGeometry(project.nodes, project.segments, silencers)
