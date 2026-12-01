"""Геометрия перехода между диаметрами без Qt.

Переход рисуется трапецией длиной L (из таблицы Арктос) вдоль оси трубы.
Тип 1 (центральный): оба края симметричны относительно оси.
Тип 2 (односторонний): одна стенка прямая и продолжает стенку большой трубы,
при этом ось малой трубы смещается на (Ø1 − Ø2) / 2 в сторону прямой стенки.

Этим модулем пользуются и экран (items.py), и экспорт (duct_layout.py).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from hvac_cad.domain.arktos_data import reducer_length_mm
from hvac_cad.domain.enums import NodeType

Point = tuple[float, float]

# Для однолинейного режима: условная полуширина значка относительно длины перехода
SINGLE_LINE_HALF_WIDTH_RATIO = 0.30


@dataclass(slots=True)
class ReducerGeometry:
    """Готовая геометрия одного перехода (мм, Y вниз, как в плане)."""

    node_id: int | None
    center: Point
    axis: Point  # единичный вектор от большого диаметра к малому
    big_d: float
    small_d: float
    length_mm: float
    found: bool  # True, если пара диаметров есть в таблице Арктос
    is_side: bool  # True — Тип 2 (односторонний)
    polygon: list[Point]  # 4 точки трапеции
    walls: list[tuple[Point, Point]]  # две боковые стенки
    axis_line: tuple[Point, Point]  # осевая линия от большого края к малому
    big_dir: Point  # от центра к большой трубе
    small_dir: Point  # от центра к малой трубе
    small_shift: Point = (0.0, 0.0)  # смещение оси малой трубы относительно большой
    big_end: Point = (0.0, 0.0)  # где к переходу подходит ось большой трубы
    small_end: Point = (0.0, 0.0)  # где к переходу подходит ось малой трубы (со смещением)


def _normal(u: Point) -> Point:
    """Нормаль к оси: при Y вниз для оси слева направо указывает вниз."""
    return (-u[1], u[0])


def flat_side_vector(u: Point, flat_raw: str) -> Point:
    """Единичный вектор на экране от оси к прямой стенке.

    u — единичный вектор от большого диаметра к малому.
    «left» («слева по ходу воздуха») при Y вниз — это сторона −n, «right» — n.
    """
    n = _normal(u)
    if flat_raw == "left":
        return (-n[0], -n[1])
    return n


def reducer_small_shift(
    u: Point,
    big_d: float,
    small_d: float,
    is_side: bool,
    flat_raw: str,
) -> Point:
    """Смещение оси малой трубы относительно оси большой (мм).

    Для центрального перехода — ноль. Для одностороннего — (Ø1 − Ø2) / 2
    в сторону прямой стенки.
    """
    if not is_side:
        return (0.0, 0.0)
    mag = (float(big_d) - float(small_d)) / 2.0
    sx, sy = flat_side_vector(u, flat_raw)
    return (sx * mag, sy * mag)


def flat_side_choices(u: Point) -> list[tuple[str, str]]:
    """Варианты выбора прямой стенки «по экрану».

    Возвращает список из двух пар (подпись, значение «left»/«right» для базы).
    Труба горизонтальная или наклонная — «вверх/вниз», вертикальная — «влево/вправо».
    """
    vertical = abs(u[1]) > abs(u[0])
    if vertical:
        target_a, label_a = (-1.0, 0.0), "Прижат влево"
        target_b, label_b = (1.0, 0.0), "Прижат вправо"
    else:
        target_a, label_a = (0.0, -1.0), "Прижат вверх"
        target_b, label_b = (0.0, 1.0), "Прижат вниз"

    def pick(target: Point) -> str:
        lv = flat_side_vector(u, "left")
        rv = flat_side_vector(u, "right")
        dl = lv[0] * target[0] + lv[1] * target[1]
        dr = rv[0] * target[0] + rv[1] * target[1]
        return "left" if dl >= dr else "right"

    raw_a = pick(target_a)
    raw_b = "right" if raw_a == "left" else "left"
    return [(label_a, raw_a), (label_b, raw_b)]


def build_reducer_geometry(
    node,
    neighbours: list[tuple[Point, float]],
    single_line: bool = False,
    allow_equal_width: bool = False,
) -> ReducerGeometry | None:
    """Построить переход.

    neighbours — два элемента (единичный вектор от узла к соседней трубе, видимая ширина трубы).
    Возвращает None, если это не переход на прямом участке.
    """
    if getattr(node, "node_type", None) != NodeType.REDUCER:
        return None
    if len(neighbours) != 2:
        return None
    (dir1, d1), (dir2, d2) = neighbours
    if abs(d1 - d2) < 0.5 and not allow_equal_width:
        return None
    if dir1[0] * dir2[0] + dir1[1] * dir2[1] > -0.94:
        return None
    if d1 >= d2:
        big_dir, small_dir, big, small = dir1, dir2, d1, d2
    else:
        big_dir, small_dir, big, small = dir2, dir1, d2, d1

    ax = small_dir[0] - big_dir[0]
    ay = small_dir[1] - big_dir[1]
    norm = math.hypot(ax, ay)
    if norm < 1e-9:
        return None
    u: Point = (ax / norm, ay / norm)

    if abs(big - small) < 0.5:
        length, found = 120, True
    else:
        length, found = reducer_length_mm(int(round(big)), int(round(small)))
    length = float(length)

    if single_line:
        rb = max(length * SINGLE_LINE_HALF_WIDTH_RATIO, 40.0)
        rs = rb * small / big
    else:
        rb = big / 2.0
        rs = small / 2.0

    cx, cy = float(node.x_mm), float(node.y_mm)
    h = length / 2.0
    n: Point = _normal(u)
    big_c: Point = (cx - u[0] * h, cy - u[1] * h)
    small_c: Point = (cx + u[0] * h, cy + u[1] * h)

    type_raw = getattr(node.reducer_type, "value", node.reducer_type)
    is_side = type_raw == "side"
    flat_raw = getattr(node.reducer_flat_side, "value", node.reducer_flat_side)
    if is_side:
        # «Слева по ходу воздуха» при Y вниз — это сторона -n
        if flat_raw == "left":
            off_plus, off_minus = -rb + 2.0 * rs, -rb
        else:
            off_plus, off_minus = rb, rb - 2.0 * rs
    else:
        off_plus, off_minus = rs, -rs

    def at(c: Point, off: float) -> Point:
        return (c[0] + n[0] * off, c[1] + n[1] * off)

    bp = at(big_c, rb)
    bm = at(big_c, -rb)
    sp = at(small_c, off_plus)
    sm = at(small_c, off_minus)

    # Реальное смещение оси малой трубы (не зависит от режима отрисовки)
    shift = reducer_small_shift(u, big, small, is_side, str(flat_raw))
    small_end: Point = (small_c[0] + shift[0], small_c[1] + shift[1])
    axis_line = (big_c, small_end) if single_line else (big_c, small_c)

    return ReducerGeometry(
        node_id=getattr(node, "id", None),
        center=(cx, cy),
        axis=u,
        big_d=float(big),
        small_d=float(small),
        length_mm=length,
        found=bool(found),
        is_side=is_side,
        polygon=[bp, sp, sm, bm],
        walls=[(bp, sp), (bm, sm)],
        axis_line=axis_line,
        big_dir=big_dir,
        small_dir=small_dir,
        small_shift=shift,
        big_end=big_c,
        small_end=small_end,
    )


def reducer_code(g: ReducerGeometry) -> str:
    """Обозначение по каталогу Арктос: КП-У-<тип>-<Ø1>-<Ø2>."""
    kind = 2 if g.is_side else 1
    return f"КП-У-{kind}-{g.big_d:.0f}-{g.small_d:.0f}"


def reducer_callout_text(g: ReducerGeometry) -> str:
    """Текст сноски на плане."""
    return f"Переход Ø{g.big_d:.0f}/Ø{g.small_d:.0f}"


def reducer_callout_anchor(g: ReducerGeometry) -> Point:
    """Точка на трапеции, от которой идёт сноска: середина стенки, лежащей выше на плане."""
    (a0, b0), (a1, b1) = g.walls
    m0 = ((a0[0] + b0[0]) / 2.0, (a0[1] + b0[1]) / 2.0)
    m1 = ((a1[0] + b1[0]) / 2.0, (a1[1] + b1[1]) / 2.0)
    if abs(m0[1] - m1[1]) < 1.0:
        return m0 if m0[0] >= m1[0] else m1
    return m0 if m0[1] < m1[1] else m1


def reducer_callout_points(g: ReducerGeometry, leader_mm: float, shelf_mm: float) -> tuple[Point, Point, Point]:
    """Сноска в мм плана (для экспорта): начало на трапеции, излом, конец полки.

    Линия идёт под 45° вверх-вправо (Y вниз), дальше горизонтальная полка.
    """
    p0 = reducer_callout_anchor(g)
    p1 = (p0[0] + leader_mm, p0[1] - leader_mm)
    p2 = (p1[0] + shelf_mm, p1[1])
    return p0, p1, p2
