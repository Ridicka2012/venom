"""Виды воздуховодов: жёсткий и гибкий.

Гибкость хранится в шероховатости участка (поле roughness_mm в базе уже есть),
поэтому расчёт без изменений учитывает повышенные потери.
"""
from __future__ import annotations

from hvac_cad.config import DEFAULT_STEEL_ROUGHNESS_MM

# Эквивалентная шероховатость гибкого (спирального, алюминиевого, пластикового) воздуховода
FLEXIBLE_ROUGHNESS_MM = 3.0
# Всё, что шероховатее этого порога, считается гибким
FLEXIBLE_THRESHOLD_MM = 1.0


def is_flexible_roughness(roughness_mm: float) -> bool:
    return roughness_mm >= FLEXIBLE_THRESHOLD_MM


def is_flexible_segment(segment) -> bool:
    return is_flexible_roughness(float(segment.roughness_mm))


def roughness_for(flexible: bool) -> float:
    return FLEXIBLE_ROUGHNESS_MM if flexible else DEFAULT_STEEL_ROUGHNESS_MM
