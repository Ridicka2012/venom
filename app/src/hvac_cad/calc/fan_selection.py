"""Tabular fan selection per SP 60.13330.2020 duty point with safety margins."""

from __future__ import annotations

from hvac_cad.config import DEFAULT_FAN_FLOW_RESERVE_PCT, DEFAULT_FAN_PRESSURE_RESERVE_PCT
from hvac_cad.domain.calc_models import FanSelectionCandidate
from hvac_cad.domain.catalog_models import FanCatalogItem


def select_fans_for_network(
    fans: list[FanCatalogItem],
    network_flow_m3h: float,
    network_pressure_pa: float,
    flow_reserve_pct: float = DEFAULT_FAN_FLOW_RESERVE_PCT,
    pressure_reserve_pct: float = DEFAULT_FAN_PRESSURE_RESERVE_PCT,
    preferred_diameter_mm: int | None = None,
) -> list[FanSelectionCandidate]:
    """Select and rank fans from catalog for the required duty point (L_req, dP_req).

    Formulas (SP 60.13330.2020):
        L_req  = L_net * (1 + k_L / 100)
        dP_req = dP_net * (1 + k_P / 100)
    Candidates must cover L_req in [min_flow, max_flow] and dP_req <= max_pressure.
    """
    if network_flow_m3h <= 0 or network_pressure_pa < 0:
        return []

    req_flow = network_flow_m3h * (1.0 + max(0.0, flow_reserve_pct) / 100.0)
    req_pressure = network_pressure_pa * (1.0 + max(0.0, pressure_reserve_pct) / 100.0)

    candidates: list[tuple[float, FanSelectionCandidate]] = []
    for fan in fans:
        if not (fan.min_flow_m3h <= req_flow <= fan.max_flow_m3h):
            continue
        if req_pressure > fan.max_pressure_pa:
            continue

        flow_headroom_pct = (
            (fan.max_flow_m3h - req_flow) / req_flow * 100.0 if req_flow > 0 else 0.0
        )
        pressure_headroom_pct = (
            (fan.max_pressure_pa - req_pressure) / req_pressure * 100.0
            if req_pressure > 0
            else 100.0
        )

        # Check whether operating point is within nominal/optimal band (not below min_pressure)
        is_recommended = req_pressure >= fan.min_pressure_pa
        notes_parts: list[str] = []
        if preferred_diameter_mm is not None and fan.connection_diameter_mm == preferred_diameter_mm:
            notes_parts.append(f"Совпадает Ø{preferred_diameter_mm}")
        if not is_recommended:
            notes_parts.append("Избыточный напор (ниже P_min)")

        # Score: prefer matching diameter, closeness to nominal duty point, lower power
        diam_penalty = (
            0.0
            if (preferred_diameter_mm is None or fan.connection_diameter_mm == preferred_diameter_mm)
            else 0.35
        )
        flow_dist = abs(fan.nominal_flow_m3h - req_flow) / max(req_flow, 1.0)
        pres_dist = abs(fan.nominal_pressure_pa - req_pressure) / max(req_pressure, 50.0)
        score = diam_penalty + flow_dist + 0.8 * pres_dist + (0.0 if is_recommended else 1.0)

        candidates.append((
            score,
            FanSelectionCandidate(
                fan=fan,
                required_flow_m3h=round(req_flow, 1),
                required_pressure_pa=round(req_pressure, 1),
                flow_reserve_pct=round(flow_headroom_pct, 1),
                pressure_reserve_pct=round(pressure_headroom_pct, 1),
                is_recommended=is_recommended,
                notes="; ".join(notes_parts),
            ),
        ))

    candidates.sort(key=lambda item: (item[0], item[1].fan.power_w))
    return [c for _, c in candidates]
