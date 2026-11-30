"""Aerodynamic calculation kernel for branched round duct networks (SP 60.13330.2020)."""
from __future__ import annotations

import math
from collections import deque

from hvac_cad.calc.local_resistance import (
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
)
from hvac_cad.domain.calc_models import BranchAeroResult, NetworkAeroResult, SegmentAeroResult
from hvac_cad.domain.catalog_models import FittingCatalogItem, SilencerCatalogItem, TerminalCatalogItem
from hvac_cad.domain.enums import UNIT_NODE_TYPES, NodeType, SystemType, UnitPort
from hvac_cad.domain.project_models import (
    DEFAULT_COLLECTOR_ZETA,
    DEFAULT_UMBRELLA_ZETA,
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

    Equations (SP 60.13330.2020, Sec. 7.11):
    - Cross-sectional area: F = pi * D^2 / 4  [m^2]
    - Air velocity:         v = L / (3600 * F) [m/s]
    - Reynolds number:      Re = v * D / nu
    - Dynamic pressure:     P_dyn = rho * v^2 / 2 [Pa]
    - Linear friction loss: dP_lin = (lambda * l / D) * P_dyn [Pa]
    - Local losses:         dP_loc = sum(zeta) * P_dyn [Pa]
    - Total segment loss:   dP_seg = dP_lin + dP_loc [Pa]
    - Branch imbalance:     delta = (dP_main - dP_branch) / dP_main * 100% (<= 10% per SP 60.13330)

    Шумоглушитель (узел SILENCER): его КМС прибавляется к участку, ведущему в узел,
    а из длины двух соседних труб вычитается по половине длины глушителя.

    Коллектор (узел COLLECTOR): КМС слияния потоков (по умолчанию 1.0) прибавляется
    к участку, ведущему в коллектор со стороны корня; сам коллектор тройником
    и переходом диаметра не считается.

    Установка (ПВУ, приточная установка): если она есть в системе, то она корень расчёта;
    её потеря давления прибавляется к ΔP главного кольца.
    """
    terminals_by_id = terminals_by_id or {}
    fittings_by_id = fittings_by_id or {}
    silencers_by_id = silencers_by_id or {}

    # В систему входят её узлы и узлы-ПВУ, где она указана второй (вытяжной) системой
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
        if s.start_port in _OPEN_PORTS or s.end_port in _OPEN_PORTS:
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

    # Find root node (prefer unit, then FAN, fallback to OPEN_END)
    unit_nodes = [n for n in sys_nodes.values() if n.node_type in UNIT_NODE_TYPES]
    fan_nodes = [n for n in sys_nodes.values() if n.node_type == NodeType.FAN]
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
        open_nodes = [n for n in sys_nodes.values() if n.node_type == NodeType.OPEN_END]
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

    # Глушители, которых нет в справочнике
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

    # Step A: Distribute airflows bottom-up (leaves -> root)
    subtree_flow: dict[int, float] = {}
    for nid in reversed(bfs_order):
        node = sys_nodes[nid]
        kids = children_segs[nid]
        if not kids:
            # Leaf node (terminal, open end, or umbrella; equipment capacity is not a room sink)
            if node.node_type in (NodeType.FAN, NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.COLLECTOR):
                subtree_flow[nid] = 0.0
            else:
                subtree_flow[nid] = max(0.0, node.flow_m3h)
        else:
            total_kids_flow = sum(subtree_flow[c_id] for c_id, _ in kids)
            # If an intermediate node also has a direct terminal flow, include it
            if node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA):
                total_kids_flow += max(0.0, node.flow_m3h)
            subtree_flow[nid] = total_kids_flow
        if nid in parent_seg:
            _, seg = parent_seg[nid]
            if auto_distribute_flows:
                seg.flow_m3h = round(subtree_flow[nid], 2)

    total_flow = subtree_flow.get(root_node.id, 0.0)  # type: ignore[arg-type]

    # Проверка паспортной производительности установок и вентиляторов (м³/ч)
    for eq in sys_nodes.values():
        if eq.node_type not in (NodeType.ERV, NodeType.SUPPLY_UNIT, NodeType.FAN):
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

        flow_m3h = seg.flow_m3h
        diameter_m = seg.diameter_mm / 1000.0
        # Длина без зон глушителей на концах участка
        length_m = effective_segment_length_mm(seg, sys_nodes, silencers_by_id) / 1000.0
        roughness_m = seg.roughness_mm / 1000.0

        area_m2 = math.pi * (diameter_m ** 2) / 4.0
        velocity_ms = (flow_m3h / 3600.0) / area_m2 if area_m2 > 0 else 0.0
        max_velocity = max(max_velocity, velocity_ms)

        reynolds = (velocity_ms * diameter_m / kinematic_viscosity) if velocity_ms > 0 else 0.0
        lam = calc_friction_factor_altshul(reynolds, diameter_m, roughness_m)
        dyn_pressure = 0.5 * air_density * (velocity_ms ** 2)

        linear_loss_per_m = (lam / diameter_m) * dyn_pressure if diameter_m > 0 else 0.0
        linear_loss = linear_loss_per_m * length_m

        # Collect local resistance coefficients zeta referenced to THIS segment's dynamic pressure
        zeta_sum = max(0.0, seg.zeta_extra)

        # 1) Tee loss at parent node u if u is a junction with >= 2 outgoing branches
        #    (коллектор и установки тройником не считаются)
        if u in parent_seg and len(children_segs[u]) >= 2 and not node_u.is_box:
            grand_u, incoming_seg = parent_seg[u]
            vec_in = _node_direction_vector(sys_nodes[grand_u], node_u)
            vec_out = _node_direction_vector(node_u, node_v)
            turn_angle = _angle_between_vectors_deg(vec_in, vec_out)
            is_branch = turn_angle >= 30.0

            if node_u.zeta_override is not None:
                zeta_tee = node_u.zeta_override
            else:
                zeta_tee = calc_tee_zeta(
                    system_type=system.system_type,
                    is_branch=is_branch,
                    flow_common_m3h=incoming_seg.flow_m3h,
                    flow_child_m3h=flow_m3h,
                    d_common_mm=incoming_seg.diameter_mm,
                    d_child_mm=seg.diameter_mm,
                )
            zeta_sum += zeta_tee

        # 2) Diameter transition loss at u if incoming segment had different diameter (and not already tee)
        if u in parent_seg and len(children_segs[u]) == 1 and not node_u.is_box:
            _, incoming_seg = parent_seg[u]
            if incoming_seg.diameter_mm != seg.diameter_mm:
                if node_u.zeta_override is not None:
                    zeta_red = node_u.zeta_override
                elif node_u.fitting_catalog_id and node_u.fitting_catalog_id in fittings_by_id:
                    zeta_red = fittings_by_id[node_u.fitting_catalog_id].default_zeta
                else:
                    # Direction of real airflow matters for diffuser vs confuser:
                    # SUPPLY: air flows u -> v; EXHAUST: air flows v -> u
                    if system.system_type == SystemType.SUPPLY:
                        zeta_red = calc_reducer_zeta(incoming_seg.diameter_mm, seg.diameter_mm)
                    else:
                        # Air flows v -> u, convert upstream loss to seg velocity (v)
                        # Here downstream of real flow is incoming_seg, so compute at seg:
                        zeta_red = calc_reducer_zeta(seg.diameter_mm, incoming_seg.diameter_mm)
                        # Re-reference from incoming_seg velocity to seg velocity
                        area_in = incoming_seg.diameter_mm ** 2
                        area_seg = seg.diameter_mm ** 2
                        zeta_red = zeta_red * ((area_seg / area_in) ** 2)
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
            # КМС глушителя относится к скорости в присоединённом воздуховоде
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            else:
                sil = None
                if node_v.silencer_catalog_id is not None:
                    sil = silencers_by_id.get(node_v.silencer_catalog_id)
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
            # Слияние потоков в коллекторе: КМС отнесён к скорости в трубе, ведущей в коллектор
            if node_v.zeta_override is not None:
                zeta_sum += node_v.zeta_override
            else:
                zeta_sum += DEFAULT_COLLECTOR_ZETA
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
                zeta_sum += term.default_zeta
                if flow_m3h > term.max_flow_m3h:
                    warnings.append(
                        f"Узел '{node_v.label or v}': расход {flow_m3h:.0f} м³/ч превышает макс. "
                        f"паспортный {term.max_flow_m3h:.0f} м³/ч для {term.model_name}."
                    )
            else:
                zeta_sum += 2.5  # Типовой КМС решетки/диффузора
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
                zeta_sum += node_v.zeta_override if node_v.zeta_override is not None else 1.0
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

        if velocity_ms > 8.0 and len(children_segs[v]) == 0:
            warnings.append(
                f"Участок {seg.id} (ответвление): повышенная скорость {velocity_ms:.1f} м/с (> 8 м/с)."
            )
        elif velocity_ms > 12.0:
            warnings.append(
                f"Участок {seg.id} (магистраль): повышенная скорость {velocity_ms:.1f} м/с (> 12 м/с)."
            )

        seg_results_by_id[seg.id] = SegmentAeroResult(  # type: ignore[index]
            segment_id=seg.id,  # type: ignore[arg-type]
            start_node_id=u,
            end_node_id=v,
            diameter_mm=seg.diameter_mm,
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
        )

    # Step C: Trace branches from root to every leaf and find main ring
    leaf_nodes = [nid for nid in bfs_order if not children_segs[nid] and nid in parent_seg]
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

    # Потеря давления установки прибавляется к потере давления сети (после увязки ветвей,
    # чтобы она не искажала невязку: установка стоит на общем участке всех ветвей)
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

    ordered_seg_results = [seg_results_by_id[s.id] for s in sys_segs if s.id in seg_results_by_id]  # type: ignore[index]

    return NetworkAeroResult(
        system_id=system.id or 0,
        system_code=system.code,
        total_flow_m3h=round(total_flow, 1),
        main_ring_loss_pa=round(main_ring_loss + unit_loss, 2),
        max_velocity_ms=round(max_velocity, 2),
        segments=ordered_seg_results,
        branches=branches,
        warnings=warnings,
    )
