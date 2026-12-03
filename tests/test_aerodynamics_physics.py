"""Hand-verified hydraulic & aerodynamic physics tests (SP 60.13330.2020 & Idelchik)."""
from __future__ import annotations

import math
from pathlib import Path

from hvac_cad.calc.aerodynamics import (
    calc_friction_factor_altshul,
    calculate_network_aerodynamics,
)
from hvac_cad.calc.local_resistance import (
    calc_cross_zeta,
    calc_reducer_zeta,
    calc_tee_zeta,
)
from hvac_cad.db import (
    CatalogRepository,
    init_catalog_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.domain.duct_kinds import FLEXIBLE_ROUGHNESS_MM
from hvac_cad.domain.enums import NodeType, ReducerType, SystemType
from hvac_cad.domain.project_models import DuctSegment, NetworkNode, VentSystem


def _make_catalog(tmp_path: Path) -> CatalogRepository:
    conn = open_connection(tmp_path / "catalog.db")
    init_catalog_schema(conn)
    seed_catalog_if_empty(conn)
    return CatalogRepository(conn)


def test_darcy_weisbach_altshul_exact_hand_calculation() -> None:
    """Verify exact velocity, Re, Altshul lambda, P_dyn and linear friction R (Pa/m) on Ø160."""
    # Ø160 mm, L = 250 m³/h, length = 10 m, galvanized k = 0.1 mm
    sys_p1 = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    nodes = [
        NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0),
        NetworkNode(
            id=2, system_id=1, node_type=NodeType.OPEN_END, x_mm=10000.0, y_mm=0.0,
            flow_m3h=250.0, end_elbow_90=False, zeta_override=0.0,
        ),
    ]
    segs = [
        DuctSegment(id=10, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=160, length_mm=10000.0, roughness_mm=0.1),
    ]
    res = calculate_network_aerodynamics(sys_p1, nodes, segs)
    sr = res.segments[0]

    area = math.pi * (0.16 ** 2) / 4.0
    v_expected = (250.0 / 3600.0) / area  # ~3.454 m/s
    re_expected = v_expected * 0.16 / 15.06e-6  # ~36695
    lam_expected = calc_friction_factor_altshul(re_expected, 0.16, 0.0001)  # ~0.02186
    pdyn_expected = 0.5 * 1.204 * (v_expected ** 2)  # ~7.182 Pa
    r_expected = (lam_expected / 0.16) * pdyn_expected  # ~0.98 Pa/m

    assert abs(sr.velocity_ms - round(v_expected, 2)) < 0.01
    assert abs(sr.friction_factor_lambda - round(lam_expected, 5)) < 1e-4
    assert abs(sr.linear_loss_pa - round(r_expected * 10.0, 2)) < 0.05

    # Flexible corrugated duct (k = 3.0 mm) must have ~1.7x higher friction factor at Re=36695
    segs[0].roughness_mm = FLEXIBLE_ROUGHNESS_MM
    res_flex = calculate_network_aerodynamics(sys_p1, nodes, segs)
    assert res_flex.segments[0].linear_loss_pa > sr.linear_loss_pa * 1.65


def test_reducer_uses_idelchik_contraction_vs_expansion_not_catalog_constant(tmp_path: Path) -> None:
    """Reducers with fitting_catalog_id set must still distinguish contraction vs expansion & Type 1 vs Type 2."""
    cat = _make_catalog(tmp_path)
    fittings = {f.id: f for f in cat.list_fittings()}
    red_fit = next(f for f in fittings.values() if f.kind == "reducer")

    sys_p1 = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    # Case 1: gentle concentric contraction Ø200 -> Ø160 (zeta ~ 0.05, NOT hardcoded 0.12)
    nodes_con = [
        NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0),
        NetworkNode(
            id=2, system_id=1, node_type=NodeType.REDUCER, x_mm=2000.0, y_mm=0.0,
            fitting_catalog_id=red_fit.id, reducer_type=ReducerType.CENTRAL,
        ),
        NetworkNode(
            id=3, system_id=1, node_type=NodeType.OPEN_END, x_mm=4000.0, y_mm=0.0,
            flow_m3h=250.0, end_elbow_90=False, zeta_override=0.0,
        ),
    ]
    segs_con = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=200, length_mm=2000.0),
        DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=160, length_mm=2000.0),
    ]
    res_con = calculate_network_aerodynamics(sys_p1, nodes_con, segs_con, fittings_by_id=fittings)
    zeta_con = res_con.segments[1].local_zeta_sum
    assert abs(zeta_con - calc_reducer_zeta(200, 160, is_eccentric=False)) < 0.002
    assert zeta_con < 0.08  # much smaller than old hardcoded 0.12!

    # Eccentric Type 2 (односторонний) must have ~25% higher resistance than concentric Type 1
    nodes_con[1].reducer_type = ReducerType.SIDE
    res_ecc = calculate_network_aerodynamics(sys_p1, nodes_con, segs_con, fittings_by_id=fittings)
    assert res_ecc.segments[1].local_zeta_sum > zeta_con * 1.2

    # Case 2: sharp diffuser expansion Ø125 -> Ø250 (n=4.0, Borda-Carnot zeta_down = 0.55*(4-1)^2 = 4.95!)
    segs_exp = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=125, length_mm=2000.0),
        DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=250, length_mm=2000.0),
    ]
    nodes_con[1].reducer_type = ReducerType.CENTRAL
    res_exp = calculate_network_aerodynamics(sys_p1, nodes_con, segs_exp, fittings_by_id=fittings)
    assert res_exp.segments[1].local_zeta_sum > 4.5


def test_inline_fan_with_outdoor_intake_in_series(tmp_path: Path) -> None:
    """Inline FAN between outdoor grille АРН-К and indoor room branches must sum suction + discharge in series."""
    cat = _make_catalog(tmp_path)
    terms = {t.id: t for t in cat.list_terminals()}
    arn_200 = next(t for t in terms.values() if "АРН-К 200" in t.model_name)
    amn_125 = next(t for t in terms.values() if "АМН-К 125" in t.model_name)

    sys_p1 = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    # [АРН-К 200 наружная] --(seg 1)--> [FAN] --(seg 2)--> [TEE] --(seg 3, seg 4)--> [РП1 120, РП2 120]
    nodes = [
        NetworkNode(
            id=1, system_id=1, node_type=NodeType.TERMINAL, x_mm=-2000.0, y_mm=0.0,
            label="Забор улицы", terminal_catalog_id=arn_200.id, flow_m3h=315.0, end_elbow_90=False,
        ),
        NetworkNode(id=2, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, label="ВК-200"),
        NetworkNode(id=3, system_id=1, node_type=NodeType.JUNCTION, x_mm=2000.0, y_mm=0.0),
        NetworkNode(
            id=4, system_id=1, node_type=NodeType.TERMINAL, x_mm=4000.0, y_mm=1000.0,
            label="РП1", room_id=10, terminal_catalog_id=amn_125.id, flow_m3h=120.0,
        ),
        NetworkNode(
            id=5, system_id=1, node_type=NodeType.TERMINAL, x_mm=4000.0, y_mm=-1000.0,
            label="РП2", room_id=11, terminal_catalog_id=amn_125.id, flow_m3h=120.0,
        ),
    ]
    segs = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=200, length_mm=2000.0),
        DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=200, length_mm=2000.0),
        DuctSegment(id=3, system_id=1, start_node_id=3, end_node_id=4, diameter_mm=125, length_mm=2236.0),
        DuctSegment(id=4, system_id=1, start_node_id=3, end_node_id=5, diameter_mm=125, length_mm=2236.0),
    ]

    res = calculate_network_aerodynamics(sys_p1, nodes, segs, terminals_by_id=terms)
    # Total flow must equal indoor demand (120 + 120 = 240 m³/h), NOT 240 + 315 = 555!
    assert res.total_flow_m3h == 240.0
    # Suction duct seg 1 must carry 240 m³/h (not 0 and not 315)
    seg1_res = next(s for s in res.segments if s.segment_id == 1)
    assert seg1_res.flow_m3h == 240.0
    assert seg1_res.total_loss_pa > 5.0
    # Only the 2 indoor branches (РП1, РП2) should be in branches, symmetric => 0% imbalance!
    assert len(res.branches) == 2
    assert all(b.imbalance_pct == 0.0 for b in res.branches)
    # Main ring loss must equal indoor branch loss + suction line loss in series
    assert abs(res.main_ring_loss_pa - (res.branches[0].total_loss_pa + seg1_res.total_loss_pa)) < 0.05


def test_terminal_neck_mismatch_and_converging_exhaust_cross(tmp_path: Path) -> None:
    """Connecting Ø125 grille to Ø200 duct scales zeta by (200/125)^4; 4-way cross uses calc_cross_zeta."""
    cat = _make_catalog(tmp_path)
    terms = {t.id: t for t in cat.list_terminals()}
    amn_125 = next(t for t in terms.values() if "АМН-К 125" in t.model_name)

    sys_p1 = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    nodes = [
        NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0),
        NetworkNode(
            id=2, system_id=1, node_type=NodeType.TERMINAL, x_mm=2000.0, y_mm=0.0,
            label="РП-без-перехода", terminal_catalog_id=amn_125.id, flow_m3h=120.0, end_elbow_90=False,
        ),
    ]
    segs = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=200, length_mm=2000.0),
    ]
    res = calculate_network_aerodynamics(sys_p1, nodes, segs, terminals_by_id=terms)
    scale = (200.0 / 125.0) ** 4  # 6.5536
    assert res.segments[0].local_zeta_sum > amn_125.default_zeta * scale
    assert any("без перехода" in w for w in res.warnings)

    # Verify converging exhaust tee with reducing straight passage (Ø160 -> Ø200) and 4-way cross
    z_tee_str = calc_tee_zeta(SystemType.EXHAUST, False, 300.0, 200.0, 200, 160, d_straight_mm=160)
    z_cross_side = calc_cross_zeta(SystemType.EXHAUST, True, 400.0, 100.0, 200.0, 200, 125, d_straight_mm=160)
    assert 0.04 <= z_tee_str <= 1.5
    assert z_cross_side >= 0.35
