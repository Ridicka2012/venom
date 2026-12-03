"""Геометрия «коробочного» оборудования: вытяжной коллектор, ПВУ, приточная установка.

Модуль без Qt: им пользуются и экран, и экспорт.
Бокс всегда лежит по осям, центр бокса = координаты узла, ширина по X, высота по Y.
Труба заканчивается не в центре бокса, а на его краю (точка подключения).
"""
from __future__ import annotations

import math

from hvac_cad.domain.enums import BOX_NODE_TYPES, PORTED_BOX_TYPES, NodeType, UnitPort
from hvac_cad.domain.project_models import NetworkNode, default_box_size_mm

Point = tuple[float, float]

# Открытые патрубки ПВУ / приточной установки: трубы к ним не подключаются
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
    NodeType.RADIAL_FAN: "Вентилятор радиальный (улитка)",
}


def radial_quarter_turns(node: NetworkNode) -> int:
    """Поворот корпуса «улитки» шагами по 90°: 0 (0°), 1 (90°), 2 (180°), 3 (270°)."""
    return int(round(float(node.rotation_deg) / 90.0)) % 4


def port_title(node: NetworkNode, port: UnitPort) -> str:
    """Название патрубка с учётом типа оборудования."""
    if node.node_type == NodeType.RADIAL_FAN:
        if port == UnitPort.EXHAUST:
            return "Всас"
        if port == UnitPort.DISCHARGE:
            return "Выброс ↑"
    return PORT_TITLES.get(port, str(port))


def is_open_port(node: NetworkNode, port: UnitPort | None) -> bool:
    """True, если патрубок открытый и воздуховоды на плане к нему не подключаются."""
    if port is None:
        return False
    if node.node_type == NodeType.RADIAL_FAN:
        return False  # у «улитки» оба порта (Всас и Выброс ↑) допускают подключение воздуховода
    return port in OPEN_PORTS


def box_size(node: NetworkNode) -> tuple[float, float]:
    """(ширина по X, высота по Y) бокса в мм; у «улитки» при повороте на 90°/270° меняются местами."""
    dw, dh = default_box_size_mm(node.node_type)
    w = float(node.width_mm) if node.width_mm and node.width_mm > 0 else float(dw)
    h = float(node.height_mm) if node.height_mm and node.height_mm > 0 else float(dh)
    if node.node_type == NodeType.RADIAL_FAN and radial_quarter_turns(node) % 2 == 1:
        return (h, w)
    return (w, h)


def box_rect(node: NetworkNode) -> tuple[float, float, float, float]:
    """(x0, y0, x1, y1) бокса."""
    w, h = box_size(node)
    return (node.x_mm - w / 2.0, node.y_mm - h / 2.0, node.x_mm + w / 2.0, node.y_mm + h / 2.0)


def port_offset_mm(height_mm: float) -> float:
    """Смещение патрубков ПВУ от оси по вертикали (250 мм — чтобы попадать в сетку)."""
    return 250.0 if height_mm >= 600.0 else height_mm / 4.0


def box_ports(node: NetworkNode) -> dict[UnitPort, tuple[Point, Point]]:
    """Патрубки оборудования: порт -> (точка на краю бокса, наружная нормаль)."""
    if node.node_type not in PORTED_BOX_TYPES:
        return {}
    x0, y0, x1, y1 = box_rect(node)
    _w, h = box_size(node)
    cx, cy = node.x_mm, node.y_mm
    left = (-1.0, 0.0)
    right = (1.0, 0.0)
    top = (0.0, -1.0)
    bottom = (0.0, 1.0)
    if node.node_type == NodeType.RADIAL_FAN:
        q = radial_quarter_turns(node)
        if q == 0:  # 0°: всас слева, выброс ↑ справа
            return {
                UnitPort.EXHAUST: ((x0, cy), left),
                UnitPort.DISCHARGE: ((x1, cy), right),
            }
        if q == 1:  # 90°: всас сверху, выброс ↑ снизу
            return {
                UnitPort.EXHAUST: ((cx, y0), top),
                UnitPort.DISCHARGE: ((cx, y1), bottom),
            }
        if q == 2:  # 180°: всас справа, выброс ↑ слева
            return {
                UnitPort.EXHAUST: ((x1, cy), right),
                UnitPort.DISCHARGE: ((x0, cy), left),
            }
        # 270°: всас снизу, выброс ↑ сверху
        return {
            UnitPort.EXHAUST: ((cx, y1), bottom),
            UnitPort.DISCHARGE: ((cx, y0), top),
        }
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
    if node.node_type in PORTED_BOX_TYPES and port is not None:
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


def radial_fan_plan_primitives(
    node: NetworkNode,
    local_coords: bool = False,
) -> tuple[list[tuple[Point, Point]], list[tuple[Point, float]], list[list[Point]]]:
    """Векторное обозначение радиального вентилятора («улитки» с выбросом вверх ↑) в плане.

    Возвращает `(lines, circles, filled_polygons)` либо в мировых координатах (мм),
    либо в локальных относительно центра узла (`local_coords=True`).
    """
    ox = 0.0 if local_coords else node.x_mm
    oy = 0.0 if local_coords else node.y_mm
    # Продольный размер вдоль оси Всас -> Выброс ↑ и поперечный размер
    dw, dh = default_box_size_mm(NodeType.RADIAL_FAN)
    len_u = float(node.width_mm) if node.width_mm and node.width_mm > 0 else float(dw)
    wid_v = float(node.height_mm) if node.height_mm and node.height_mm > 0 else float(dh)

    q = radial_quarter_turns(node)
    if q == 0:
        ux, uy = (1.0, 0.0)
    elif q == 1:
        ux, uy = (0.0, 1.0)
    elif q == 2:
        ux, uy = (-1.0, 0.0)
    else:
        ux, uy = (0.0, -1.0)
    vx, vy = (-uy, ux)

    def to_xy(u: float, v: float) -> Point:
        return (ox + u * ux + v * vx, oy + u * uy + v * vy)

    lines: list[tuple[Point, Point]] = []
    circles: list[tuple[Point, float]] = []
    polygons: list[list[Point]] = []

    # 1. Спиральный корпус «улитки» (круг улитки + всасывающее очко рабочего колеса)
    uc = -len_u * 0.06
    vc = -wid_v * 0.07
    r_vol = min(len_u, wid_v) * 0.26
    r_eye = r_vol * 0.42
    c_vol = to_xy(uc, vc)
    circles.append((c_vol, r_vol))
    circles.append((c_vol, r_eye))

    # 2. Ось всаса от входного патрубка (-len_u/2, 0) к колесу + стрелка входа
    lines.append((to_xy(-len_u / 2.0, 0.0), to_xy(uc - r_eye, 0.0)))
    arr = max(26.0, min(len_u, wid_v) * 0.065)
    au = -len_u * 0.28
    polygons.append([to_xy(au + arr * 0.6, 0.0), to_xy(au - arr * 0.6, -arr * 0.48), to_xy(au - arr * 0.6, arr * 0.48)])

    # 3. Электродвигатель сбоку улитки + вал
    m_u0, m_u1 = uc - r_vol * 0.52, uc + r_vol * 0.52
    m_v0 = vc + r_vol + wid_v * 0.04
    m_v1 = min(wid_v * 0.44, m_v0 + wid_v * 0.16)
    lines.append((to_xy(uc, vc + r_vol), to_xy(uc, m_v0)))
    for p1, p2 in (
        ((m_u0, m_v0), (m_u1, m_v0)),
        ((m_u1, m_v0), (m_u1, m_v1)),
        ((m_u1, m_v1), (m_u0, m_v1)),
        ((m_u0, m_v1), (m_u0, m_v0)),
    ):
        lines.append((to_xy(*p1), to_xy(*p2)))

    # 4. Плоский прямоугольный нагнетательный раструб сверху (выброс вверх ↑) + знак стояка ГОСТ (⊙)
    f_u0, f_u1 = len_u * 0.14, len_u * 0.38
    f_v0, f_v1 = -wid_v * 0.23, wid_v * 0.15
    for p1, p2 in (
        ((f_u0, f_v0), (f_u1, f_v0)),
        ((f_u1, f_v0), (f_u1, f_v1)),
        ((f_u1, f_v1), (f_u0, f_v1)),
        ((f_u0, f_v1), (f_u0, f_v0)),
    ):
        lines.append((to_xy(*p1), to_xy(*p2)))
    # Касательные стенки перехода от улитки к верхнему плоскому фланцу
    lines.append((to_xy(uc + r_vol * 0.55, vc - r_vol * 0.82), to_xy(f_u0, f_v0)))
    lines.append((to_xy(uc + r_vol * 0.85, vc + r_vol * 0.52), to_xy(f_u0, f_v1)))
    # Линия к порту выброса на краю бокса
    lines.append((to_xy(f_u1, 0.0), to_xy(len_u / 2.0, 0.0)))

    # Знак вертикального стояка вверх (кружок + заполненная точка в центре по ГОСТ 21.205)
    f_uc = (f_u0 + f_u1) / 2.0
    f_vc = (f_v0 + f_v1) / 2.0
    r_up = min(f_u1 - f_u0, f_v1 - f_v0) * 0.34
    circles.append((to_xy(f_uc, f_vc), r_up))
    dot_r = max(12.0, r_up * 0.36)
    polygons.append(
        [
            to_xy(f_uc + dot_r * math.cos(k * math.pi / 4.0), f_vc + dot_r * math.sin(k * math.pi / 4.0))
            for k in range(8)
        ]
    )
    return (lines, circles, polygons)
