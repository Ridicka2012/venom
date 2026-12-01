"""Engineering calculation result DTOs (used in Step 2+)."""

from __future__ import annotations

from dataclasses import dataclass, field

from hvac_cad.domain.catalog_models import FanCatalogItem


@dataclass(slots=True)
class RoomAirExchangeResult:
    room_id: int
    room_number: str
    room_name: str
    volume_m3: float
    supply_by_rate_m3h: float
    exhaust_by_rate_m3h: float
    flow_by_people_m3h: float
    required_supply_m3h: float
    required_exhaust_m3h: float
    formula_note: str = ""
    room_type_label: str = ""
    supply_by_area_m3h: float = 0.0
    min_fixture_exhaust_m3h: float = 0.0


@dataclass(slots=True)
class RoomActualAirBalance:
    """Comparison of normative SP 60.13330 room air exchange vs. actual network terminal flows."""

    room_id: int
    room_number: str
    room_name: str
    room_type_label: str
    volume_m3: float
    required_supply_m3h: float
    actual_supply_m3h: float
    supply_diff_m3h: float
    required_exhaust_m3h: float
    actual_exhaust_m3h: float
    exhaust_diff_m3h: float
    supply_nodes_count: int = 0
    exhaust_nodes_count: int = 0
    supply_details: str = ""
    exhaust_details: str = ""
    status: str = "ok"  # "ok" | "deficit" | "excess" | "unassigned"
    status_text: str = "Норма выполнена"
    formula_note: str = ""


@dataclass(slots=True)
class SegmentAeroResult:
    segment_id: int
    start_node_id: int
    end_node_id: int
    diameter_mm: int
    length_m: float
    flow_m3h: float
    velocity_ms: float
    reynolds: float
    friction_factor_lambda: float
    dynamic_pressure_pa: float
    linear_loss_pa_per_m: float
    linear_loss_pa: float
    local_zeta_sum: float
    local_loss_pa: float
    total_loss_pa: float


@dataclass(slots=True)
class BranchAeroResult:
    branch_id: int
    terminal_node_id: int
    terminal_label: str
    segment_ids: list[int] = field(default_factory=list)
    total_loss_pa: float = 0.0
    is_main_ring: bool = False
    imbalance_pct: float = 0.0


@dataclass(slots=True)
class NetworkAeroResult:
    system_id: int
    system_code: str
    total_flow_m3h: float
    main_ring_loss_pa: float
    max_velocity_ms: float
    segments: list[SegmentAeroResult] = field(default_factory=list)
    branches: list[BranchAeroResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


@dataclass(slots=True)
class FanSelectionCandidate:
    fan: FanCatalogItem
    required_flow_m3h: float
    required_pressure_pa: float
    flow_reserve_pct: float
    pressure_reserve_pct: float
    is_recommended: bool = True
    notes: str = ""
