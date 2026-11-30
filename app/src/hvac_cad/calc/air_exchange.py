"""Room air exchange calculation kernel according to SP 60.13330.2020."""

from __future__ import annotations

from dataclasses import dataclass

from hvac_cad.domain.calc_models import RoomAirExchangeResult
from hvac_cad.domain.enums import AirCalcMethod
from hvac_cad.domain.project_models import Room


@dataclass(slots=True)
class BuildingAirBalanceSummary:
    """Total building supply/exhaust air balance across all rooms."""

    room_results: list[RoomAirExchangeResult]
    total_supply_m3h: float
    total_exhaust_m3h: float
    imbalance_m3h: float  # supply - exhaust


def calculate_room_air_exchange(room: Room, update_room: bool = True) -> RoomAirExchangeResult:
    """Calculate required supply and exhaust airflow for a room per SP 60.13330.2020.

    Formulas (SP 60.13330.2020, Sec. 7.4 & Appendix И):
    1. Room volume:
       V = S * H  [m^3]
    2. Airflow by air exchange rate (кратность воздухообмена):
       L_sup_rate = n_sup * V  [m^3/h]
       L_exh_rate = n_exh * V  [m^3/h]
    3. Outdoor airflow by sanitary norm per occupant (Appendix И, Table И.1):
       L_people = N * L_norm  [m^3/h]
       (typically 60 m^3/h without natural ventilation, 30 m^3/h with operable windows)
    4. Resulting airflow depending on selected method:
       - BY_EXCHANGE_RATE: L_sup = L_sup_rate, L_exh = L_exh_rate
       - BY_OCCUPANTS: L_sup = L_people, L_exh = L_people
       - MAX_OF_RATE_AND_PEOPLE: L_sup = max(L_sup_rate, L_people),
                                 L_exh = max(L_exh_rate, L_people)
       - MANUAL: L_sup = manual_supply_m3h, L_exh = manual_exhaust_m3h
    """
    if room.area_m2 <= 0 or room.height_m <= 0:
        raise ValueError(f"Room '{room.number} {room.name}' must have positive area and height.")

    volume_m3 = room.area_m2 * room.height_m
    supply_by_rate = max(0.0, room.supply_rate_1h) * volume_m3
    exhaust_by_rate = max(0.0, room.exhaust_rate_1h) * volume_m3
    flow_by_people = max(0, room.occupants_count) * max(0.0, room.norm_flow_per_person_m3h)

    method = room.calc_method
    if method == AirCalcMethod.BY_EXCHANGE_RATE:
        req_supply = supply_by_rate
        req_exhaust = exhaust_by_rate
        note = (
            f"По кратности (СП 60.13330): V={volume_m3:.1f} м³; "
            f"Lп={room.supply_rate_1h:g}·{volume_m3:.1f}={supply_by_rate:.0f}, "
            f"Lв={room.exhaust_rate_1h:g}·{volume_m3:.1f}={exhaust_by_rate:.0f} м³/ч"
        )
    elif method == AirCalcMethod.BY_OCCUPANTS:
        req_supply = flow_by_people
        req_exhaust = flow_by_people
        note = (
            f"По людям (СП 60.13330 Прил. И): "
            f"L={room.occupants_count}·{room.norm_flow_per_person_m3h:g}={flow_by_people:.0f} м³/ч"
        )
    elif method == AirCalcMethod.MAX_OF_RATE_AND_PEOPLE:
        req_supply = max(supply_by_rate, flow_by_people)
        req_exhaust = max(exhaust_by_rate, flow_by_people)
        note = (
            f"Максимум (СП 60.13330): "
            f"Lп=max({supply_by_rate:.0f}, {flow_by_people:.0f})={req_supply:.0f}, "
            f"Lв=max({exhaust_by_rate:.0f}, {flow_by_people:.0f})={req_exhaust:.0f} м³/ч"
        )
    elif method == AirCalcMethod.MANUAL:
        req_supply = max(0.0, room.manual_supply_m3h)
        req_exhaust = max(0.0, room.manual_exhaust_m3h)
        note = f"Задано вручную: Lп={req_supply:.0f}, Lв={req_exhaust:.0f} м³/ч"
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
