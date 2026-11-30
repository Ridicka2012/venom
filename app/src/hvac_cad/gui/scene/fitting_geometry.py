"""Геометрия тройников и крестовин на плане (без Qt).

Размеры L и H берутся из таблиц Арктос. На основной трубе рисуются две линии стыков
на расстоянии L/2 от центра узла в обе стороны, на каждом боковом патрубке — одна линия
на расстоянии H от оси основной трубы. Между линиями находится сам фитинг.
Модуль используют экран (items.py) и все экспорты (PDF, PNG, DXF).
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from hvac_cad.domain.arktos_data import cross_dimensions_mm, tee_dimensions_mm
from hvac_cad.domain.enums import NodeType

# Две трубы считаются «на одной прямой», если косинус угла между ними не больше этого значения
MAIN_PAIR_MAX_DOT = -0.94
# В однолинейном режиме линия стыка короче: половина длины = диаметр * это число
SINGLE_LINE_TICK_RATIO = 0.35

Point = tuple[float, float]


@dataclass(frozen=True, slots=True)
class FittingArm:
    """Одна труба, подходящая к узлу."""

    direction: Point  # единичный вектор от узла вдоль трубы
    diameter_mm: float
    ident: int = 0  # номер участка (нужен, чтобы выбор основной пары был однозначным)


@dataclass(frozen=True, slots=True)
class FittingGeometry:
    """Готовая геометрия тройника или крестовины в координатах плана (мм)."""

    center: Point
    node_type: NodeType
    d_main_mm: float
    d_branch_mm: float
    length_mm: float  # L: длина по основной трубе
    height_mm: float  # H: от оси основной трубы до торца бокового патрубка
    main_axis: Point  # единичный вектор вдоль основной трубы
    main_arms: tuple[int, int]  # номера труб основной пары (по списку arms)
    joints: tuple[tuple[Point, Point], ...]  # линии стыков: пары точек
    polygons: tuple[tuple[Point, ...], ...]  # контуры тела фитинга (для выбора и подсветки)


def pick_main_pair(arms: Sequence[FittingArm]) -> tuple[int, int] | None:
    """Основная пара: две трубы на одной прямой с наибольшим диаметром.
    Ключ выбора такой же, как в plan_scene._fitting_pipe_info."""
    best: tuple[int, int] | None = None
    best_key: tuple[float, float, float] | None = None
    for i in range(len(arms)):
        for j in range(i + 1, len(arms)):
            a = arms[i]
            b = arms[j]
            dot = a.direction[0] * b.direction[0] + a.direction[1] * b.direction[1]
            if dot > MAIN_PAIR_MAX_DOT:
                continue
            key = (-max(a.diameter_mm, b.diameter_mm), float(a.ident + b.ident), dot)
            if best_key is None or key < best_key:
                best_key = key
                best = (i, j)
    return best


def fitting_dimensions_mm(node_type: NodeType, d_main: float, d_branch: float) -> tuple[float, float]:
    """(L, H) тройника или крестовины по таблицам Арктос; вне таблицы — расчётные значения."""
    dm = int(round(d_main))
    db = int(round(d_branch))
    if node_type == NodeType.CROSS:
        res = cross_dimensions_mm(dm, db)
    else:
        res = tee_dimensions_mm(dm, db)
    return (float(res[0]), float(res[1]))


def _rect(center: Point, u: Point, n: Point, a0: float, a1: float, half_w: float) -> tuple[Point, ...]:
    """Прямоугольник вдоль вектора u: от a0 до a1 по оси, ширина 2*half_w."""
    cx, cy = center
    return (
        (cx + u[0] * a0 + n[0] * half_w, cy + u[1] * a0 + n[1] * half_w),
        (cx + u[0] * a1 + n[0] * half_w, cy + u[1] * a1 + n[1] * half_w),
        (cx + u[0] * a1 - n[0] * half_w, cy + u[1] * a1 - n[1] * half_w),
        (cx + u[0] * a0 - n[0] * half_w, cy + u[1] * a0 - n[1] * half_w),
    )


def build_fitting_geometry(
    node_type: NodeType,
    center: Point,
    arms: Sequence[FittingArm],
    single_line: bool = False,
) -> FittingGeometry | None:
    """Геометрия тройника (JUNCTION) или крестовины (CROSS).
    None — если это не тройник/крестовина: меньше трёх труб или нет двух труб на одной прямой."""
    if node_type not in (NodeType.JUNCTION, NodeType.CROSS):
        return None
    if len(arms) < 3:
        return None
    pair = pick_main_pair(arms)
    if pair is None:
        return None
    i, j = pair
    arm_i = arms[i]
    arm_j = arms[j]
    ux = arm_i.direction[0] - arm_j.direction[0]
    uy = arm_i.direction[1] - arm_j.direction[1]
    ln = math.hypot(ux, uy)
    if ln < 1e-9:
        return None
    u: Point = (ux / ln, uy / ln)
    n: Point = (-u[1], u[0])
    branches = [k for k in range(len(arms)) if k not in pair]
    d_main = max(arm_i.diameter_mm, arm_j.diameter_mm)
    d_branch = max(arms[k].diameter_mm for k in branches)
    length, height = fitting_dimensions_mm(node_type, d_main, d_branch)
    half = length / 2.0
    cx, cy = center

    def tick(diameter: float) -> float:
        return diameter * SINGLE_LINE_TICK_RATIO if single_line else diameter / 2.0

    joints: list[tuple[Point, Point]] = []
    polygons: list[tuple[Point, ...]] = []
    # Две линии стыков на основной трубе: у трубы arm_i (по u) и у трубы arm_j (против u)
    for sign, arm in ((1.0, arm_i), (-1.0, arm_j)):
        px = cx + u[0] * sign * half
        py = cy + u[1] * sign * half
        t = tick(arm.diameter_mm)
        joints.append(((px + n[0] * t, py + n[1] * t), (px - n[0] * t, py - n[1] * t)))
    polygons.append(_rect(center, u, n, -half, half, d_main / 2.0))
    # По линии стыка на каждом боковом патрубке
    for k in branches:
        arm = arms[k]
        bl = math.hypot(arm.direction[0], arm.direction[1])
        if bl < 1e-9:
            continue
        bd: Point = (arm.direction[0] / bl, arm.direction[1] / bl)
        bn: Point = (-bd[1], bd[0])
        px = cx + bd[0] * height
        py = cy + bd[1] * height
        t = tick(arm.diameter_mm)
        joints.append(((px + bn[0] * t, py + bn[1] * t), (px - bn[0] * t, py - bn[1] * t)))
        polygons.append(_rect(center, bd, bn, 0.0, height, arm.diameter_mm / 2.0))
    geo = FittingGeometry(
        center=center,
        node_type=node_type,
        d_main_mm=d_main,
        d_branch_mm=d_branch,
        length_mm=length,
        height_mm=height,
        main_axis=u,
        main_arms=(i, j),
        joints=tuple(joints),
        polygons=tuple(polygons),
    )
    return geo
