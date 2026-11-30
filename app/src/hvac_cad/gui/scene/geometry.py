"""Pure Python CAD geometry helpers for PlanScene (coordinate transforms, snapping, calibration,
elbow arcs and tee openings). No Qt imports here, so exporters can reuse it."""
from __future__ import annotations

import math
from dataclasses import dataclass

Point = tuple[float, float]


def compute_mm_per_px(
    p1_px: tuple[float, float],
    p2_px: tuple[float, float],
    real_dist_mm: float,
) -> float:
    """Compute scale factor (mm per pixel) from two calibration points and real distance in mm."""
    if real_dist_mm <= 0:
        raise ValueError("Реальное расстояние должно быть больше 0 мм.")
    dx = p2_px[0] - p1_px[0]
    dy = p2_px[1] - p1_px[1]
    dist_px = math.hypot(dx, dy)
    if dist_px < 1.0:
        raise ValueError("Калибровочные точки слишком близко (расстояние < 1 px).")
    return real_dist_mm / dist_px


def snap_to_grid(x_mm: float, y_mm: float, grid_step_mm: float) -> tuple[float, float]:
    """Snap coordinates in mm to the nearest grid intersection."""
    if grid_step_mm <= 0:
        return (x_mm, y_mm)
    return (
        round(x_mm / grid_step_mm) * grid_step_mm,
        round(y_mm / grid_step_mm) * grid_step_mm,
    )


def snap_ortho_angle(
    start_mm: tuple[float, float],
    target_mm: tuple[float, float],
    step_deg: float = 45.0,
) -> tuple[float, float]:
    """Constrain segment (start_mm -> target_mm) to multiples of step_deg (default 45°: 0/45/90/135...).

    Projects the cursor vector onto the nearest allowed directional ray.
    """
    dx = target_mm[0] - start_mm[0]
    dy = target_mm[1] - start_mm[1]
    length = math.hypot(dx, dy)
    if length < 1e-6 or step_deg <= 0:
        return target_mm
    raw_angle_rad = math.atan2(dy, dx)
    step_rad = math.radians(step_deg)
    snapped_angle_rad = round(raw_angle_rad / step_rad) * step_rad
    cos_a = math.cos(snapped_angle_rad)
    sin_a = math.sin(snapped_angle_rad)
    proj_len = max(0.0, dx * cos_a + dy * sin_a)
    return (
        round(start_mm[0] + proj_len * cos_a, 2),
        round(start_mm[1] + proj_len * sin_a, 2),
    )


def is_angle_multiple(
    p1_mm: tuple[float, float],
    p2_mm: tuple[float, float],
    step_deg: float = 45.0,
    tolerance_deg: float = 1.0,
) -> bool:
    """True, если направление p1 -> p2 кратно step_deg (с допуском)."""
    dx = p2_mm[0] - p1_mm[0]
    dy = p2_mm[1] - p1_mm[1]
    if math.hypot(dx, dy) < 1e-6:
        return True
    ang = math.degrees(math.atan2(dy, dx)) % step_deg
    return min(ang, step_deg - ang) <= tolerance_deg


def calc_segment_length_mm(p1_mm: tuple[float, float], p2_mm: tuple[float, float]) -> float:
    """Euclidean distance between two points in mm."""
    return math.hypot(p2_mm[0] - p1_mm[0], p2_mm[1] - p1_mm[1])


def calc_double_line_corners(
    p1_mm: tuple[float, float],
    p2_mm: tuple[float, float],
    diameter_mm: float,
) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]:
    """Return 4 rectangle corner points (in mm) representing a round duct of width `diameter_mm`."""
    dx = p2_mm[0] - p1_mm[0]
    dy = p2_mm[1] - p1_mm[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        half = diameter_mm / 2.0
        return (
            (p1_mm[0], p1_mm[1] - half),
            (p1_mm[0], p1_mm[1] - half),
            (p1_mm[0], p1_mm[1] + half),
            (p1_mm[0], p1_mm[1] + half),
        )
    nx = -dy / length
    ny = dx / length
    half = diameter_mm / 2.0
    c1 = (p1_mm[0] + nx * half, p1_mm[1] + ny * half)
    c2 = (p2_mm[0] + nx * half, p2_mm[1] + ny * half)
    c3 = (p2_mm[0] - nx * half, p2_mm[1] - ny * half)
    c4 = (p1_mm[0] - nx * half, p1_mm[1] - ny * half)
    return (c1, c2, c3, c4)


# ---------------------------------------------------------------------------
# Отводы (дуги) и врезки тройников
# ---------------------------------------------------------------------------
def unit_vector(p_from: Point, p_to: Point) -> Point | None:
    """Единичный вектор от p_from к p_to (None, если точки совпадают)."""
    dx = p_to[0] - p_from[0]
    dy = p_to[1] - p_from[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return None
    return (dx / length, dy / length)


@dataclass(slots=True)
class ElbowGeometry:
    """Геометрия отвода: дуга осевой линии и две дуги стенок."""

    trim_mm: float          # на сколько укорачиваются примыкающие прямые участки
    radius_mm: float        # радиус по оси
    turn_deg: float         # угол поворота трассы (45, 90, ...)
    center: Point
    outer_pts: list[Point]  # стенка с большим радиусом
    inner_pts: list[Point]  # стенка с меньшим радиусом
    axis_pts: list[Point]   # осевая линия


def elbow_bend_geometry(
    corner: Point,
    dir_a: Point,
    dir_b: Point,
    diameter_mm: float,
    len_a_mm: float,
    len_b_mm: float,
    radius_factor: float = 1.0,
) -> ElbowGeometry | None:
    """Построить отвод в углу `corner`.

    dir_a, dir_b — единичные векторы от угла вдоль двух примыкающих труб (от узла наружу).
    len_a_mm, len_b_mm — полные длины этих труб (чтобы отвод не «съел» трубу целиком).
    Возвращает None, если поворот почти нулевой (труба прямая) или почти разворот.
    """
    dot = max(-1.0, min(1.0, dir_a[0] * dir_b[0] + dir_a[1] * dir_b[1]))
    interior = math.acos(dot)          # угол между «ногами»; 180° = прямая
    turn = math.pi - interior          # угол поворота трассы
    if turn < math.radians(5.0) or turn > math.radians(170.0):
        return None
    half_turn = turn / 2.0
    radius = max(diameter_mm * radius_factor, 60.0)
    trim = radius * math.tan(half_turn)
    trim_max = 0.45 * min(len_a_mm, len_b_mm)
    if trim > trim_max:
        trim = trim_max
        radius = trim / math.tan(half_turn)
    if trim < 5.0:
        return None
    ta = (corner[0] + dir_a[0] * trim, corner[1] + dir_a[1] * trim)
    tb = (corner[0] + dir_b[0] * trim, corner[1] + dir_b[1] * trim)
    bx = dir_a[0] + dir_b[0]
    by = dir_a[1] + dir_b[1]
    bl = math.hypot(bx, by)
    if bl < 1e-9:
        return None
    bx /= bl
    by /= bl
    dist_c = radius / math.sin(interior / 2.0)
    center = (corner[0] + bx * dist_c, corner[1] + by * dist_c)
    ang_a = math.atan2(ta[1] - center[1], ta[0] - center[0])
    ang_b = math.atan2(tb[1] - center[1], tb[0] - center[0])
    sweep = ang_b - ang_a
    while sweep > math.pi:
        sweep -= 2.0 * math.pi
    while sweep <= -math.pi:
        sweep += 2.0 * math.pi
    steps = max(6, int(math.degrees(abs(sweep)) / 3.0) + 1)
    half = diameter_mm / 2.0
    r_out = radius + half
    r_in = max(radius - half, 1.0)
    outer: list[Point] = []
    inner: list[Point] = []
    axis: list[Point] = []
    for i in range(steps + 1):
        a = ang_a + sweep * i / steps
        ca = math.cos(a)
        sa = math.sin(a)
        outer.append((center[0] + r_out * ca, center[1] + r_out * sa))
        inner.append((center[0] + r_in * ca, center[1] + r_in * sa))
        axis.append((center[0] + radius * ca, center[1] + radius * sa))
    return ElbowGeometry(
        trim_mm=trim,
        radius_mm=radius,
        turn_deg=math.degrees(turn),
        center=center,
        outer_pts=outer,
        inner_pts=inner,
        axis_pts=axis,
    )


def tee_opening(
    node_xy: Point,
    main_axis: Point,
    main_diameter_mm: float,
    branch_dir: Point,
    branch_diameter_mm: float,
) -> tuple[Point, Point, Point] | None:
    """Где стенки отвода упираются в стенку основной трубы.

    Возвращает (mp, p_plus, p_minus):
      mp      — единичная нормаль к основной трубе, направленная в сторону отвода;
      p_plus, p_minus — две точки на стенке основной трубы (для двух стенок отвода).
    None — если отвод почти параллелен основной трубе.
    """
    mp = (-main_axis[1], main_axis[0])
    sin_phi = branch_dir[0] * mp[0] + branch_dir[1] * mp[1]
    if sin_phi < 0.0:
        mp = (-mp[0], -mp[1])
        sin_phi = -sin_phi
    if sin_phi < 0.3:
        return None
    bn = (-branch_dir[1], branch_dir[0])
    bn_mp = bn[0] * mp[0] + bn[1] * mp[1]
    pts: list[Point] = []
    for sgn in (1.0, -1.0):
        off = sgn * branch_diameter_mm / 2.0
        t = (main_diameter_mm / 2.0 - off * bn_mp) / sin_phi
        pts.append(
            (
                node_xy[0] + bn[0] * off + branch_dir[0] * t,
                node_xy[1] + bn[1] * off + branch_dir[1] * t,
            )
        )
    return mp, pts[0], pts[1]


def subtract_intervals(
    lo: float,
    hi: float,
    gaps: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Из отрезка [lo, hi] вычесть список «дыр»; вернуть оставшиеся куски."""
    pieces: list[tuple[float, float]] = [(lo, hi)]
    for g0, g1 in gaps:
        if g1 < g0:
            g0, g1 = g1, g0
        new_pieces: list[tuple[float, float]] = []
        for a, b in pieces:
            if g1 <= a or g0 >= b:
                new_pieces.append((a, b))
                continue
            if g0 > a:
                new_pieces.append((a, g0))
            if g1 < b:
                new_pieces.append((g1, b))
        pieces = new_pieces
    return [(a, b) for a, b in pieces if b - a > 1e-6]


# ---------------------------------------------------------------------------
# Гибкие воздуховоды: волнистая стенка
# ---------------------------------------------------------------------------
def wavy_polyline(
    p0: Point,
    p1: Point,
    amplitude_mm: float,
    wavelength_mm: float,
    samples_per_wave: int = 8,
    max_points: int = 3000,
) -> list[Point]:
    """Волнистая линия от p0 до p1 (синусоида вдоль отрезка).

    Число волн целое, поэтому концы линии лежат ровно в p0 и p1.
    """
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    length = math.hypot(dx, dy)
    if length < 1e-6 or amplitude_mm <= 0.0 or wavelength_mm <= 0.0:
        return [p0, p1]
    ux = dx / length
    uy = dy / length
    nx = -uy
    ny = ux
    waves = max(1, int(round(length / wavelength_mm)))
    steps = min(waves * max(4, samples_per_wave), max_points)
    pts: list[Point] = []
    for i in range(steps + 1):
        t = i / steps
        s = length * t
        off = amplitude_mm * math.sin(2.0 * math.pi * waves * t)
        pts.append((p0[0] + ux * s + nx * off, p0[1] + uy * s + ny * off))
    pts[0] = p0
    pts[-1] = p1
    return pts
