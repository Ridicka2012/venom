"""Project-level domain models stored in *.hvac.sqlite."""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from hvac_cad.config import (
    DEFAULT_FAN_FLOW_RESERVE_PCT,
    DEFAULT_FAN_PRESSURE_RESERVE_PCT,
    DEFAULT_INDOOR_TEMP_C,
    DEFAULT_OUTDOOR_WINTER_TEMP_C,
    DEFAULT_STEEL_ROUGHNESS_MM,
    DEFAULT_SUPPLY_TARGET_TEMP_C,
    SUPPLY_COLOR_HEX,
)
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    AirCalcMethod,
    DischargeCapType,
    DuctRenderMode,
    DuctShape,
    HeaterType,
    NodeType,
    ReducerFlatSide,
    ReducerType,
    RoomType,
    SheetFormat,
    SystemType,
    UnitPort,
)

# Значения по умолчанию для коллектора и установок
DEFAULT_COLLECTOR_ZETA = 1.0          # КМС слияния потоков в коллекторе
DEFAULT_UNIT_LOSS_PA = 150.0          # Потеря давления установки, Па
DEFAULT_HEATER_LOSS_PA = 50.0         # Потеря давления нагревателя, Па
DEFAULT_RECOVERY_EFF_PCT = 70.0       # КПД рекуперации, %
DEFAULT_UMBRELLA_ZETA = 1.3           # КМС зонта вытяжного
DEFAULT_UMBRELLA_FLOW_M3H = 500.0     # Расход по умолчанию для вытяжного зонта 600×900, м³/ч
DEFAULT_RADIAL_VERTICAL_RISE_MM = 3000.0  # Высота вертикального стояка выброса «улитки», мм

_DEFAULT_BOX_SIZE_MM: dict[NodeType, tuple[float, float]] = {
    NodeType.COLLECTOR: (300.0, 700.0),
    NodeType.ERV: (1200.0, 800.0),
    NodeType.SUPPLY_UNIT: (1000.0, 600.0),
    NodeType.UMBRELLA: (600.0, 900.0),
    NodeType.RADIAL_FAN: (700.0, 600.0),
}

DISCHARGE_CAP_ZETA: dict[DischargeCapType, float] = {
    DischargeCapType.CAP_UMBRELLA: 1.3,
    DischargeCapType.DEFLECTOR: 0.6,
    DischargeCapType.TORCH: 1.0,
    DischargeCapType.ELBOW_OUT: 1.45,
}

DISCHARGE_CAP_TITLES: dict[DischargeCapType, str] = {
    DischargeCapType.CAP_UMBRELLA: "Зонт крышный (ЗК)",
    DischargeCapType.DEFLECTOR: "Дефлектор (ДФ)",
    DischargeCapType.TORCH: "Факельный выброс (открытый)",
    DischargeCapType.ELBOW_OUT: "Отвод 90° наружу с сеткой",
}


def default_radial_flange_for_diameter(diam_mm: int) -> tuple[int, int]:
    """Типовой плоский выходной фланец A×B (мм) радиальной «улитки» по диаметру всаса."""
    d = int(diam_mm)
    if d <= 160:
        return (180, 130)
    if d <= 200:
        return (220, 160)
    if d <= 250:
        return (250, 180)
    if d <= 315:
        return (315, 220)
    if d <= 355:
        return (355, 250)
    if d <= 450:
        return (400, 280)
    return (500, 350)


@dataclass(slots=True)
class ProjectMeta:
    id: int = 1
    project_code: str = "01-2026-ОВ"
    project_name: str = "Система вентиляции помещений"
    object_address: str = ""
    stage: str = "Р"
    organization: str = "ООО «ПроектОВиК»"
    designer: str = ""
    checker: str = ""
    sheet_format: SheetFormat = SheetFormat.A3
    sheet_scale_text: str = "1:100"
    duct_render_mode: DuctRenderMode = DuctRenderMode.DOUBLE_LINE
    allow_table_overflow_sheet: bool = True
    outdoor_winter_temp_c: float = DEFAULT_OUTDOOR_WINTER_TEMP_C
    indoor_temp_c: float = DEFAULT_INDOOR_TEMP_C
    supply_target_temp_c: float = DEFAULT_SUPPLY_TARGET_TEMP_C


@dataclass(slots=True)
class UnderlayPlan:
    id: int | None = None
    name: str = "План 1 этажа"
    image_path: str = ""
    image_width_px: int = 0
    image_height_px: int = 0
    calib_p1_x_px: float = 0.0
    calib_p1_y_px: float = 0.0
    calib_p2_x_px: float = 0.0
    calib_p2_y_px: float = 0.0
    calib_real_dist_mm: float = 1000.0
    mm_per_px: float = 10.0  # По умолчанию 1 px = 10 мм до калибровки
    image_blob: bytes | None = None  # Сжатое изображение подложки внутри файла проекта
    pdf_page: int = 1


@dataclass(slots=True)
class Room:
    """Room parameters for air exchange calculation per SP 60.13330.2020 / SP 54.13330."""

    id: int | None = None
    number: str = "101"
    name: str = "Помещение"
    room_type: RoomType = RoomType.CUSTOM
    area_m2: float = 20.0
    height_m: float = 3.0
    occupants_count: int = 2
    norm_flow_per_person_m3h: float = 60.0  # СП 60.13330 Прил. И
    supply_rate_1h: float = 1.0             # Кратность притока, 1/ч
    exhaust_rate_1h: float = 1.0            # Кратность вытяжки, 1/ч
    calc_method: AirCalcMethod = AirCalcMethod.MAX_OF_RATE_AND_PEOPLE
    manual_supply_m3h: float = 0.0
    manual_exhaust_m3h: float = 0.0
    calc_supply_m3h: float = 0.0
    calc_exhaust_m3h: float = 0.0
    polygon_json: str = "[]"                # Контур помещения на плане (список [x_mm, y_mm])

    @property
    def volume_m3(self) -> float:
        return self.area_m2 * self.height_m


@dataclass(slots=True)
class VentSystem:
    id: int | None = None
    code: str = "П1"
    name: str = "Приточная система П1"
    system_type: SystemType = SystemType.SUPPLY
    color_hex: str = SUPPLY_COLOR_HEX
    fan_catalog_id: int | None = None
    fan_reserve_flow_pct: float = DEFAULT_FAN_FLOW_RESERVE_PCT
    fan_reserve_pressure_pct: float = DEFAULT_FAN_PRESSURE_RESERVE_PCT


@dataclass(slots=True)
class NetworkNode:
    """Topological node of the duct network (coordinates in real mm)."""

    id: int | None = None
    system_id: int = 0
    node_type: NodeType = NodeType.JUNCTION
    x_mm: float = 0.0
    y_mm: float = 0.0
    elevation_mm: float = 2800.0
    rotation_deg: float = 0.0
    room_id: int | None = None
    fitting_catalog_id: int | None = None
    terminal_catalog_id: int | None = None
    fan_catalog_id: int | None = None
    flow_m3h: float = 0.0
    zeta_override: float | None = None
    label: str = ""
    silencer_catalog_id: int | None = None
    # --- Коллектор и установки (прямоугольный бокс) ---
    width_mm: float = 0.0
    height_mm: float = 0.0
    unit_loss_pa: float = 0.0
    recovery_eff_pct: float = DEFAULT_RECOVERY_EFF_PCT
    heater_enabled: bool = False
    heater_type: HeaterType = HeaterType.WATER
    heater_power_kw: float = 0.0
    heater_loss_pa: float = DEFAULT_HEATER_LOSS_PA
    exhaust_system_id: int | None = None
    # --- Переход диаметра и дроссель-клапан ---
    reducer_type: ReducerType = ReducerType.CENTRAL
    reducer_flat_side: ReducerFlatSide = ReducerFlatSide.LEFT
    damper_angle_deg: float = 0.0
    end_elbow_90: bool = True
    # --- Радиальный вентилятор «улитка» (всас, плоский выброс вверх, стояк и гибкие вставки) ---
    inlet_shape: DuctShape = DuctShape.ROUND
    inlet_diameter_mm: int = 250
    inlet_width_mm: int = 250
    inlet_height_mm: int = 180
    outlet_shape: DuctShape = DuctShape.RECT
    outlet_diameter_mm: int = 250
    outlet_width_mm: int = 250
    outlet_height_mm: int = 180
    vertical_rise_mm: float = DEFAULT_RADIAL_VERTICAL_RISE_MM
    stack_diameter_mm: int = 250
    discharge_cap: DischargeCapType = DischargeCapType.CAP_UMBRELLA
    flex_inlet: bool = True
    flex_outlet: bool = True

    @property
    def is_box(self) -> bool:
        return self.node_type in BOX_NODE_TYPES

    @property
    def inlet_is_rect(self) -> bool:
        raw = getattr(self.inlet_shape, "value", self.inlet_shape)
        return str(raw) == "rect" and self.inlet_width_mm > 0 and self.inlet_height_mm > 0

    @property
    def outlet_is_rect(self) -> bool:
        raw = getattr(self.outlet_shape, "value", self.outlet_shape)
        return str(raw) == "rect" and self.outlet_width_mm > 0 and self.outlet_height_mm > 0

    @property
    def inlet_section_label(self) -> str:
        if self.inlet_is_rect:
            return f"{self.inlet_width_mm}×{self.inlet_height_mm}"
        return f"Ø{self.inlet_diameter_mm}"

    @property
    def outlet_section_label(self) -> str:
        if self.outlet_is_rect:
            return f"{self.outlet_width_mm}×{self.outlet_height_mm}"
        return f"Ø{self.outlet_diameter_mm}"

    @property
    def inlet_section_signature(self) -> tuple[str, int, int]:
        if self.inlet_is_rect:
            return ("rect", int(self.inlet_width_mm), int(self.inlet_height_mm))
        return ("round", int(self.inlet_diameter_mm), 0)

    @property
    def outlet_section_signature(self) -> tuple[str, int, int]:
        if self.outlet_is_rect:
            return ("rect", int(self.outlet_width_mm), int(self.outlet_height_mm))
        return ("round", int(self.outlet_diameter_mm), 0)

    @property
    def inlet_area_m2(self) -> float:
        if self.inlet_is_rect:
            return (float(self.inlet_width_mm) * float(self.inlet_height_mm)) / 1_000_000.0
        return math.pi * ((float(self.inlet_diameter_mm) / 1000.0) ** 2) / 4.0

    @property
    def outlet_area_m2(self) -> float:
        if self.outlet_is_rect:
            return (float(self.outlet_width_mm) * float(self.outlet_height_mm)) / 1_000_000.0
        return math.pi * ((float(self.outlet_diameter_mm) / 1000.0) ** 2) / 4.0

    @property
    def inlet_eq_diameter_mm(self) -> int:
        if self.inlet_is_rect:
            return max(50, round(math.sqrt(4.0 * float(self.inlet_width_mm) * float(self.inlet_height_mm) / math.pi)))
        return max(50, int(self.inlet_diameter_mm))

    @property
    def outlet_eq_diameter_mm(self) -> int:
        if self.outlet_is_rect:
            return max(50, round(math.sqrt(4.0 * float(self.outlet_width_mm) * float(self.outlet_height_mm) / math.pi)))
        return max(50, int(self.outlet_diameter_mm))

    @property
    def total_unit_loss_pa(self) -> float:
        loss = self.unit_loss_pa
        if self.heater_enabled:
            loss += self.heater_loss_pa
        return loss


def default_box_size_mm(node_type: NodeType) -> tuple[float, float]:
    return _DEFAULT_BOX_SIZE_MM.get(node_type, (0.0, 0.0))


def apply_box_defaults(node: NetworkNode, with_heater: bool = False) -> None:
    w, h = default_box_size_mm(node.node_type)
    if node.width_mm <= 0.0:
        node.width_mm = w
    if node.height_mm <= 0.0:
        node.height_mm = h
    if node.node_type in (NodeType.ERV, NodeType.SUPPLY_UNIT):
        node.unit_loss_pa = DEFAULT_UNIT_LOSS_PA
        node.heater_loss_pa = DEFAULT_HEATER_LOSS_PA
        node.heater_enabled = with_heater
    if node.node_type == NodeType.ERV:
        node.recovery_eff_pct = DEFAULT_RECOVERY_EFF_PCT
    if node.node_type == NodeType.UMBRELLA:
        node.zeta_override = DEFAULT_UMBRELLA_ZETA
        if node.flow_m3h <= 0.0:
            node.flow_m3h = DEFAULT_UMBRELLA_FLOW_M3H
    if node.node_type == NodeType.RADIAL_FAN:
        fw, fh = default_radial_flange_for_diameter(node.inlet_diameter_mm)
        if node.inlet_width_mm <= 0:
            node.inlet_width_mm = fw
        if node.inlet_height_mm <= 0:
            node.inlet_height_mm = fh
        if node.outlet_width_mm <= 0:
            node.outlet_width_mm = fw
        if node.outlet_height_mm <= 0:
            node.outlet_height_mm = fh


@dataclass(slots=True)
class DuctSegment:
    """Straight round or rectangular duct segment between two NetworkNodes."""

    id: int | None = None
    system_id: int = 0
    start_node_id: int = 0
    end_node_id: int = 0
    duct_catalog_id: int | None = None
    diameter_mm: int = 160
    length_mm: float = 1000.0
    roughness_mm: float = DEFAULT_STEEL_ROUGHNESS_MM
    flow_m3h: float = 0.0
    zeta_extra: float = 0.0
    start_port: UnitPort | None = None
    end_port: UnitPort | None = None
    duct_shape: DuctShape = DuctShape.ROUND
    rect_width_mm: int = 0   # Ширина A (в плане), мм
    rect_height_mm: int = 0  # Высота B, мм

    @property
    def is_rect(self) -> bool:
        raw_shape = getattr(self.duct_shape, "value", self.duct_shape)
        return str(raw_shape) == "rect" and self.rect_width_mm > 0 and self.rect_height_mm > 0

    @property
    def plan_width_mm(self) -> float:
        """Видимая ширина воздуховода на плане (A для прямоугольного, ØD для круглого), мм."""
        if self.is_rect:
            return float(self.rect_width_mm)
        return float(self.diameter_mm)

    @property
    def hydraulic_diameter_mm(self) -> float:
        """Эквивалентный гидравлический диаметр Dг = 2AB/(A+B) (СП 60.13330), мм."""
        if self.is_rect:
            a = float(self.rect_width_mm)
            b = float(self.rect_height_mm)
            return (2.0 * a * b) / max(a + b, 1.0)
        return float(self.diameter_mm)

    @property
    def area_equivalent_diameter_mm(self) -> float:
        """Диаметр круглого воздуховода равной площади сечения sqrt(4*A*B/pi), мм."""
        if self.is_rect:
            return math.sqrt(4.0 * float(self.rect_width_mm) * float(self.rect_height_mm) / math.pi)
        return float(self.diameter_mm)

    @property
    def area_m2(self) -> float:
        """Живое сечение воздуховода, м²."""
        if self.is_rect:
            return (float(self.rect_width_mm) * float(self.rect_height_mm)) / 1_000_000.0
        d_m = float(self.diameter_mm) / 1000.0
        return math.pi * (d_m ** 2) / 4.0

    @property
    def section_label(self) -> str:
        """Обозначение сечения по ГОСТ: '200×100' или 'Ø160'."""
        if self.is_rect:
            return f"{self.rect_width_mm}×{self.rect_height_mm}"
        return f"Ø{self.diameter_mm}"

    @property
    def short_section_label(self) -> str:
        """Краткая подпись на плане: '200×100' или 'ø160'."""
        if self.is_rect:
            return f"{self.rect_width_mm}×{self.rect_height_mm}"
        return f"ø{self.diameter_mm}"

    @property
    def section_signature(self) -> tuple[str, int, int]:
        """Уникальный ключ сечения для обнаружения переходов."""
        if self.is_rect:
            return ("rect", int(self.rect_width_mm), int(self.rect_height_mm))
        return ("round", int(self.diameter_mm), 0)


@dataclass(slots=True)
class ProjectData:
    """Aggregated in-memory representation of a ventilation project."""

    meta: ProjectMeta = field(default_factory=ProjectMeta)
    underlays: list[UnderlayPlan] = field(default_factory=list)
    rooms: list[Room] = field(default_factory=list)
    systems: list[VentSystem] = field(default_factory=list)
    nodes: list[NetworkNode] = field(default_factory=list)
    segments: list[DuctSegment] = field(default_factory=list)
