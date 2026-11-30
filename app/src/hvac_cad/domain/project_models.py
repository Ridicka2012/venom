"""Project-level domain models stored in *.hvac.sqlite."""
from __future__ import annotations
from dataclasses import dataclass, field
from hvac_cad.config import (
    DEFAULT_FAN_FLOW_RESERVE_PCT,
    DEFAULT_FAN_PRESSURE_RESERVE_PCT,
    DEFAULT_STEEL_ROUGHNESS_MM,
    SUPPLY_COLOR_HEX,
)
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    AirCalcMethod,
    DuctRenderMode,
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
_DEFAULT_BOX_SIZE_MM: dict[NodeType, tuple[float, float]] = {
    NodeType.COLLECTOR: (300.0, 700.0),
    NodeType.ERV: (1200.0, 800.0),
    NodeType.SUPPLY_UNIT: (1000.0, 600.0),
    NodeType.UMBRELLA: (600.0, 900.0),
}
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
    norm_flow_per_person_m3h: float = 60.0  # СП 60.13330 Прил. И (без естеств. проветривания = 60, с окнами = 30)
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
    silencer_catalog_id: int | None = None  # Ссылка на справочник глушителей (узел SILENCER)
    # --- Коллектор и установки (прямоугольный бокс) ---
    width_mm: float = 0.0                   # Ширина бокса / значка, мм (0 — не используется)
    height_mm: float = 0.0                  # Высота бокса / значка, мм
    unit_loss_pa: float = 0.0               # Потеря давления установки, Па
    recovery_eff_pct: float = DEFAULT_RECOVERY_EFF_PCT  # КПД рекуперации, % (только для ПВУ)
    heater_enabled: bool = False            # Нагреватель включён
    heater_type: HeaterType = HeaterType.WATER
    heater_power_kw: float = 0.0
    heater_loss_pa: float = DEFAULT_HEATER_LOSS_PA
    exhaust_system_id: int | None = None    # Вторая (вытяжная) система ПВУ
    # --- Переход диаметра и дроссель-клапан ---
    reducer_type: ReducerType = ReducerType.CENTRAL          # Тип перехода (узел REDUCER)
    reducer_flat_side: ReducerFlatSide = ReducerFlatSide.LEFT  # Сторона прямой стенки у одностороннего перехода
    damper_angle_deg: float = 0.0           # Угол открытия дроссель-клапана: 0 — открыт, 90 — закрыт
    end_elbow_90: bool = True               # Вертикальный отвод 90° на конце ветки (опуск к решётке/диффузору)
    @property
    def is_box(self) -> bool:
        """Узел рисуется прямоугольным боксом (коллектор, ПВУ, приточная установка)."""
        return self.node_type in BOX_NODE_TYPES
    @property
    def total_unit_loss_pa(self) -> float:
        """Потеря давления установки с учётом нагревателя (если он включён)."""
        loss = self.unit_loss_pa
        if self.heater_enabled:
            loss += self.heater_loss_pa
        return loss
def default_box_size_mm(node_type: NodeType) -> tuple[float, float]:
    """Размер бокса по умолчанию (ширина, высота) для типа узла; (0, 0) если не бокс."""
    return _DEFAULT_BOX_SIZE_MM.get(node_type, (0.0, 0.0))
def apply_box_defaults(node: NetworkNode, with_heater: bool = False) -> None:
    """Заполняет у нового узла-бокса размеры и значения по умолчанию."""
    w, h = default_box_size_mm(node.node_type)
    node.width_mm = w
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
@dataclass(slots=True)
class DuctSegment:
    """Straight round duct segment between two NetworkNodes."""
    id: int | None = None
    system_id: int = 0
    start_node_id: int = 0
    end_node_id: int = 0
    duct_catalog_id: int | None = None
    diameter_mm: int = 160
    length_mm: float = 1000.0
    roughness_mm: float = DEFAULT_STEEL_ROUGHNESS_MM
    flow_m3h: float = 0.0
    zeta_extra: float = 0.0  # Дополнительный КМС на участке (клапаны, сетки и т.п.)
    start_port: UnitPort | None = None  # Патрубок установки на начале участка (если там ПВУ / установка)
    end_port: UnitPort | None = None    # Патрубок установки на конце участка
@dataclass(slots=True)
class ProjectData:
    """Aggregated in-memory representation of a ventilation project."""
    meta: ProjectMeta = field(default_factory=ProjectMeta)
    underlays: list[UnderlayPlan] = field(default_factory=list)
    rooms: list[Room] = field(default_factory=list)
    systems: list[VentSystem] = field(default_factory=list)
    nodes: list[NetworkNode] = field(default_factory=list)
    segments: list[DuctSegment] = field(default_factory=list)
