"""Aerodynamic calculation kernel for branched round duct networks (SP 60.13330.2020)."""
from __future__ import annotations

import math
from collections import deque

from hvac_cad.calc.local_resistance import (
    calc_cross_zeta,
    calc_damper_zeta,
    calc_elbow_zeta,
    calc_reducer_zeta,
    calc_tee_zeta,
)
from hvac_cad.config import (
    AIR_DENSITY_KG_M3,
    AIR_KINEMATIC_VISCOSITY_M2_S,
    DEFAULT_BRANCH_IMBALANCE_LIMIT_PCT,
    DEFAULT_ELBOW_RADIUS_RATIO,
    DEFAULT_STEEL_ROUGHNESS_MM,
)
from hvac_cad.domain.calc_models import (
    BranchAeroResult,
    NetworkAeroResult,
    SegmentAeroResult,
)
from hvac_cad.domain.catalog_models import (
    FittingCatalogItem,
    SilencerCatalogItem,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import (
    UNIT_NODE_TYPES,
    NodeType,
    ReducerType,
    SystemType,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DEFAULT_COLLECTOR_ZETA,
    DEFAULT_UMBRELLA_ZETA,
    DISCHARGE_CAP_TITLES,
    DISCHARGE_CAP_ZETA,
    DuctSegment,
    NetworkNode,
    VentSystem,
)

# КМС глушителя, если его нет в справочнике и не задан вручную
DEFAULT_SILENCER_ZETA = 0.45

# Патрубки установки, к которым воздуховоды в расчёте не подключаются
_OPEN_PORTS = (UnitPort.INTAKE, UnitPort.DISCHARGE)


def calc_friction_factor_altshul(
    reynolds: float,
    diameter_m: float,
    roughness_m: float,
) -> float:
    """Calculate Darcy-Weisbach friction factor lambda per Altshul formula (SP 60.13330 practice).

    - Laminar (Re < 2320): lambda = 64 / Re
    - Transitional / Turbulent (Re >= 2320):
        lambda = 0.11 * (k / D + 68 / Re)^0.25
    """
    if reynolds <= 0.0 or diameter_m <= 0.0:
        return 0.0
    if reynolds < 2320.0:
        return 64.0 / max(reynolds, 1.0)
    rel_roughness = max(0.0, roughness_m) / diameter_m
    return 0.11 * ((rel_roughness + 68.0 / reynolds) ** 0.25)


def silencer_half_length_mm(
    node: NetworkNode | None,
    silencers_by_id: dict[int, SilencerCatalogItem] | None,
) -> float:
    """Половина строительной длины глушителя (0 для остальных узлов)."""
    if node is None or node.node_type != NodeType.SILENCER:
        return 0.0
    if not silencers_by_id or node.silencer_catalog_id is None:
        return 0.0
    sil = silencers_by_id.get(node.silencer_catalog_id)
    return sil.length_mm / 2.0 if sil is not None else 0.0


def effective_segment_length_mm(
    seg: DuctSegment,
    nodes_by_id: dict[int, NetworkNode],
    silencers_by_id: dict[int, SilencerCatalogItem] | None,
) -> float:
    """Длина трубы без зон глушителей на её концах (в базе длина идёт от центра глушителя)."""
    trim = silencer_half_length_mm(nodes_by_id.get(seg.start_node_id), silencers_by_id)
    trim += silencer_half_length_mm(nodes_by_id.get(seg.end_node_id), silencers_by_id)
    return max(0.0, float(seg.length_mm) - trim)


def unit_loss_for_system_pa(unit: NetworkNode, system: VentSystem) -> float:
    """Потеря давления установки для данной системы, Па.

    Нагреватель стоит на приточном потоке, поэтому в вытяжной системе ПВУ
    его потеря не прибавляется.
    """
    loss = max(0.0, unit.unit_loss_pa)
    if unit.heater_enabled and system.system_type == SystemType.SUPPLY:
        loss += max(0.0, unit.heater_loss_pa)
    return loss


def _unit_title(unit: NetworkNode) -> str:
    base = "ПВУ" if unit.node_type == NodeType.ERV else "Приточная установка"
    return f"{base} '{unit.label}'" if unit.label else base


def _node_direction_vector(n1: NetworkNode, n2: NetworkNode) -> tuple[float, float]:
    dx = n2.x_mm - n1.x_mm
    dy = n2.y_mm - n1.y_mm
    norm = math.hypot(dx, dy)
    if norm <= 1e-6:
        return (1.0, 0.0)
    return (dx / norm, dy / norm)


def _angle_between_vectors_deg(v1: tuple[float, float], v2: tuple[float, float]) -> float:
    dot = max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1]))
    return math.degrees(math.acos(dot))


def _collect_subtree_nodes(
    start_id: int,
    children_segs: dict[int, list[tuple[int, DuctSegment]]],
) -> list[int]:
    out: list[int] = []
    q: deque[int] = deque([start_id])
    while q:
        cur = q.popleft()
        out.append(cur)
        for ch_id, _ in children_segs.get(cur, []):
            q.append(ch_id)
    return out


def _is_outdoor_series_chain(
    start_id: int,
    sys_nodes: dict[int, NetworkNode],
    children_segs: dict[int, list[tuple[int, DuctSegment]]],
    terminals_by_id: dict[int, TerminalCatalogItem],
) -> bool:
    """Check if a root branch of an inline FAN is an unbranched outdoor intake/discharge line."""
    cur = start_id
    while True:
        node = sys_nodes[cur]
        kids = children_segs.get(cur, [])
        if len(kids) > 1 or node.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
            return False
        if not kids:
            if node.room_id is not None:
                return False
            if node.node_type == NodeType.OPEN_END and node.flow_m3h <= 0.0:
                return True
            if node.node_type == NodeType.TERMINAL and node.terminal_catalog_id in terminals_by_id:
                m_low = terminals_by_id[node.terminal_catalog_id].model_name.lower()
                if "наруж" in m_low or "арн" in m_low or "фасад" in m_low:
                    return True
            return False
        if node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
            return False
        cur = kids[0][0]


def calculate_network_aerodynamics(
    system: VentSystem,
    nodes: list[NetworkNode],
    segments: list[DuctSegment],
    terminals_by_id: dict[int, TerminalCatalogItem] | None = None,
    fittings_by_id: dict[int, FittingCatalogItem] | None = None,
    auto_distribute_flows: bool = True,
    air_density: float = AIR_DENSITY_KG_M3,
    kinematic_viscosity: float = AIR_KINEMATIC_VISCOSITY_M2_S,
    silencers_by_id: dict[int, SilencerCatalogItem] | None = None,
) -> NetworkAeroResult:
    """Perform full aerodynamic calculation of a tree-structured round duct network.

    Equations (SP 60.13330.2020, Sec. 7.11 & Idelchik):
    - Cross-sectional area: F = pi * D^2 / 4  [m^2]
    - Air velocity:         v = L / (3600 * F) [m/s]
    - Reynolds number:      Re = v * D / nu
    - Dynamic pressure:     P_dyn = rho * v^2 / 2 [Pa]
    - Linear friction loss: dP_lin = (lambda * l / D) * P_dyn [Pa]
    - Local losses:         dP_loc = sum(zeta) * P_dyn [Pa]
    - Total segment loss:   dP_seg = dP_lin + dP_loc [Pa]
    - Branch imbalance:     delta = (dP_main - dP_branch) / dP_main * 100% (<= 10% per SP 60.13330)
    """
    terminals_by_id = terminals_by_id or {}
    fittings_by_id = fittings_by_id or {}
    silencers_by_id = silencers_by_id or {}

    sys_nodes = {
        n.id: n
        for n in nodes
        if n.id is not None and (n.system_id == system.id or n.exhaust_system_id == system.id)
    }
    warnings: list[str] = []

    sys_segs: list[DuctSegment] = []
    for s in segments:
        if s.system_id != system.id or s.id is None:
            continue
        sn = sys_nodes.get(s.start_node_id)
        en = sys_nodes.get(s.end_node_id)
        start_blocked = (
            s.start_port in _OPEN_PORTS
            and sn is not None
            and sn.node_type in UNIT_NODE_TYPES
        )
        end_blocked = (
            s.end_port in _OPEN_PORTS
            and en is not None
            and en.node_type in UNIT_NODE_TYPES
        )
        if start_blocked or end_blocked:
            warnings.append(
                f"Участок {s.id} подключён к патрубку «забор» или «выброс» установки — "
                "в расчёт не включён (эти патрубки открытые)."
            )
            continue
        sys_segs.append(s)

    if not sys_nodes or not sys_segs:
        warnings.insert(0, "Сеть не содержит узлов или участков для расчёта.")
        return NetworkAeroResult(
            system_id=system.id or 0,
            system_code=system.code,
            total_flow_m3h=0.0,
            main_ring_loss_pa=0.0,
            max_velocity_ms=0.0,
            warnings=warnings,
        )

    # Find root node (prefer unit, then FAN / RADIAL_FAN, fallback to OPEN_END)
    unit_nodes = [n for n in sys_nodes.values() if n.node_type in UNIT_NODE_TYPES]
    fan_nodes = [
        n for n in sys_nodes.values() if n.node_type in (NodeType.FAN, NodeType.RADIAL_FAN)
    ]
    if unit_nodes:
        root_node = unit_nodes[0]
        if len(unit_nodes) > 1:
            warnings.append(
                "В системе несколько установок — учтена только первая; "
                "потери остальных в расчёт не входят."
            )
        if fan_nodes:
            warnings.append(
                "В системе есть и установка, и вентилятор — расчёт выполнен от установки."
            )
    elif fan_nodes:
        root_node = fan_nodes[0]
    else:
        open_nodes = [
            n for n in sys_nodes.values()
            if n.node_type == NodeType.OPEN_END and n.room_id is None and n.flow_m3h <= 0.0
        ] or [n for n in sys_nodes.values() if n.node_type == NodeType.OPEN_END]
        if open_nodes:
            root_node = open_nodes[0]
        else:
            collectors = [n for n in sys_nodes.values() if n.node_type == NodeType.COLLECTOR]
            if collectors:
                root_node = collectors[0]
            else:
                non_term = [
                    n for n in sys_nodes.values()
                    if n.node_type not in (NodeType.TERMINAL, NodeType.UMBRELLA)
                ]
                root_node = non_term[0] if non_term else next(iter(sys_nodes.values()))
        warnings.append("В сети отсутствует узел вентилятора — расчёт выполнен от крайнего узла.")

    for n in sys_nodes.values():
        if n.node_type == NodeType.SILENCER and (
            n.silencer_catalog_id is None or n.silencer_catalog_id not in silencers_by_id
        ):
            warnings.append(
                f"Глушитель '{n.label or n.id}': нет в справочнике — длина глушителя не вычтена из труб, "
                f"КМС принят {DEFAULT_SILENCER_ZETA} (если не задан вручную)."
            )

    # Build undirected adjacency list
    adj: dict[int, list[tuple[int, DuctSegment]]] = {nid: [] for nid in sys_nodes}
    for seg in sys_segs:
        if seg.start_node_id not in sys_nodes or seg.end_node_id not in sys_nodes:
            raise ValueError(f"Segment {seg.id} references unknown node.")
        adj[seg.start_node_id].append((seg.end_node_id, seg))
        adj[seg.end_node_id].append((seg.start_node_id, seg))

    # Orient tree from root using BFS and check for cycles
    parent_seg: dict[int, tuple[int, DuctSegment]] = {}
    children_segs: dict[int, list[tuple[int, DuctSegment]]] = {nid: [] for nid in sys_nodes}
    visited: set[int] = {root_node.id}  # type: ignore[arg-type]
    queue: deque[int] = deque([root_node.id])  # type: ignore[list-item]
    bfs_order: list[int] = []

    while queue:
        u = queue.popleft()
        bfs_order.append(u)
        for v, seg in adj[u]:
            if v not in visited:
                visited.add(v)
                parent_seg[v] = (u, seg)
                children_segs[u].append((v, seg))
                queue.append(v)
            elif u in parent_seg and parent_seg[u][1].id != seg.id:
                warnings.append(
                    f"Обнаружен замкнутый контур (участок {seg.id}) — для дерева сети требуется разомкнутая схема."
                )

    if len(visited) < len(sys_nodes):
        warnings.append("Некоторые узлы сети не связаны с вентилятором и исключены из расчёта.")

    # Detect inline FAN / RADIAL_FAN with a series outdoor suction/discharge line on one side
    series_outdoor_nodes: set[int] = set()
    root_kids = children_segs[root_node.id]  # type: ignore[index]
    if root_node.node_type == NodeType.RADIAL_FAN:
        for child_id, child_seg in root_kids:
            port_on_root = (
                child_seg.start_port
                if child_seg.start_node_id == root_node.id
                else child_seg.end_port
            )
            if port_on_root == UnitPort.DISCHARGE:
                series_outdoor_nodes.update(_collect_subtree_nodes(child_id, children_segs))
    elif root_node.node_type == NodeType.FAN and len(root_kids) == 2:
        c0_out = _is_outdoor_series_chain(root_kids[0][0], sys_nodes, children_segs, terminals_by_id)
        c1_out = _is_outdoor_series_chain(root_kids[1][0], sys_nodes, children_segs, terminals_by_id)
        if c0_out and not c1_out:
            series_outdoor_nodes = set(_collect_subtree_nodes(root_kids[0][0], children_segs))
        elif c1_out and not c0_out:
            series_outdoor_nodes = set(_collect_subtree_nodes(root_kids[1][0], children_segs))

    # Step A: Distribute airflows bottom-up (leaves -> root)
    subtree_flow: dict[int, float] = {}
    for nid in reversed(bfs_order):
        if nid in series_outdoor_nodes:
            subtree_flow[nid] = 0.0
            continue
        node = sys_nodes[nid]
        kids = [k for k in children_segs[nid] if k[0] not in series_outdoor_nodes]
        if not kids:
            if node.node_type in (NodeType.FAN, NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.COLLECTOR):
                subtree_flow[nid] = 0.0
            else:
                subtree_flow[nid] = max(0.0, node.flow_m3h)
        else:
            total_kids_flow = sum(subtree_flow[c_id] for c_id, _ in kids)
            if node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
                total_kids_flow += max(0.0, node.flow_m3h)
            subtree_flow[nid] = total_kids_flow
        if nid in parent_seg:
            _, seg = parent_seg[nid]
            if auto_distribute_flows:
                seg.flow_m3h = round(subtree_flow[nid], 2)

    total_flow = subtree_flow.get(root_node.id, 0.0)  # type: ignore[arg-type]

    # Propagate total_flow in series through the inline fan's outdoor suction/discharge line
    if series_outdoor_nodes:
        for nid in series_outdoor_nodes:
            subtree_flow[nid] = total_flow
            if nid in parent_seg and auto_distribute_flows:
                _, seg = parent_seg[nid]
                seg.flow_m3h = round(total_flow, 2)

    # Проверка паспортной производительности установок и вентиляторов (м³/ч)
    for eq in sys_nodes.values():
        if eq.node_type not in (NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.FAN, NodeType.RADIAL_FAN):
            continue
        cap = float(eq.flow_m3h or 0.0)
        if cap <= 0.0:
            continue
        eq_title = (
            _unit_title(eq)
            if eq.node_type in UNIT_NODE_TYPES
            else (f"Вентилятор '{eq.label}'" if eq.label else f"Вентилятор #{eq.id}")
        )
        if total_flow > cap + 0.5:
            warnings.append(
                f"Нехватка мощности оборудования: расчётный расход сети {system.code} "
                f"({total_flow:.0f} м³/ч) превышает заданную производительность "
                f"{eq_title} ({cap:.0f} м³/ч) на {total_flow - cap:.0f} м³/ч."
            )
        elif total_flow <= 0.0:
            warnings.append(
                f"Для {eq_title} задана производительность {cap:.0f} м³/ч, но на концах веток "
                "(диффузорах / концах труб) ещё не указаны расходы воздуха."
            )

    # Step B: Determine hydraulic losses per directed segment (u -> v)
    seg_results_by_id: dict[int, SegmentAeroResult] = {}
    max_velocity = 0.0

    for v in bfs_order:
        if v not in parent_seg:
            continue
        u, seg = parent_seg[v]
        node_u = sys_nodes[u]
        node_v = sys_nodes[v]

        is_outdoor_side = v in series_outdoor_nodes
        # True when real airflow moves u -> v; False when real airflow moves v -> u
        flows_u_to_v = (system.system_type == SystemType.SUPPLY) ^ is_outdoor_side
        eff_sys_type = SystemType.SUPPLY if flows_u_to_v else SystemType.EXHAUST

        flow_m3h = seg.flow_m3h
        diameter_m = seg.hydraulic_diameter_mm / 1000.0
        d_eq_seg = max(50, int(round(seg.area_equivalent_diameter_mm)))
        length_m = effective_segment_length_mm(seg, sys_nodes, silencers_by_id) / 1000.0
        roughness_m = seg.roughness_mm / 1000.0

        area_m2 = seg.area_m2
        velocity_ms = (flow_m3h / 3600.0) / area_m2 if area_m2 > 0 else 0.0
        max_velocity = max(max_velocity, velocity_ms)

        reynolds = (velocity_ms * diameter_m / kinematic_viscosity) if velocity_ms > 0 else 0.0
        lam = calc_friction_factor_altshul(reynolds, diameter_m, roughness_m)
        dyn_pressure = 0.5 * air_density * (velocity_ms ** 2)

        linear_loss_per_m = (lam / diameter_m) * dyn_pressure if diameter_m > 0 else 0.0
        linear_loss = linear_loss_per_m * length_m

        # Collect local resistance coefficients zeta referenced to THIS segment's dynamic pressure
        zeta_sum = max(0.0, seg.zeta_extra)

        # 1) Tee / Cross loss at parent node u if u is a branching junction (>= 2 outgoing branches)
        if u in parent_seg and len(children_segs[u]) >= 2 and not node_u.is_box:
            grand_u, incoming_seg = parent_seg[u]
            d_eq_in = max(50, int(round(incoming_seg.area_equivalent_diameter_mm)))
            vec_in = _node_direction_vector(sys_nodes[grand_u], node_u)
            vec_out = _node_direction_vector(node_u, node_v)
            turn_angle = _angle_between_vectors_deg(vec_in, vec_out)
            is_branch = turn_angle >= 30.0

            # Identify straight-through child segment at node u (smallest turn angle < 30°)
            straight_seg: DuctSegment | None = None
            best_ang = 180.0
            for sib_v, sib_seg in children_segs[u]:
                sib_ang = _angle_between_vectors_deg(
                    vec_in, _node_direction_vector(node_u, sys_nodes[sib_v])
                )
                if sib_ang < best_ang:
                    best_ang = sib_ang
                    if sib_ang < 30.0:
                        straight_seg = sib_seg

            d_eq_str = (
                max(50, int(round(straight_seg.area_equivalent_diameter_mm)))
                if straight_seg is not None
                else None
            )
            if node_u.zeta_override is not None:
                zeta_junc = node_u.zeta_override
            elif len(children_segs[u]) >= 3 or node_u.node_type == NodeType.CROSS:
                zeta_junc = calc_cross_zeta(
                    system_type=eff_sys_type,
                    is_branch=is_branch,
                    flow_common_m3h=incoming_seg.flow_m3h,
                    flow_child_m3h=flow_m3h,
                    flow_straight_m3h=straight_seg.flow_m3h if straight_seg is not None else 0.0,
                    d_common_mm=d_eq_in,
                    d_child_mm=d_eq_seg,
                    d_straight_mm=d_eq_str,
                )
            else:
                zeta_junc = calc_tee_zeta(
                    system_type=eff_sys_type,
                    is_branch=is_branch,
                    flow_common_m3h=incoming_seg.flow_m3h,
                    flow_child_m3h=flow_m3h,
                    d_common_mm=d_eq_in,
                    d_child_mm=d_eq_seg,
                    d_straight_mm=d_eq_str,
                )
            zeta_sum += zeta_junc

        # 2) Section / shape transition loss at u if incoming segment had different cross-section
        if u in parent_seg and len(children_segs[u]) == 1 and not node_u.is_box:
            _, incoming_seg = parent_seg[u]
            if incoming_seg.section_signature != seg.section_signature:
                d_eq_in = max(50, int(round(incoming_seg.area_equivalent_diameter_mm)))
                if node_u.zeta_override is not None:
                    zeta_red = node_u.zeta_override
                else:
                    is_ecc = getattr(node_u, "reducer_type", ReducerType.CENTRAL) == ReducerType.SIDE
                    shape_change_z = 0.08 if incoming_seg.is_rect != seg.is_rect else 0.0
                    if d_eq_in == d_eq_seg:
                        zeta_red = shape_change_z
                    elif flows_u_to_v:
                        zeta_red = (
                            calc_reducer_zeta(d_eq_in, d_eq_seg, is_eccentric=is_ecc)
                            + shape_change_z
                        )
                    else:
                        zeta_at_in = calc_reducer_zeta(d_eq_seg, d_eq_in, is_eccentric=is_ecc)
                        zeta_red = (
                            zeta_at_in * ((seg.area_m2 / max(incoming_seg.area_m2, 1e-6)) ** 2)
                            + shape_change_z
                        )
                zeta_sum += zeta_red

        # 3) Downstream node v local resistance (elbow, terminal, silencer, open end, collector)
        if node_v.node_type == NodeType.ELBOW:
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            elif node_v.fitting_catalog_id and node_v.fitting_catalog_id in fittings_by_id:
                fit = fittings_by_id[node_v.fitting_catalog_id]
                zeta_sum += calc_elbow_zeta(fit.angle_deg, fit.radius_ratio)
            elif len(children_segs[v]) == 1:
                child_id, _ = children_segs[v][0]
                vec1 = _node_direction_vector(node_u, node_v)
                vec2 = _node_direction_vector(node_v, sys_nodes[child_id])
                angle = _angle_between_vectors_deg(vec1, vec2)
                zeta_sum += calc_elbow_zeta(angle, DEFAULT_ELBOW_RADIUS_RATIO)
            else:
                zeta_sum += calc_elbow_zeta(90.0, DEFAULT_ELBOW_RADIUS_RATIO)
        elif node_v.node_type == NodeType.SILENCER:
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            else:
                sil = (
                    silencers_by_id.get(node_v.silencer_catalog_id)
                    if node_v.silencer_catalog_id is not None
                    else None
                )
                zeta_sum += sil.default_zeta if sil is not None else DEFAULT_SILENCER_ZETA
        elif node_v.node_type == NodeType.DAMPER:
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            else:
                zeta_sum += calc_damper_zeta(node_v.damper_angle_deg)
            if node_v.damper_angle_deg >= 80.0:
                warnings.append(
                    f"Дроссель-клапан '{node_v.label or v}' почти/полностью закрыт "
                    f"({node_v.damper_angle_deg:.0f}°) — резкий рост потерь давления."
                )
        elif node_v.node_type == NodeType.COLLECTOR:
            zeta_sum += (
                node_v.zeta_override
                if node_v.zeta_override is not None
                else DEFAULT_COLLECTOR_ZETA
            )
        elif node_v.node_type == NodeType.UMBRELLA:
            zeta_sum += (
                node_v.zeta_override
                if node_v.zeta_override is not None
                else DEFAULT_UMBRELLA_ZETA
            )
        elif node_v.node_type == NodeType.TERMINAL:
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            elif node_v.terminal_catalog_id and node_v.terminal_catalog_id in terminals_by_id:
                term = terminals_by_id[node_v.terminal_catalog_id]
                d_term = int(term.connection_diameter_mm)
                if d_term > 0 and (seg.is_rect or d_term != seg.diameter_mm):
                    area_term = math.pi * ((d_term / 1000.0) ** 2) / 4.0
                    scale_v2 = (seg.area_m2 / max(area_term, 1e-6)) ** 2
                    if flows_u_to_v:
                        trans_z = calc_reducer_zeta(d_eq_seg, d_term) * scale_v2
                    else:
                        trans_z = calc_reducer_zeta(d_term, d_eq_seg)
                    if seg.is_rect:
                        trans_z += 0.12  # адаптер прям.->кругл. у решётки/диффузора
                    zeta_sum += term.default_zeta * scale_v2 + trans_z
                    if not seg.is_rect and d_term != seg.diameter_mm:
                        warnings.append(
                            f"Узел '{node_v.label or v}' ({term.model_name}, Ø{d_term}): "
                            f"подключён к трубе {seg.section_label} без перехода (учтено пересчётом КМС)."
                        )
                else:
                    zeta_sum += term.default_zeta
                if flow_m3h > term.max_flow_m3h:
                    warnings.append(
                        f"Узел '{node_v.label or v}': расход {flow_m3h:.0f} м³/ч превышает макс. "
                        f"паспортный {term.max_flow_m3h:.0f} м³/ч для {term.model_name}."
                    )
                elif 0.0 < flow_m3h < term.min_flow_m3h * 0.7:
                    warnings.append(
                        f"Узел '{node_v.label or v}': расход {flow_m3h:.0f} м³/ч существенно ниже "
                        f"рабочего диапазона {term.min_flow_m3h:.0f}–{term.max_flow_m3h:.0f} м³/ч для {term.model_name}."
                    )
            else:
                zeta_sum += 2.2  # Типовой КМС решётки/диффузора
            if not children_segs[v] and bool(getattr(node_v, "end_elbow_90", True)):
                zeta_sum += calc_elbow_zeta(90.0, DEFAULT_ELBOW_RADIUS_RATIO)
        elif node_v.node_type == NodeType.OPEN_END:
            if len(children_segs[v]) == 1:
                child_id, _ = children_segs[v][0]
                angle = _angle_between_vectors_deg(
                    _node_direction_vector(node_u, node_v),
                    _node_direction_vector(node_v, sys_nodes[child_id]),
                )
                if angle >= 10.0:
                    zeta_sum += calc_elbow_zeta(angle, DEFAULT_ELBOW_RADIUS_RATIO)
            else:
                # Выпуск из открытого патрубка: ζ=1.0; вход во всасывающий патрубок: ζ=0.6 (Идельчик диагр. 3-1)
                default_open_zeta = 1.0 if flows_u_to_v else 0.6
                zeta_sum += (
                    node_v.zeta_override if node_v.zeta_override is not None else default_open_zeta
                )
                if not children_segs[v] and bool(getattr(node_v, "end_elbow_90", True)):
                    zeta_sum += calc_elbow_zeta(90.0, DEFAULT_ELBOW_RADIUS_RATIO)
        elif node_v.node_type == NodeType.JUNCTION and len(children_segs[v]) == 1:
            child_id, _ = children_segs[v][0]
            angle = _angle_between_vectors_deg(
                _node_direction_vector(node_u, node_v),
                _node_direction_vector(node_v, sys_nodes[child_id]),
            )
            if angle >= 10.0:
                zeta_sum += calc_elbow_zeta(angle, DEFAULT_ELBOW_RADIUS_RATIO)

        local_loss = zeta_sum * dyn_pressure
        total_loss = linear_loss + local_loss

        if velocity_ms > 5.0 and len(children_segs[v]) == 0 and not is_outdoor_side:
            warnings.append(
                f"Участок {seg.id} (ответвление к ВРУ): скорость {velocity_ms:.1f} м/с > 5,0 м/с "
                "(риск аэродинамического шума на решётке/диффузоре по СП 60.13330)."
            )
        elif velocity_ms > 7.0:
            warnings.append(
                f"Участок {seg.id} (магистраль): скорость {velocity_ms:.1f} м/с > 7,0 м/с "
                "(превышает рекомендуемые 5–7 м/с для жилых и общественных зданий; допустимо только для промвентиляции)."
            )

        seg_results_by_id[seg.id] = SegmentAeroResult(  # type: ignore[index]
            segment_id=seg.id,  # type: ignore[arg-type]
            start_node_id=u,
            end_node_id=v,
            diameter_mm=int(round(seg.hydraulic_diameter_mm)) if seg.is_rect else seg.diameter_mm,
            length_m=round(length_m, 3),
            flow_m3h=round(flow_m3h, 1),
            velocity_ms=round(velocity_ms, 2),
            reynolds=round(reynolds, 0),
            friction_factor_lambda=round(lam, 5),
            dynamic_pressure_pa=round(dyn_pressure, 2),
            linear_loss_pa_per_m=round(linear_loss_per_m, 2),
            linear_loss_pa=round(linear_loss, 2),
            local_zeta_sum=round(zeta_sum, 3),
            local_loss_pa=round(local_loss, 2),
            total_loss_pa=round(total_loss, 2),
            section_text=seg.section_label,
        )

    # Compute series pressure drop of inline fan's outdoor suction/discharge line (if present)
    outdoor_line_loss = 0.0
    if series_outdoor_nodes:
        for nid in series_outdoor_nodes:
            if nid in parent_seg:
                _, seg = parent_seg[nid]
                if seg.id in seg_results_by_id:
                    outdoor_line_loss += seg_results_by_id[seg.id].total_loss_pa  # type: ignore[index]
        if outdoor_line_loss > 0.0:
            warnings.insert(
                0,
                f"Внешняя линия всасывания/выброса вентилятора: потеря давления "
                f"{outdoor_line_loss:.1f} Па прибавлена последовательно к ΔP главного кольца.",
            )

    # Step C: Trace indoor branches from root to every leaf and find main ring
    leaf_nodes = [
        nid
        for nid in bfs_order
        if not children_segs[nid] and nid in parent_seg and nid not in series_outdoor_nodes
    ]
    branches: list[BranchAeroResult] = []
    for idx, leaf_id in enumerate(leaf_nodes, start=1):
        path_seg_ids: list[int] = []
        curr = leaf_id
        branch_loss = 0.0
        while curr in parent_seg:
            p_id, seg = parent_seg[curr]
            path_seg_ids.append(seg.id)  # type: ignore[arg-type]
            branch_loss += seg_results_by_id[seg.id].total_loss_pa  # type: ignore[index]
            curr = p_id
        path_seg_ids.reverse()
        leaf_node = sys_nodes[leaf_id]
        branches.append(
            BranchAeroResult(
                branch_id=idx,
                terminal_node_id=leaf_id,
                terminal_label=leaf_node.label or f"Узел {leaf_id}",
                segment_ids=path_seg_ids,
                total_loss_pa=round(branch_loss, 2),
            )
        )

    main_ring_loss = max((b.total_loss_pa for b in branches), default=0.0)
    for b in branches:
        if main_ring_loss > 0:
            imbalance = (main_ring_loss - b.total_loss_pa) / main_ring_loss * 100.0
            b.imbalance_pct = round(imbalance, 1)
            if abs(b.total_loss_pa - main_ring_loss) < 1e-6:
                b.is_main_ring = True
            elif imbalance > DEFAULT_BRANCH_IMBALANCE_LIMIT_PCT:
                warnings.append(
                    f"Ветвь к '{b.terminal_label}': невязка {b.imbalance_pct:.1f}% > 10% "
                    "(СП 60.13330 — требуется регулирующий дроссель-клапан)."
                )

    unit_loss = 0.0
    if root_node.node_type in UNIT_NODE_TYPES:
        unit_loss = unit_loss_for_system_pa(root_node, system)
        parts = f"установка {root_node.unit_loss_pa:.0f}"
        if root_node.heater_enabled and system.system_type == SystemType.SUPPLY:
            parts += f" + нагреватель {root_node.heater_loss_pa:.0f}"
        warnings.insert(
            0,
            f"{_unit_title(root_node)}: потеря давления {unit_loss:.0f} Па ({parts}) "
            "прибавлена к ΔP главного кольца.",
        )
    elif root_node.node_type == NodeType.RADIAL_FAN and total_flow > 0.0:
        unit_loss, stack_vel, fan_note = _calc_radial_fan_extra_loss(
            fan_node=root_node,
            root_kids=root_kids,
            total_flow_m3h=total_flow,
            air_density=air_density,
            kinematic_viscosity=kinematic_viscosity,
        )
        max_velocity = max(max_velocity, stack_vel)
        if fan_note:
            warnings.insert(0, fan_note)

    ordered_seg_results = [seg_results_by_id[s.id] for s in sys_segs if s.id in seg_results_by_id]  # type: ignore[index]

    return NetworkAeroResult(
        system_id=system.id or 0,
        system_code=system.code,
        total_flow_m3h=round(total_flow, 1),
        main_ring_loss_pa=round(main_ring_loss + outdoor_line_loss + unit_loss, 2),
        max_velocity_ms=round(max_velocity, 2),
        segments=ordered_seg_results,
        branches=branches,
        warnings=warnings,
    )


def _calc_radial_fan_extra_loss(
    fan_node: NetworkNode,
    root_kids: list[tuple[int, DuctSegment]],
    total_flow_m3h: float,
    air_density: float,
    kinematic_viscosity: float,
) -> tuple[float, float, str]:
    """Потери давления на переходах патрубков и вертикальном выбросе вверх «улитки» (Па)."""
    q_m3s = max(0.0, total_flow_m3h) / 3600.0
    if q_m3s <= 0.0:
        return (0.0, 0.0, "")

    inlet_segs: list[DuctSegment] = []
    discharge_segs: list[DuctSegment] = []
    for _cid, cseg in root_kids:
        port = cseg.start_port if cseg.start_node_id == fan_node.id else cseg.end_port
        if port == UnitPort.DISCHARGE:
            discharge_segs.append(cseg)
        else:
            inlet_segs.append(cseg)

    extra_pa = 0.0
    max_v = 0.0
    parts: list[str] = []

    # 1. Переход на всасе (если подводящая труба отличается по форме или размеру от патрубка всаса)
    if len(inlet_segs) == 1:
        seg_in = inlet_segs[0]
        if seg_in.section_signature != fan_node.inlet_section_signature:
            d_seg_eq = max(50, round(seg_in.area_equivalent_diameter_mm))
            d_in_eq = fan_node.inlet_eq_diameter_mm
            z_in = calc_reducer_zeta(d_seg_eq, d_in_eq)
            if seg_in.is_rect != fan_node.inlet_is_rect:
                z_in += 0.12
            v_in = q_m3s / max(fan_node.inlet_area_m2, 1e-6)
            dp_in = z_in * 0.5 * air_density * (v_in ** 2)
            extra_pa += dp_in
            parts.append(f"всас {seg_in.section_label}→{fan_node.inlet_section_label}: {dp_in:.1f} Па")

    rise_m = max(0.0, float(fan_node.vertical_rise_mm) / 1000.0)
    rough_m = DEFAULT_STEEL_ROUGHNESS_MM / 1000.0

    # 2A. На плане НЕ нарисована горизонтальная труба выброса -> чистый вертикальный стояк вверх ↑
    if not discharge_segs:
        d_stack_mm = max(80, int(fan_node.stack_diameter_mm))
        d_stack_m = d_stack_mm / 1000.0
        area_st = math.pi * (d_stack_m ** 2) / 4.0
        v_st = q_m3s / max(area_st, 1e-6)
        max_v = max(max_v, v_st)
        p_dyn_st = 0.5 * air_density * (v_st ** 2)

        # Переход с плоского фланца улитки (A×B) на круглый стояк ØD
        stack_sig = ("round", d_stack_mm, 0)
        if fan_node.outlet_section_signature != stack_sig:
            z_out = calc_reducer_zeta(fan_node.outlet_eq_diameter_mm, d_stack_mm)
            if fan_node.outlet_is_rect:
                z_out += 0.12
            dp_tr = z_out * p_dyn_st
            extra_pa += dp_tr
            parts.append(f"переход {fan_node.outlet_section_label}→Ø{d_stack_mm}: {dp_tr:.1f} Па")

        # Трение вертикального участка H_выбр
        if rise_m > 0.01:
            re_st = v_st * d_stack_m / kinematic_viscosity if v_st > 0 else 0.0
            lam_st = calc_friction_factor_altshul(re_st, d_stack_m, rough_m)
            dp_lin = (lam_st * rise_m / d_stack_m) * p_dyn_st
            extra_pa += dp_lin
            parts.append(f"стояк ↑ Ø{d_stack_mm} H={rise_m:.1f} м: {dp_lin:.1f} Па")

        # Оголовок вертикальной шахты (зонт / дефлектор / факел / отвод 90°)
        z_cap = DISCHARGE_CAP_ZETA.get(fan_node.discharge_cap, 1.3)
        dp_cap = z_cap * p_dyn_st
        extra_pa += dp_cap
        cap_title = DISCHARGE_CAP_TITLES.get(fan_node.discharge_cap, "Оголовок")
        parts.append(f"{cap_title.lower()}: {dp_cap:.1f} Па")
    else:
        # 2B. От порта «Выброс ↑» потянута горизонтальная трасса по плану:
        # учитываем вертикальный подъём H_выбр + отвод 90° с вертикали в горизонт + переход на фланце (если есть)
        seg_out = discharge_segs[0]
        v_seg = q_m3s / max(seg_out.area_m2, 1e-6)
        p_dyn_seg = 0.5 * air_density * (v_seg ** 2)
        d_hyd_m = seg_out.hydraulic_diameter_mm / 1000.0
        d_seg_eq = max(50, round(seg_out.area_equivalent_diameter_mm))

        if seg_out.section_signature != fan_node.outlet_section_signature:
            z_tr = calc_reducer_zeta(fan_node.outlet_eq_diameter_mm, d_seg_eq)
            if seg_out.is_rect != fan_node.outlet_is_rect:
                z_tr += 0.12
            dp_tr = z_tr * p_dyn_seg
            extra_pa += dp_tr
            parts.append(f"переход {fan_node.outlet_section_label}→{seg_out.section_label}: {dp_tr:.1f} Па")

        if rise_m > 0.01 and d_hyd_m > 0:
            re_r = v_seg * d_hyd_m / kinematic_viscosity if v_seg > 0 else 0.0
            lam_r = calc_friction_factor_altshul(re_r, d_hyd_m, rough_m)
            dp_rise = (lam_r * rise_m / d_hyd_m) * p_dyn_seg
            extra_pa += dp_rise
            parts.append(f"подъём ↑ H={rise_m:.1f} м: {dp_rise:.1f} Па")

        z_elb90 = calc_elbow_zeta(90.0, DEFAULT_ELBOW_RADIUS_RATIO) + (0.08 if seg_out.is_rect else 0.0)
        dp_elb = z_elb90 * p_dyn_seg
        extra_pa += dp_elb
        parts.append(f"отвод 90° с вертикали в горизонт: {dp_elb:.1f} Па")

    title = fan_node.label or "Улитка"
    note = (
        f"Радиальный вентилятор «{title}» (выброс вверх ↑): ΔPдоп = {extra_pa:.1f} Па "
        f"({'; '.join(parts)}) прибавлено к главному кольцу."
        if parts
        else ""
    )
    return (extra_pa, max_v, note)
