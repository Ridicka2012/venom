"""Local resistance coefficient (zeta / КМС) calculation for round duct fittings.

References:
- SP 60.13330.2020 (Sec. 7.11)
- Idelchik I.E., Handbook of Hydraulic Resistance (Справочник по гидравлическим сопротивлениям)
"""

from __future__ import annotations

import math

from hvac_cad.domain.enums import SystemType


def _interpolate_piecewise(x: float, points: list[tuple[float, float]]) -> float:
    """Linear piecewise interpolation with clamping at boundaries."""
    if x <= points[0][0]:
        return points[0][1]
    if x >= points[-1][0]:
        return points[-1][1]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        if x0 <= x <= x1:
            t = (x - x0) / (x1 - x0)
            return y0 + t * (y1 - y0)
    return points[-1][1]


def calc_elbow_zeta(angle_deg: float = 90.0, radius_ratio: float = 1.0) -> float:
    """Calculate local resistance coefficient zeta for a smooth/stamped round elbow.

    Based on Idelchik (Diagram 6-1):
        zeta = k_angle * zeta_90(R/D)
    where:
        zeta_90(R/D) is interpolated from standard values:
            R/D = 0.5 -> 0.90, 0.75 -> 0.38, 1.0 -> 0.24, 1.5 -> 0.17, 2.0 -> 0.14
        k_angle: 0 deg -> 0.0, 30 deg -> 0.45, 45 deg -> 0.625, 60 deg -> 0.78, 90 deg -> 1.0
    """
    angle = abs(angle_deg)
    if angle < 1.0:
        return 0.0

    # Base zeta for 90-degree round elbow vs R/D
    zeta_90_curve = [
        (0.50, 0.90),
        (0.75, 0.38),
        (1.00, 0.24),
        (1.50, 0.17),
        (2.00, 0.14),
    ]
    zeta_90 = _interpolate_piecewise(radius_ratio, zeta_90_curve)

    # Angle correction factor A1 (Idelchik Diagram 6-1)
    angle_curve = [
        (0.0, 0.0),
        (15.0, 0.24),
        (30.0, 0.45),
        (45.0, 0.625),
        (60.0, 0.78),
        (90.0, 1.00),
        (135.0, 1.25),
        (180.0, 1.40),
    ]
    k_angle = _interpolate_piecewise(angle, angle_curve)
    return round(zeta_90 * k_angle, 4)


def calc_damper_zeta(angle_deg: float = 0.0) -> float:
    """Calculate local resistance coefficient zeta for a round butterfly damper (РВК / ДКК).

    angle_deg: 0° = fully open (blade parallel to duct axis), 90° = closed.
    Based on Idelchik (Diagram 9-16, circular throttle valve in round pipe).
    """
    a = max(0.0, min(90.0, float(angle_deg)))
    damper_curve = [
        (0.0, 0.20),
        (10.0, 0.52),
        (20.0, 1.54),
        (30.0, 4.50),
        (40.0, 11.00),
        (50.0, 29.00),
        (60.0, 108.00),
        (70.0, 530.00),
        (80.0, 2000.00),
        (90.0, 5000.00),
    ]
    return round(_interpolate_piecewise(a, damper_curve), 4)


def calc_reducer_zeta(
    upstream_diameter_mm: int,
    downstream_diameter_mm: int,
    taper_angle_deg: float = 30.0,
) -> float:
    """Calculate local resistance coefficient zeta for a concentric round transition,
    referenced to the DOWNSTREAM segment dynamic pressure.

    Cases along airflow direction:
    1. Contraction / Конфузор (d_up > d_down, m = (d_down / d_up)^2 < 1):
       Referenced to smaller (downstream) section v_down:
           zeta = k_taper * (1 - m)^1.5
       For standard 30-deg concentric reducer, zeta ~ 0.04..0.12.
    2. Expansion / Диффузор (d_up < d_down, n = (d_down / d_up)^2 > 1):
       Borda-Carnot loss referenced to upstream is k_diff * (1 - 1/n)^2.
       Converted to downstream dynamic pressure (v_down = v_up / n):
           zeta_down = k_diff * (n - 1)^2
    """
    if upstream_diameter_mm <= 0 or downstream_diameter_mm <= 0:
        raise ValueError("Duct diameters must be positive.")
    if upstream_diameter_mm == downstream_diameter_mm:
        return 0.0

    if upstream_diameter_mm > downstream_diameter_mm:
        # Contraction (конфузор)
        m = (downstream_diameter_mm / upstream_diameter_mm) ** 2
        # Softness factor for taper angle (15-45 deg)
        k_taper = 0.16 if taper_angle_deg <= 30.0 else 0.25
        zeta = k_taper * ((1.0 - m) ** 1.2)
        return round(max(0.02, zeta), 4)

    # Expansion (диффузор): d_up < d_down
    n = (downstream_diameter_mm / upstream_diameter_mm) ** 2
    # Diffuser shock factor (~0.55 for ~30 deg cone per Idelchik)
    k_diff = 0.55 if taper_angle_deg <= 30.0 else 0.85
    zeta_down = k_diff * ((n - 1.0) ** 2)
    return round(max(0.05, zeta_down), 4)


def calc_tee_zeta(
    system_type: SystemType,
    is_branch: bool,
    flow_common_m3h: float,
    flow_child_m3h: float,
    d_common_mm: int,
    d_child_mm: int,
) -> float:
    """Calculate local resistance coefficient zeta for a 90-degree round tee,
    referenced to the CHILD (downstream in tree traversal) duct dynamic pressure.

    Based on Idelchik (Diagrams 7-1..7-10) for:
    - SUPPLY (dividing flow / разделение потока):
      * Straight-through: zeta_common = 0.4 * (1 - v_child / v_common)^2
      * 90-deg branch:    zeta_common = 1.0 + (v_child / v_common)^2 - 0.6 * (v_child / v_common)
    - EXHAUST (converging flow / слияние потоков):
      * Straight-through: zeta_common = 1.55 * q - q^2  (where q = L_branch / L_common)
      * 90-deg branch:    zeta_common = 1.0 + (q / f)^2 - 2 * (1 - q)^2
    Converted to child segment velocity:
      zeta_child = zeta_common * (v_common / v_child)^2
    """
    if flow_common_m3h <= 0 or flow_child_m3h <= 0:
        return 0.65 if is_branch else 0.15
    if d_common_mm <= 0 or d_child_mm <= 0:
        raise ValueError("Tee diameters must be positive.")

    area_common = math.pi * (d_common_mm / 1000.0) ** 2 / 4.0
    area_child = math.pi * (d_child_mm / 1000.0) ** 2 / 4.0
    v_common = (flow_common_m3h / 3600.0) / area_common
    v_child = (flow_child_m3h / 3600.0) / area_child

    if v_child <= 1e-6:
        return 0.65 if is_branch else 0.15

    v_ratio = v_child / v_common
    q_ratio = min(1.0, max(0.0, flow_child_m3h / flow_common_m3h))
    f_ratio = area_child / area_common

    if system_type == SystemType.SUPPLY:
        # Dividing flow (приточный тройник)
        if not is_branch:
            zeta_common = 0.4 * ((1.0 - v_ratio) ** 2)
            zeta_child = zeta_common * ((v_common / v_child) ** 2)
            return round(min(2.0, max(0.05, zeta_child)), 4)
        zeta_common = 1.0 + (v_ratio ** 2) - 0.6 * v_ratio
        zeta_child = zeta_common * ((v_common / v_child) ** 2)
        return round(min(8.0, max(0.35, zeta_child)), 4)

    # EXHAUST: converging flow (вытяжной тройник)
    if not is_branch:
        q_branch = 1.0 - q_ratio
        zeta_common = max(0.0, 1.55 * q_branch - (q_branch ** 2))
        zeta_child = zeta_common * ((v_common / v_child) ** 2)
        return round(min(2.5, max(0.05, zeta_child)), 4)

    zeta_common = 1.0 + ((q_ratio / f_ratio) ** 2) - 2.0 * ((1.0 - q_ratio) ** 2)
    zeta_child = zeta_common * ((v_common / v_child) ** 2)
    return round(min(8.0, max(0.30, zeta_child)), 4)
