"""Геометрия «коробочного» оборудования: вытяжной коллектор, ПВУ, приточная установка.

Модуль без Qt: им пользуются и экран, и экспорт.
Бокс всегда лежит по осям, центр бокса = координаты узла, ширина по X, высота по Y.
Труба заканчивается не в центре бокса, а на его краю (точка подключения).
"""
from __future__ import annotations

from hvac_cad.domain.enums import BOX_NODE_TYPES, UNIT_NODE_TYPES, NodeType, UnitPort
from hvac_cad.domain.project_models import NetworkNode, default_box_size_mm

Point = tuple[float, float]

# Открытые патрубки: трубы к ним не подключаются
OPEN_PORTS = frozenset({UnitPort.INTAKE, UnitPort.DISCHARGE})

PORT_TITLES: dict[UnitPort, str] = {
    UnitPort.SUPPLY: "Приток",
    UnitPort.EXHAUST: "Вытяжка",
    UnitPort.INTAKE: "Забор",
    UnitPort.DISCHARGE: "Выброс",
}

BOX_TITLES: dict[NodeType, str] = {
    NodeType.COLLECTOR: "Коллектор",
    NodeType.ERV: "ПВУ",
    NodeType.SUPPLY_UNIT: "Приточная установка",
    NodeType.UMBRELLA: "Зонт вытяжной",
}


def box_size(node: NetworkNode) -> tuple[float, float]:
    """(ширина, высота) бокса в мм; если в узле не задано, берутся размеры по умолчанию."""
    dw, dh = default_box_size_mm(node.node_type)
    w = float(node.width_mm) if node.width_mm and node.width_mm > 0 else float(dw)
    h = float(node.height_mm) if node.height_mm and node.height_mm > 0 else float(dh)
    return (w, h)


def box_rect(node: NetworkNode) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) бокса."""
    w, h = box_size(node)
    return (node.x_mm - w / 2.0, node.y_mm - h / 2.0, node.x_mm + w / 2.0, node.y_mm + h / 2.0)


def port_offset_mm(height_mm: float) -> float:
    """Смещение патрубков ПВУ от оси по вертикали (250 мм — чтобы попадать в сетку)."""
    return 250.0 if height_mm >= 600.0 else height_mm / 4.0


def box_ports(node: NetworkNode) -> dict[UnitPort, tuple[Point, Point]]:
    """Патрубки установки: порт -> (точка на краю бокса, наружная нормаль)."""
    if node.node_type not in UNIT_NODE_TYPES:
        return {}
    x0, _y0, x1, _y1 = box_rect(node)
    _w, h = box_size(node)
    cy = node.y_mm
    left = (-1.0, 0.0)
    right = (1.0, 0.0)
    if node.node_type == NodeType.ERV:
        off = port_offset_mm(h)
        return {
            UnitPort.INTAKE: ((x0, cy - off), left),
            UnitPort.DISCHARGE: ((x0, cy + off), left),
            UnitPort.SUPPLY: ((x1, cy - off), right),
            UnitPort.EXHAUST: ((x1, cy + off), right),
        }
    return {
        UnitPort.INTAKE: ((x0, cy), left),
        UnitPort.SUPPLY: ((x1, cy), right),
    }


def nearest_port(node: NetworkNode, x: float, y: float) -> tuple[UnitPort | None, float]:
    """Ближайший к точке патрубок и расстояние до него."""
    best: UnitPort | None = None
    best_d = 1.0e18
    for port, (pt, _n) in box_ports(node).items():
        d = ((pt[0] - x) ** 2 + (pt[1] - y) ** 2) ** 0.5
        if d < best_d:
            best_d = d
            best = port
    return (best, best_d)


def point_in_box(node: NetworkNode, x: float, y: float, margin: float = 0.0) -> bool:
    x0, y0, x1, y1 = box_rect(node)
    return (x0 - margin) <= x <= (x1 + margin) and (y0 - margin) <= y <= (y1 + margin)


def collector_attach(node: NetworkNode, other: Point) -> tuple[Point, Point] | None:
    """Точка подключения трубы к коллектору и наружная нормаль стороны.

    Труба подходит прямо (под 90°) к той стороне, напротив которой лежит другой конец.
    None — если другой конец лежит по диагонали (напротив угла) или внутри бокса.
    """
    x0, y0, x1, y1 = box_rect(node)
    ox, oy = other
    if y0 <= oy <= y1:
        if ox < x0:
            return ((x0, oy), (-1.0, 0.0))
        if ox > x1:
            return ((x1, oy), (1.0, 0.0))
    if x0 <= ox <= x1:
        if oy < y0:
            return ((ox, y0), (0.0, -1.0))
        if oy > y1:
            return ((ox, y1), (0.0, 1.0))
    return None


def _clip_to_rect(node: NetworkNode, other: Point) -> Point:
    """Запасной вариант: точка, где линия от другого конца к центру входит в бокс."""
    x0, y0, x1, y1 = box_rect(node)
    ox, oy = other
    cx, cy = node.x_mm, node.y_mm
    if x0 <= ox <= x1 and y0 <= oy <= y1:
        return other
    dx, dy = cx - ox, cy - oy
    t0, t1 = 0.0, 1.0
    for o, d, lo, hi in ((ox, dx, x0, x1), (oy, dy, y0, y1)):
        if abs(d) < 1e-9:
            if o < lo or o > hi:
                return (cx, cy)
        else:
            ta = (lo - o) / d
            tb = (hi - o) / d
            if ta > tb:
                ta, tb = tb, ta
            t0 = max(t0, ta)
            t1 = min(t1, tb)
    if t0 > t1:
        return (cx, cy)
    return (ox + dx * t0, oy + dy * t0)


def attach_point(node: NetworkNode, other: Point, port: UnitPort | None) -> Point:
    """Где труба фактически касается бокса (на его краю)."""
    if node.node_type in UNIT_NODE_TYPES and port is not None:
        p = box_ports(node).get(port)
        if p is not None:
            return p[0]
    if node.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
        att = collector_attach(node, other)
        if att is not None:
            return att[0]
    return _clip_to_rect(node, other)


def segment_end_points(
    start_node: NetworkNode,
    end_node: NetworkNode,
    start_port: UnitPort | None,
    end_port: UnitPort | None,
) -> tuple[Point, Point]:
    """Фактические концы участка: у бокса — точка на его краю, у остальных узлов — сам узел."""
    a: Point = (start_node.x_mm, start_node.y_mm)
    b: Point = (end_node.x_mm, end_node.y_mm)
    a2 = attach_point(start_node, b, start_port) if start_node.node_type in BOX_NODE_TYPES else a
    b2 = attach_point(end_node, a, end_port) if end_node.node_type in BOX_NODE_TYPES else b
    return (a2, b2)
