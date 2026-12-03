"""Room air exchange calculation kernel per SP 60.13330.2020, SP 54.13330.2022 & SP 118.13330.2022."""

from __future__ import annotations

from dataclasses import dataclass

from hvac_cad.domain.calc_models import RoomActualAirBalance, RoomAirExchangeResult
from hvac_cad.domain.enums import (
    AirCalcMethod,
    NodeType,
    RoomType,
    SystemType,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    Room,
    VentSystem,
)


@dataclass(frozen=True, slots=True)
class RoomTypeNormPreset:
    """Normative parameters for a room category according to Russian HVAC codes."""

    room_type: RoomType
    label: str
    default_name: str
    norm_ref: str
    mode: str  # "supply_clean" | "exhaust_wet" | "balanced" | "industrial"
    default_occupants: int
    default_norm_per_person_m3h: float
    default_supply_rate_1h: float
    default_exhaust_rate_1h: float
    min_exhaust_m3h: float = 0.0
    area_supply_norm_m3h_m2: float = 0.0


ROOM_TYPE_PRESETS: dict[RoomType, RoomTypeNormPreset] = {
    RoomType.BEDROOM: RoomTypeNormPreset(
        room_type=RoomType.BEDROOM,
        label="Спальня / детская",
        default_name="Спальня",
        norm_ref="СП 54.13330 табл. 9.1, СП 60.13330 Прил. И",
        mode="supply_clean",
        default_occupants=2,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=1.0,
        default_exhaust_rate_1h=0.0,
        min_exhaust_m3h=0.0,
        area_supply_norm_m3h_m2=3.0,
    ),
    RoomType.LIVING_ROOM: RoomTypeNormPreset(
        room_type=RoomType.LIVING_ROOM,
        label="Гостиная / жилая комната",
        default_name="Гостиная",
        norm_ref="СП 54.13330 табл. 9.1, СП 60.13330 Прил. И",
        mode="supply_clean",
        default_occupants=3,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=1.0,
        default_exhaust_rate_1h=0.0,
        min_exhaust_m3h=0.0,
        area_supply_norm_m3h_m2=3.0,
    ),
    RoomType.KITCHEN_ELECTRIC: RoomTypeNormPreset(
        room_type=RoomType.KITCHEN_ELECTRIC,
        label="Кухня (электроплита)",
        default_name="Кухня",
        norm_ref="СП 54.13330 табл. 9.1 (≥60 м³/ч)",
        mode="exhaust_wet",
        default_occupants=0,
        default_norm_per_person_m3h=0.0,
        default_supply_rate_1h=0.0,
        default_exhaust_rate_1h=1.5,
        min_exhaust_m3h=60.0,
    ),
    RoomType.KITCHEN_GAS: RoomTypeNormPreset(
        room_type=RoomType.KITCHEN_GAS,
        label="Кухня (газовая плита)",
        default_name="Кухня с газ. плитой",
        norm_ref="СП 54.13330 табл. 9.1 / СП 402.1325800 (≥100 м³/ч)",
        mode="exhaust_wet",
        default_occupants=0,
        default_norm_per_person_m3h=0.0,
        default_supply_rate_1h=0.0,
        default_exhaust_rate_1h=1.5,
        min_exhaust_m3h=100.0,
    ),
    RoomType.BATHROOM: RoomTypeNormPreset(
        room_type=RoomType.BATHROOM,
        label="Ванная / туалет (разд.)",
        default_name="Ванная",
        norm_ref="СП 54.13330 табл. 9.1 (≥25 м³/ч)",
        mode="exhaust_wet",
        default_occupants=0,
        default_norm_per_person_m3h=0.0,
        default_supply_rate_1h=0.0,
        default_exhaust_rate_1h=1.5,
        min_exhaust_m3h=25.0,
    ),
    RoomType.COMBINED_BATHROOM: RoomTypeNormPreset(
        room_type=RoomType.COMBINED_BATHROOM,
        label="Санузел совм. / душевая",
        default_name="Санузел",
        norm_ref="СП 54.13330 табл. 9.1 (≥50 м³/ч)",
        mode="exhaust_wet",
        default_occupants=0,
        default_norm_per_person_m3h=0.0,
        default_supply_rate_1h=0.0,
        default_exhaust_rate_1h=2.0,
        min_exhaust_m3h=50.0,
    ),
    RoomType.CORRIDOR_STORAGE: RoomTypeNormPreset(
        room_type=RoomType.CORRIDOR_STORAGE,
        label="Коридор / гардероб / кладовая",
        default_name="Гардеробная",
        norm_ref="СП 54.13330 табл. 9.1",
        mode="exhaust_wet",
        default_occupants=0,
        default_norm_per_person_m3h=0.0,
        default_supply_rate_1h=0.0,
        default_exhaust_rate_1h=1.0,
        min_exhaust_m3h=0.0,
    ),
    RoomType.OFFICE: RoomTypeNormPreset(
        room_type=RoomType.OFFICE,
        label="Офис / рабочий кабинет",
        default_name="Офис",
        norm_ref="СП 60.13330 Прил. И / СП 118.13330",
        mode="balanced",
        default_occupants=3,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=2.0,
        default_exhaust_rate_1h=1.8,
    ),
    RoomType.MEETING_CLASSROOM: RoomTypeNormPreset(
        room_type=RoomType.MEETING_CLASSROOM,
        label="Переговорная / учебный класс",
        default_name="Переговорная",
        norm_ref="СП 118.13330 / СП 60.13330 Прил. И",
        mode="balanced",
        default_occupants=8,
        default_norm_per_person_m3h=40.0,
        default_supply_rate_1h=3.0,
        default_exhaust_rate_1h=3.0,
    ),
    RoomType.RETAIL_CAFE: RoomTypeNormPreset(
        room_type=RoomType.RETAIL_CAFE,
        label="Торговый зал / зал кафе",
        default_name="Торговый зал",
        norm_ref="СП 118.13330 / СП 60.13330 Прил. И",
        mode="balanced",
        default_occupants=10,
        default_norm_per_person_m3h=30.0,
        default_supply_rate_1h=2.5,
        default_exhaust_rate_1h=3.0,
    ),
    RoomType.PRODUCTION: RoomTypeNormPreset(
        room_type=RoomType.PRODUCTION,
        label="Производственное / цех",
        default_name="Производственный цех",
        norm_ref="СП 60.13330 п. 7.4, Прил. И (учёт V/чел)",
        mode="industrial",
        default_occupants=4,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=3.0,
        default_exhaust_rate_1h=3.0,
    ),
    RoomType.PRODUCTION_HOT: RoomTypeNormPreset(
        room_type=RoomType.PRODUCTION_HOT,
        label="Горячий цех / мастерская",
        default_name="Горячий цех",
        norm_ref="СП 60.13330 п. 7.4 (разрежение В > П)",
        mode="industrial",
        default_occupants=4,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=6.0,
        default_exhaust_rate_1h=8.0,
    ),
    RoomType.WAREHOUSE: RoomTypeNormPreset(
        room_type=RoomType.WAREHOUSE,
        label="Склад / техпомещение",
        default_name="Склад",
        norm_ref="СП 60.13330",
        mode="balanced",
        default_occupants=1,
        default_norm_per_person_m3h=30.0,
        default_supply_rate_1h=1.0,
        default_exhaust_rate_1h=1.0,
    ),
    RoomType.CUSTOM: RoomTypeNormPreset(
        room_type=RoomType.CUSTOM,
        label="Прочее (свои нормы)",
        default_name="Помещение",
        norm_ref="СП 60.13330.2020",
        mode="balanced",
        default_occupants=2,
        default_norm_per_person_m3h=60.0,
        default_supply_rate_1h=1.0,
        default_exhaust_rate_1h=1.0,
    ),
}


@dataclass(slots=True)
class BuildingAirBalanceSummary:
    """Total building supply/exhaust air balance across all rooms."""

    room_results: list[RoomAirExchangeResult]
    total_supply_m3h: float
    total_exhaust_m3h: float
    imbalance_m3h: float  # supply - exhaust


def get_room_type_preset(room_type: RoomType) -> RoomTypeNormPreset:
    """Return normative preset for the given RoomType (defaults to CUSTOM if unknown)."""
    return ROOM_TYPE_PRESETS.get(room_type, ROOM_TYPE_PRESETS[RoomType.CUSTOM])


def apply_room_type_preset(
    room: Room,
    room_type: RoomType,
    *,
    update_name_if_generic: bool = False,
) -> Room:
    """Apply normative default rates, occupant norm, and calculation method for a room type."""
    preset = get_room_type_preset(room_type)
    old_preset = get_room_type_preset(room.room_type)
    room.room_type = room_type
    room.occupants_count = preset.default_occupants
    room.norm_flow_per_person_m3h = preset.default_norm_per_person_m3h
    room.supply_rate_1h = preset.default_supply_rate_1h
    room.exhaust_rate_1h = preset.default_exhaust_rate_1h
    if room.calc_method == AirCalcMethod.MANUAL:
        room.calc_method = AirCalcMethod.MAX_OF_RATE_AND_PEOPLE
    if update_name_if_generic:
        stripped = room.name.strip()
        if (
            not stripped
            or stripped.lower().startswith("помещение")
            or stripped == old_preset.default_name
        ):
            room.name = preset.default_name
    return room


def infer_room_type_from_name(name: str) -> RoomType | None:
    """Infer RoomType from a Russian room name if unambiguous, else None."""
    low = name.strip().lower()
    if not low:
        return None
    if "кух" in low and "газ" in low:
        return RoomType.KITCHEN_GAS
    if "кух" in low or "столов" in low:
        return RoomType.KITCHEN_ELECTRIC
    if "спальн" in low or "детск" in low:
        return RoomType.BEDROOM
    if "гостин" in low or "жилая" in low or "жилое" in low:
        return RoomType.LIVING_ROOM
    if ("совм" in low and ("с/у" in low or "сануз" in low)) or "душев" in low or "постир" in low:
        return RoomType.COMBINED_BATHROOM
    if "ванн" in low or "туал" in low or "уборн" in low or "с/у" in low or "сануз" in low:
        return RoomType.BATHROOM
    if "корид" in low or "гардер" in low or "кладов" in low or "прихож" in low:
        return RoomType.CORRIDOR_STORAGE
    if ("горяч" in low and "цех" in low) or "свароч" in low or "мастерск" in low:
        return RoomType.PRODUCTION_HOT
    if "производ" in low or "цех" in low:
        return RoomType.PRODUCTION
    if "склад" in low or "техпомещ" in low or "венткамер" in low or "серверн" in low:
        return RoomType.WAREHOUSE
    if "переговор" in low or "класс" in low or "аудитор" in low or "конференц" in low:
        return RoomType.MEETING_CLASSROOM
    if "торгов" in low or "кафе" in low or "магазин" in low:
        return RoomType.RETAIL_CAFE
    if "офис" in low or "кабинет" in low:
        return RoomType.OFFICE
    return None


def calculate_room_air_exchange(room: Room, update_room: bool = True) -> RoomAirExchangeResult:
    """Calculate required supply and exhaust airflow for a room per SP 60.13330 / SP 54.13330.

    Accounts simultaneously for:
    1. Room volume V = S * H [m^3] and air-change rates n_sup, n_exh [1/h];
    2. Occupants count N and specific outdoor air norm per person (including industrial
       volume-per-worker check V/N < 20 m^3/person => >=30 m^3/h, 20..40 => >=20 m^3/h
       per SP 60.13330.2020 Sec. 7.4 & Appendix И);
    3. Room type regime:
       - Clean residential rooms (bedroom, living room): supply = max(n_sup*V, N*L_p, 3*S if S/N<20, 0.35*V);
         exhaust = 0 when n_exh == 0 (transfer to kitchen/WC), or max(n_exh*V, N*L_p) when n_exh > 0;
       - Wet / kitchen / local-exhaust rooms (electric/gas kitchen, bathroom, combined WC, storage):
         exhaust = max(min_fixture_exhaust, n_exh*V, N*L_p); supply = 0 when n_sup == 0 (transfer air);
       - Balanced public/office & industrial rooms: independent channel evaluation per n_sup / n_exh.
    """
    if room.area_m2 <= 0 or room.height_m <= 0:
        raise ValueError(f"Room '{room.number} {room.name}' must have positive area and height.")

    preset = get_room_type_preset(room.room_type)
    volume_m3 = room.area_m2 * room.height_m
    n_sup = max(0.0, room.supply_rate_1h)
    n_exh = max(0.0, room.exhaust_rate_1h)
    supply_by_rate = n_sup * volume_m3
    exhaust_by_rate = n_exh * volume_m3

    occupants = max(0, room.occupants_count)
    eff_norm_per_person = max(0.0, room.norm_flow_per_person_m3h)
    vol_per_person_note = ""
    if preset.mode == "industrial" and occupants > 0:
        vol_per_person = volume_m3 / occupants
        sp_min_person = 30.0 if vol_per_person < 20.0 else (20.0 if vol_per_person <= 40.0 else 0.0)
        if sp_min_person > eff_norm_per_person:
            eff_norm_per_person = sp_min_person
            vol_per_person_note = (
                f", V/N={vol_per_person:.1f} м³/чел → норма ≥{sp_min_person:.0f} м³/ч·чел"
            )
        else:
            vol_per_person_note = f", V/N={vol_per_person:.1f} м³/чел"

    flow_by_people = occupants * eff_norm_per_person

    supply_by_area = 0.0
    if preset.area_supply_norm_m3h_m2 > 0:
        if occupants == 0 or (room.area_m2 / occupants) < 20.0:
            supply_by_area = max(preset.area_supply_norm_m3h_m2 * room.area_m2, 0.35 * volume_m3)
        else:
            supply_by_area = 0.35 * volume_m3

    min_fixture_exhaust = preset.min_exhaust_m3h
    method = room.calc_method

    if method == AirCalcMethod.BY_EXCHANGE_RATE:
        req_supply = supply_by_rate
        req_exhaust = (
            max(min_fixture_exhaust, exhaust_by_rate)
            if (n_exh > 0 or min_fixture_exhaust > 0)
            else 0.0
        )
        note = (
            f"{preset.label} ({preset.norm_ref}) — по кратности: V={volume_m3:.1f} м³; "
            f"Lп={n_sup:g}·{volume_m3:.1f}={req_supply:.0f}, "
            f"Lв={req_exhaust:.0f} м³/ч"
        )
    elif method == AirCalcMethod.BY_OCCUPANTS:
        if preset.mode == "exhaust_wet":
            req_supply = 0.0
            req_exhaust = max(min_fixture_exhaust, flow_by_people)
        elif preset.mode == "supply_clean":
            req_supply = max(flow_by_people, supply_by_area)
            req_exhaust = flow_by_people if n_exh > 0 else 0.0
        else:
            req_supply = flow_by_people
            req_exhaust = flow_by_people
        note = (
            f"{preset.label} ({preset.norm_ref}) — по людям: "
            f"N={occupants}·{eff_norm_per_person:g}={flow_by_people:.0f}{vol_per_person_note}; "
            f"Lп={req_supply:.0f}, Lв={req_exhaust:.0f} м³/ч"
        )
    elif method == AirCalcMethod.MAX_OF_RATE_AND_PEOPLE:
        if preset.mode == "supply_clean":
            req_supply = max(supply_by_rate, flow_by_people, supply_by_area)
            req_exhaust = max(exhaust_by_rate, flow_by_people) if n_exh > 0 else 0.0
            exh_desc = (
                f"max({exhaust_by_rate:.0f}, {flow_by_people:.0f})={req_exhaust:.0f}"
                if n_exh > 0
                else "0 (переток в кухню/с/у)"
            )
            note = (
                f"{preset.label} ({preset.norm_ref}): V={volume_m3:.1f} м³; "
                f"Lп=max(кр:{supply_by_rate:.0f}, люд:{flow_by_people:.0f}, S:{supply_by_area:.0f})={req_supply:.0f}, "
                f"Lв={exh_desc} м³/ч"
            )
        elif preset.mode == "exhaust_wet":
            req_supply = supply_by_rate if n_sup > 0 else 0.0
            req_exhaust = max(min_fixture_exhaust, exhaust_by_rate, flow_by_people)
            sup_desc = f"{req_supply:.0f}" if n_sup > 0 else "0 (переток)"
            note = (
                f"{preset.label} ({preset.norm_ref}): V={volume_m3:.1f} м³; "
                f"Lп={sup_desc}, "
                f"Lв=max(мин:{min_fixture_exhaust:.0f}, кр:{exhaust_by_rate:.0f}, люд:{flow_by_people:.0f})={req_exhaust:.0f} м³/ч"
            )
        else:
            both_zero = n_sup <= 0.0 and n_exh <= 0.0
            req_supply = max(supply_by_rate, flow_by_people) if (n_sup > 0.0 or both_zero) else 0.0
            req_exhaust = max(exhaust_by_rate, flow_by_people) if (n_exh > 0.0 or both_zero) else 0.0
            note = (
                f"{preset.label} ({preset.norm_ref}): V={volume_m3:.1f} м³{vol_per_person_note}; "
                f"Lп={req_supply:.0f} (кр:{supply_by_rate:.0f}, люд:{flow_by_people:.0f}), "
                f"Lв={req_exhaust:.0f} (кр:{exhaust_by_rate:.0f}, люд:{flow_by_people:.0f}) м³/ч"
            )
    elif method == AirCalcMethod.MANUAL:
        req_supply = max(0.0, room.manual_supply_m3h)
        req_exhaust = max(0.0, room.manual_exhaust_m3h)
        note = f"{preset.label} — задано вручную: Lп={req_supply:.0f}, Lв={req_exhaust:.0f} м³/ч"
    else:
        raise ValueError(f"Unsupported air calculation method: {method}")

    req_supply = round(req_supply, 1)
    req_exhaust = round(req_exhaust, 1)

    if update_room:
        room.calc_supply_m3h = req_supply
        room.calc_exhaust_m3h = req_exhaust

    return RoomAirExchangeResult(
        room_id=room.id or 0,
        room_number=room.number,
        room_name=room.name,
        volume_m3=round(volume_m3, 2),
        supply_by_rate_m3h=round(supply_by_rate, 1),
        exhaust_by_rate_m3h=round(exhaust_by_rate, 1),
        flow_by_people_m3h=round(flow_by_people, 1),
        required_supply_m3h=req_supply,
        required_exhaust_m3h=req_exhaust,
        formula_note=note,
        room_type_label=preset.label,
        supply_by_area_m3h=round(supply_by_area, 1),
        min_fixture_exhaust_m3h=round(min_fixture_exhaust, 1),
    )


def calculate_building_air_balance(
    rooms: list[Room],
    update_rooms: bool = True,
) -> BuildingAirBalanceSummary:
    """Compute air exchange for all rooms and total supply/exhaust balance."""
    results = [calculate_room_air_exchange(r, update_room=update_rooms) for r in rooms]
    total_supply = round(sum(r.required_supply_m3h for r in results), 1)
    total_exhaust = round(sum(r.required_exhaust_m3h for r in results), 1)
    return BuildingAirBalanceSummary(
        room_results=results,
        total_supply_m3h=total_supply,
        total_exhaust_m3h=total_exhaust,
        imbalance_m3h=round(total_supply - total_exhaust, 1),
    )


@dataclass(slots=True)
class ProjectRoomCoverageSummary:
    """Full comparison of normative room requirements vs. actual network terminal supply/exhaust."""

    room_balances: list[RoomActualAirBalance]
    total_required_supply_m3h: float
    total_actual_supply_m3h: float
    total_required_exhaust_m3h: float
    total_actual_exhaust_m3h: float
    unassigned_node_ids: list[int]
    warnings: list[str]


def _collect_outdoor_node_ids(
    nodes: list[NetworkNode],
    segments: list[DuctSegment],
) -> set[int]:
    """Identify nodes belonging to outdoor INTAKE / DISCHARGE ducts of ERV / SUPPLY_UNIT."""
    unit_ids = {
        n.id
        for n in nodes
        if n.id is not None and n.node_type in (NodeType.ERV, NodeType.SUPPLY_UNIT)
    }
    if not unit_ids:
        return set()

    adj: dict[int, list[int]] = {}
    seed_outdoor: set[int] = set()
    outdoor_ports = (UnitPort.INTAKE, UnitPort.DISCHARGE)

    for seg in segments:
        u, v = seg.start_node_id, seg.end_node_id
        adj.setdefault(u, []).append(v)
        adj.setdefault(v, []).append(u)
        if u in unit_ids and seg.start_port in outdoor_ports and v not in unit_ids:
            seed_outdoor.add(v)
        if v in unit_ids and seg.end_port in outdoor_ports and u not in unit_ids:
            seed_outdoor.add(u)

    visited = set(seed_outdoor)
    stack = list(seed_outdoor)
    while stack:
        cur = stack.pop()
        for nb in adj.get(cur, []):
            if nb in unit_ids or nb in visited:
                continue
            visited.add(nb)
            stack.append(nb)
    return visited


def find_indoor_demand_nodes(
    project: ProjectData,
) -> dict[int, tuple[NetworkNode, VentSystem, float]]:
    """Return {node_id: (node, system, effective_flow_m3h)} for all indoor room air points.

    Includes:
    - NodeType.TERMINAL (diffusers, supply grilles, exhaust grilles)
    - NodeType.UMBRELLA (local exhaust hoods)
    - Indoor leaf branch-end NodeType.OPEN_END (excluding equipment roots and outdoor intake/discharge stubs)
    """
    systems_by_id = {s.id: s for s in project.systems if s.id is not None}
    outdoor_ids = _collect_outdoor_node_ids(project.nodes, project.segments)

    root_ids: set[int] = set()
    for n in project.nodes:
        if n.id is None:
            continue
        if n.node_type in (NodeType.FAN, NodeType.SUPPLY_UNIT, NodeType.ERV, NodeType.COLLECTOR):
            root_ids.add(n.id)

    inc_by_node: dict[int, list[DuctSegment]] = {}
    for seg in project.segments:
        inc_by_node.setdefault(seg.start_node_id, []).append(seg)
        inc_by_node.setdefault(seg.end_node_id, []).append(seg)

    # Fallback root if a system has no explicit fan/unit yet (single open end with >0 ducts is root if >1 ends)
    for sys_id in systems_by_id:
        sys_nodes = [n for n in project.nodes if n.system_id == sys_id and n.id is not None]
        if not any(n.id in root_ids for n in sys_nodes):
            # First OPEN_END with flow_m3h == 0 and connected segments can act as source root
            open_ends = [
                n
                for n in sys_nodes
                if n.node_type == NodeType.OPEN_END
                and n.room_id is None
                and n.flow_m3h <= 0.0
                and len(inc_by_node.get(n.id, [])) == 1
            ]
            if len(open_ends) >= 2:
                root_ids.add(open_ends[0].id)  # type: ignore[arg-type]

    result: dict[int, tuple[NetworkNode, VentSystem, float]] = {}
    for n in project.nodes:
        if n.id is None or n.id in root_ids or n.id in outdoor_ids:
            continue
        sys_obj = systems_by_id.get(n.system_id)
        if sys_obj is None:
            continue
        inc = inc_by_node.get(n.id, [])
        is_terminal_or_hood = n.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA)
        is_branch_open_end = (
            n.node_type == NodeType.OPEN_END
            and len(inc) <= 1
            and (len(inc) == 1 or n.room_id is not None or n.flow_m3h > 0.0)
        )
        if not (is_terminal_or_hood or is_branch_open_end):
            continue
        eff_flow = (
            float(n.flow_m3h)
            if n.flow_m3h > 0.0
            else max((float(s.flow_m3h) for s in inc), default=0.0)
        )
        result[n.id] = (n, sys_obj, round(eff_flow, 1))
    return result


def calculate_project_room_coverage(
    project: ProjectData,
    update_rooms: bool = True,
) -> ProjectRoomCoverageSummary:
    """Compare each room's SP 60.13330 required airflow against actual assigned network terminals."""
    demand_nodes = find_indoor_demand_nodes(project)
    rooms_by_id = {r.id: r for r in project.rooms if r.id is not None}

    sup_by_room: dict[int, list[tuple[NetworkNode, VentSystem, float]]] = {}
    exh_by_room: dict[int, list[tuple[NetworkNode, VentSystem, float]]] = {}
    unassigned_ids: list[int] = []
    warnings: list[str] = []

    for nid, (node, sys_obj, eff_flow) in demand_nodes.items():
        if node.room_id is None or node.room_id not in rooms_by_id:
            if eff_flow > 0.0 or node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
                unassigned_ids.append(nid)
                lbl = node.label or f"#{nid}"
                warnings.append(
                    f"Точка сети «{lbl}» ({sys_obj.code}, {eff_flow:.0f} м³/ч) не привязана к помещению "
                    f"(выберите помещение в «Свойствах элемента»)."
                )
            continue
        if sys_obj.system_type == SystemType.SUPPLY:
            sup_by_room.setdefault(node.room_id, []).append((node, sys_obj, eff_flow))
        else:
            exh_by_room.setdefault(node.room_id, []).append((node, sys_obj, eff_flow))

    balances: list[RoomActualAirBalance] = []
    for room in project.rooms:
        norm_res = calculate_room_air_exchange(room, update_room=update_rooms)
        rid = room.id if room.id is not None else -1
        sup_entries = sup_by_room.get(rid, [])
        exh_entries = exh_by_room.get(rid, [])

        act_sup = round(sum(f for _, _, f in sup_entries), 1)
        act_exh = round(sum(f for _, _, f in exh_entries), 1)
        req_sup = norm_res.required_supply_m3h
        req_exh = norm_res.required_exhaust_m3h
        sup_diff = round(act_sup - req_sup, 1)
        exh_diff = round(act_exh - req_exh, 1)

        sup_details = ", ".join(
            f"{sys_o.code}:{n.label or f'#{n.id}'} ({fl:.0f})" for n, sys_o, fl in sup_entries
        )
        exh_details = ", ".join(
            f"{sys_o.code}:{n.label or f'#{n.id}'} ({fl:.0f})" for n, sys_o, fl in exh_entries
        )

        tol_minus_sup = max(5.0, 0.05 * req_sup)
        tol_minus_exh = max(5.0, 0.05 * req_exh)
        tol_plus_sup = max(15.0, 0.20 * req_sup) if req_sup > 0 else 5.0
        tol_plus_exh = max(15.0, 0.20 * req_exh) if req_exh > 0 else 5.0

        missing_sup = req_sup > 0.0 and len(sup_entries) == 0
        missing_exh = req_exh > 0.0 and len(exh_entries) == 0
        deficit_sup = (not missing_sup) and req_sup > 0.0 and sup_diff < -tol_minus_sup
        deficit_exh = (not missing_exh) and req_exh > 0.0 and exh_diff < -tol_minus_exh
        excess_sup = sup_diff > tol_plus_sup
        excess_exh = exh_diff > tol_plus_exh

        issues: list[str] = []
        if missing_sup and missing_exh:
            status = "unassigned"
            issues.append("Нет точек П и В")
        elif missing_sup:
            status = "unassigned"
            issues.append(f"Нет точек П (-{req_sup:.0f} м³/ч)")
        elif missing_exh:
            status = "unassigned"
            issues.append(f"Нет точек В (-{req_exh:.0f} м³/ч)")
        else:
            status = "ok"

        if deficit_sup:
            status = "deficit"
            issues.append(f"Дефицит П {sup_diff:+.0f} м³/ч")
        if deficit_exh:
            status = "deficit"
            issues.append(f"Дефицит В {exh_diff:+.0f} м³/ч")

        if status == "ok" and (excess_sup or excess_exh):
            status = "excess"
            if req_sup == 0.0 and act_sup > 5.0:
                issues.append(f"Приток в выт. зону +{act_sup:.0f} м³/ч")
            elif excess_sup:
                issues.append(f"Избыток П {sup_diff:+.0f} м³/ч")
            if req_exh == 0.0 and act_exh > 5.0:
                issues.append(f"Вытяжка при норме 0 (+{act_exh:.0f} м³/ч)")
            elif excess_exh:
                issues.append(f"Избыток В {exh_diff:+.0f} м³/ч")

        if issues:
            status_text = "; ".join(issues)
            warnings.append(
                f"Пом. {room.number} «{room.name}»: {status_text} "
                f"(норма П/В = {req_sup:.0f}/{req_exh:.0f}, факт = {act_sup:.0f}/{act_exh:.0f} м³/ч)."
            )
        elif req_sup == 0.0 and req_exh == 0.0 and act_sup == 0.0 and act_exh == 0.0:
            status_text = "Не требуется"
        else:
            status_text = "Норма выполнена"

        balances.append(
            RoomActualAirBalance(
                room_id=rid,
                room_number=room.number,
                room_name=room.name,
                room_type_label=norm_res.room_type_label,
                volume_m3=norm_res.volume_m3,
                required_supply_m3h=req_sup,
                actual_supply_m3h=act_sup,
                supply_diff_m3h=sup_diff,
                required_exhaust_m3h=req_exh,
                actual_exhaust_m3h=act_exh,
                exhaust_diff_m3h=exh_diff,
                supply_nodes_count=len(sup_entries),
                exhaust_nodes_count=len(exh_entries),
                supply_details=sup_details,
                exhaust_details=exh_details,
                status=status,
                status_text=status_text,
                formula_note=norm_res.formula_note,
            )
        )

    return ProjectRoomCoverageSummary(
        room_balances=balances,
        total_required_supply_m3h=round(sum(b.required_supply_m3h for b in balances), 1),
        total_actual_supply_m3h=round(sum(b.actual_supply_m3h for b in balances), 1),
        total_required_exhaust_m3h=round(sum(b.required_exhaust_m3h for b in balances), 1),
        total_actual_exhaust_m3h=round(sum(b.actual_exhaust_m3h for b in balances), 1),
        unassigned_node_ids=unassigned_ids,
        warnings=warnings,
    )


def distribute_room_norm_flows_to_nodes(project: ProjectData) -> list[NetworkNode]:
    """Evenly distribute each room's required supply/exhaust airflow across its assigned network nodes."""
    calculate_building_air_balance(project.rooms, update_rooms=True)
    demand_nodes = find_indoor_demand_nodes(project)

    grouped: dict[tuple[int, SystemType], list[NetworkNode]] = {}
    for node, sys_obj, _eff in demand_nodes.values():
        if node.room_id is not None:
            grouped.setdefault((node.room_id, sys_obj.system_type), []).append(node)

    updated: list[NetworkNode] = []
    for room in project.rooms:
        if room.id is None:
            continue
        for sys_type, req_total in (
            (SystemType.SUPPLY, room.calc_supply_m3h),
            (SystemType.EXHAUST, room.calc_exhaust_m3h),
        ):
            target_nodes = grouped.get((room.id, sys_type), [])
            if not target_nodes:
                continue
            count = len(target_nodes)
            if req_total <= 0.0:
                for n in target_nodes:
                    if abs(n.flow_m3h) > 1e-6:
                        n.flow_m3h = 0.0
                        updated.append(n)
                continue
            per_node = round(req_total / count, 1)
            for idx, n in enumerate(target_nodes):
                val = (
                    round(req_total - per_node * (count - 1), 1)
                    if idx == count - 1
                    else per_node
                )
                n.flow_m3h = max(0.0, val)
                updated.append(n)
    return updated
