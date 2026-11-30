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


ALLOWED_TURN_ANGLES_DEG: tuple[float, ...] = (0.0, 15.0, 30.0, 45.0, 60.0, 90.0)


def _project_exact_ray(
    start_mm: tuple[float, float],
    angle_deg: float,
    dx: float,
    dy: float,
    min_len: float = 0.0,
) -> tuple[float, float]:
    """Проекция вектора (dx, dy) на луч под точным углом angle_deg (0°/90° без погрешности float)."""
    norm_deg = angle_deg % 360.0
    rad = math.radians(norm_deg)
    cos_a = math.cos(rad)
    sin_a = math.sin(rad)
    proj_len = max(min_len, dx * cos_a + dy * sin_a)
    if abs(norm_deg - 0.0) < 1e-6 or abs(norm_deg - 360.0) < 1e-6:
        return (round(start_mm[0] + proj_len, 2), start_mm[1])
    if abs(norm_deg - 180.0) < 1e-6:
        return (round(start_mm[0] - proj_len, 2), start_mm[1])
    if abs(norm_deg - 90.0) < 1e-6:
        return (start_mm[0], round(start_mm[1] + proj_len, 2))
    if abs(norm_deg - 270.0) < 1e-6:
        return (start_mm[0], round(start_mm[1] - proj_len, 2))
    return (
        round(start_mm[0] + proj_len * cos_a, 2),
        round(start_mm[1] + proj_len * sin_a, 2),
    )


def snap_ortho_angle(
    start_mm: tuple[float, float],
    target_mm: tuple[float, float],
    step_deg: float = 15.0,
) -> tuple[float, float]:
    """Constrain segment (start_mm -> target_mm) to multiples of step_deg (default 15°).

    Projects the cursor vector onto the nearest allowed directional ray.
    """
    dx = target_mm[0] - start_mm[0]
    dy = target_mm[1] - start_mm[1]
    length = math.hypot(dx, dy)
    if length < 1e-6 or step_deg <= 0:
        return target_mm
    raw_deg = math.degrees(math.atan2(dy, dx))
    snapped_deg = round(raw_deg / step_deg) * step_deg
    return _project_exact_ray(start_mm, snapped_deg, dx, dy, min_len=0.0)


def snap_continuation_point(
    prev_mm: tuple[float, float],
    start_mm: tuple[float, float],
    target_mm: tuple[float, float],
    allowed_turns_deg: tuple[float, ...] = ALLOWED_TURN_ANGLES_DEG,
) -> tuple[float, float]:
    """Snap outgoing ray (start_mm -> target_mm) to allowed standard elbow turns
    (0°, ±15°, ±30°, ±45°, ±60°, ±90°) relative to incoming segment (prev_mm -> start_mm).

    Входящее направление сначала выравнивается до кратного 15°, чтобы сдвиг оси
    после одностороннего перехода или патрубка никогда не давал наклон ~1–2°.
    """
    in_dx = start_mm[0] - prev_mm[0]
    in_dy = start_mm[1] - prev_mm[1]
    if math.hypot(in_dx, in_dy) < 1e-6:
        return snap_ortho_angle(start_mm, target_mm, step_deg=15.0)
    dx = target_mm[0] - start_mm[0]
    dy = target_mm[1] - start_mm[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return target_mm
    in_deg = round(math.degrees(math.atan2(in_dy, in_dx)) / 15.0) * 15.0
    raw_rad = math.atan2(dy, dx)
    candidates_deg: list[float] = []
    for t_deg in allowed_turns_deg:
        candidates_deg.append(in_deg + t_deg)
        if t_deg > 0.0:
            candidates_deg.append(in_deg - t_deg)
    best_deg = candidates_deg[0]
    best_diff = 1e9
    for cand_deg in candidates_deg:
        cand_rad = math.radians(cand_deg)
        diff = abs(math.atan2(math.sin(raw_rad - cand_rad), math.cos(raw_rad - cand_rad)))
        if diff < best_diff:
            best_diff = diff
            best_deg = cand_deg
    return _project_exact_ray(start_mm, best_deg, dx, dy, min_len=length * 0.5)


def is_angle_multiple(
    p1_mm: tuple[float, float],
    p2_mm: tuple[float, float],
    step_deg: float = 15.0,
    tolerance_deg: float = 0.35,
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


# ---------------------------------------------------------------------------
# Дроссель-клапан (ГОСТ 21.602-2016): геометрический символ для экрана и экспорта
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class DamperSymbolGeometry:
    """Условное графическое обозначение круглого дроссель-клапана на воздуховоде."""

    half_length_mm: float
    half_width_mm: float
    body_corners: list[Point]
    flange_lines: list[tuple[Point, Point]]
    blade_line: tuple[Point, Point]
    pivot_center: Point
    pivot_radius_mm: float
    handle_lines: list[tuple[Point, Point]]


def damper_half_length_mm(diameter_mm: float, single_line: bool = False) -> float:
    """Половина условной длины корпуса дроссель-клапана вдоль оси воздуховода (мм)."""
    half_w = 80.0 if single_line else max(float(diameter_mm) / 2.0, 65.0)
    return max(half_w * 0.72, 55.0)


def damper_symbol_geometry(
    center: Point,
    axis_dir: Point,
    diameter_mm: float,
    angle_deg: float = 0.0,
    single_line: bool = False,
) -> DamperSymbolGeometry:
    """Построить контур дроссель-клапана, фланцы, заслонку и ручку привода."""
    cx, cy = center
    norm = math.hypot(axis_dir[0], axis_dir[1])
    ux, uy = (axis_dir[0] / norm, axis_dir[1] / norm) if norm > 1e-6 else (1.0, 0.0)
    nx, ny = -uy, ux

    hw = 80.0 if single_line else max(float(diameter_mm) / 2.0, 65.0)
    hl = damper_half_length_mm(diameter_mm, single_line)

    def P(sl: float, sw: float) -> Point:
        return (cx + ux * sl + nx * sw, cy + uy * sl + ny * sw)

    body_corners = [P(-hl, -hw), P(hl, -hw), P(hl, hw), P(-hl, hw)]
    flange_ext = hw + 20.0
    flange_lines = [
        (P(-hl, -flange_ext), P(-hl, flange_ext)),
        (P(hl, -flange_ext), P(hl, flange_ext)),
    ]

    # Заслонка: при 0° (открыт) — наклон ~22° к оси для читаемости значка ГОСТ,
    # при 90° (закрыт) — строго поперёк потока (90°).
    clamped = max(0.0, min(90.0, float(angle_deg)))
    vis_rad = math.radians(22.0 + (clamped / 90.0) * 68.0)
    bx = ux * math.cos(vis_rad) + nx * math.sin(vis_rad)
    by = uy * math.cos(vis_rad) + ny * math.sin(vis_rad)
    b_len = min(hw * 0.90, math.hypot(hl, hw) * 0.78)
    blade_line = ((cx - bx * b_len, cy - by * b_len), (cx + bx * b_len, cy + by * b_len))

    pivot_r = max(14.0, min(hw * 0.22, 24.0))
    stem_base = P(0.0, -hw)
    stem_tip = P(0.0, -(hw + 46.0))
    t_bar = (P(-24.0, -(hw + 46.0)), P(24.0, -(hw + 46.0)))
    handle_lines = [(stem_base, stem_tip), t_bar]

    return DamperSymbolGeometry(
        half_length_mm=hl,
        half_width_mm=hw,
        body_corners=body_corners,
        flange_lines=flange_lines,
        blade_line=blade_line,
        pivot_center=center,
        pivot_radius_mm=pivot_r,
        handle_lines=handle_lines,
    )
