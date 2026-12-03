"""Catalog domain models (equipment and duct standard parts)."""
from __future__ import annotations

from dataclasses import dataclass

from hvac_cad.domain.enums import FanType, FittingKind, TerminalKind


@dataclass(slots=True)
class Manufacturer:
    id: int | None = None
    name: str = ""
    country: str = ""
    website: str = ""


@dataclass(slots=True)
class DuctCatalogItem:
    """Standard round duct specification (SP 60.13330 / GOST)."""

    id: int | None = None
    diameter_mm: int = 160
    wall_thickness_mm: float = 0.5
    roughness_mm: float = 0.1
    material: str = "Оцинкованная сталь"
    standard: str = "ГОСТ 24751-81 / СП 60.13330"
    manufacturer_id: int | None = None
    manufacturer_name: str = ""


@dataclass(slots=True)
class FittingCatalogItem:
    """Standard round duct fitting (elbow, tee, reducer)."""

    id: int | None = None
    kind: FittingKind = FittingKind.ELBOW_90
    name: str = ""
    diameter_mm: int = 160
    diameter2_mm: int | None = None  # Второе сечение (для перехода или ответвления тройника)
    angle_deg: float = 90.0
    radius_ratio: float = 1.0        # R/D для отвода
    default_zeta: float = 0.25       # Базовый КМС (может уточняться формульно)
    manufacturer_id: int | None = None
    manufacturer_name: str = ""


@dataclass(slots=True)
class TerminalCatalogItem:
    """Air distribution terminal (grille, diffuser, air valve)."""

    id: int | None = None
    kind: TerminalKind = TerminalKind.DIFFUSER
    model_name: str = ""
    mounting_type: str = "Потолочный / стеновой"
    connection_diameter_mm: int = 160
    min_flow_m3h: float = 50.0
    max_flow_m3h: float = 350.0
    face_area_m2: float = 0.015      # Площадь живого сечения, м²
    default_zeta: float = 2.5        # Базовый КМС решетки/диффузора
    noise_dba_nom: float = 28.0      # Уровень шума при номинальном расходе, дБА
    manufacturer_id: int | None = None
    manufacturer_name: str = ""


@dataclass(slots=True)
class FanCatalogItem:
    """Ventilation fan specification for tabular selection."""

    id: int | None = None
    model_name: str = ""
    fan_type: FanType = FanType.DUCT_ROUND
    connection_diameter_mm: int = 160
    min_flow_m3h: float = 100.0
    max_flow_m3h: float = 600.0
    nominal_flow_m3h: float = 400.0
    min_pressure_pa: float = 50.0
    max_pressure_pa: float = 350.0
    nominal_pressure_pa: float = 220.0
    power_w: float = 85.0
    voltage_v: int = 230
    noise_dba: float = 42.0
    weight_kg: float = 3.5
    manufacturer_id: int | None = None
    manufacturer_name: str = ""


@dataclass(slots=True)
class SilencerCatalogItem:
    """Round duct silencer (шумоглушитель): inline element with its own length and zeta."""

    id: int | None = None
    model_name: str = ""
    connection_diameter_mm: int = 160
    length_mm: int = 900             # Строительная длина (600 / 900 / 1200)
    default_zeta: float = 0.45       # КМС, отнесённый к скорости в присоединённом воздуховоде
    attenuation_db: float = 9.0      # Ориентировочное затухание шума, дБ
    manufacturer_id: int | None = None
    manufacturer_name: str = ""
