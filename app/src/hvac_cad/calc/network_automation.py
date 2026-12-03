"""Engineering automation (Package 2):
- Auto-sizing duct cross-sections by target air velocity (round & rectangular)
- Auto-balancing branches with throttle dampers (exact angle calculation & optional auto-insertion)
- Winter thermal calculation of heat recovery & air heaters (kW)
- GOST 21.602-2016 schedule 'Характеристика отопительно-вентиляционных систем'
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from hvac_cad.calc.aerodynamics import calculate_network_aerodynamics
from hvac_cad.calc.local_resistance import calc_damper_zeta
from hvac_cad.config import (
    AIR_VOLUMETRIC_HEAT_FACTOR_KW,
    STANDARD_RECT_SIZES_MM,
    STANDARD_ROUND_DIAMETERS_MM,
)
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.calc_models import DamperBalanceRow, NetworkAeroResult, SystemScheduleRow
from hvac_cad.domain.catalog_models import (
    FanCatalogItem,
    FittingCatalogItem,
    SilencerCatalogItem,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    UNIT_NODE_TYPES,
    DuctShape,
    HeaterType,
    NodeType,
    SystemType,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    VentSystem,
)

_SORTED_RECT_SIZES: list[tuple[int, int]] = sorted(
    STANDARD_RECT_SIZES_MM, key=lambda wh: (wh[0] * wh[1], wh[1], wh[0])
)


@dataclass(slots=True)
class AutoSizeSummary:
    changed_segments: int
    promoted_reducers: int
    demoted_reducers: int
    aero: NetworkAeroResult


def _pick_round_diameter(
    flow_m3h: float,
    max_velocity_ms: float,
    min_diam_mm: int = 100,
) -> int:
    if flow_m3h <= 0.0:
        return max(100, min_diam_mm)
    req_area = (flow_m3h / 3600.0) / max(max_velocity_ms, 0.5)
    for d in STANDARD_ROUND_DIAMETERS_MM:
        if d < min_diam_mm:
            continue
        area = math.pi * ((d / 1000.0) ** 2) / 4.0
        if area >= req_area * 0.98:
            return d
    return STANDARD_ROUND_DIAMETERS_MM[-1]


def _pick_rect_size(
    flow_m3h: float,
    max_velocity_ms: float,
    min_area_mm2: int = 0,
) -> tuple[int, int]:
    if flow_m3h <= 0.0:
        for w, h in _SORTED_RECT_SIZES:
            if w * h >= max(min_area_mm2, 15000):
                return (w, h)
        return _SORTED_RECT_SIZES[0]
    req_area_mm2 = ((flow_m3h / 3600.0) / max(max_velocity_ms, 0.5)) * 1_000_000.0
    need = max(req_area_mm2 * 0.98, float(min_area_mm2))
    for w, h in _SORTED_RECT_SIZES:
        if w * h >= need:
            return (w, h)
    return _SORTED_RECT_SIZES[-1]


def _are_collinear(
    n_center: NetworkNode,
    n_a: NetworkNode,
    n_b: NetworkNode,
) -> bool:
    v1x, v1y = n_a.x_mm - n_center.x_mm, n_a.y_mm - n_center.y_mm
    v2x, v2y = n_b.x_mm - n_center.x_mm, n_b.y_mm - n_center.y_mm
    l1 = math.hypot(v1x, v1y)
    l2 = math.hypot(v2x, v2y)
    if l1 < 1e-6 or l2 < 1e-6:
        return False
    dot = (v1x * v2x + v1y * v2y) / (l1 * l2)
    return dot <= -0.94


def auto_size_network_ducts(
    system: VentSystem,
    nodes: list[NetworkNode],
    segments: list[DuctSegment],
    max_trunk_velocity_ms: float = 5.0,
    max_branch_velocity_ms: float = 3.5,
    force_shape: DuctShape | None = None,
    terminals_by_id: dict[int, TerminalCatalogItem] | None = None,
    fittings_by_id: dict[int, FittingCatalogItem] | None = None,
    silencers_by_id: dict[int, SilencerCatalogItem] | None = None,
) -> AutoSizeSummary:
    """Automatically select standard duct cross-sections from branch flows and target velocities."""
    terminals_by_id = terminals_by_id or {}
    fittings_by_id = fittings_by_id or {}
    silencers_by_id = silencers_by_id or {}

    # Step 1: Run aerodynamics once to distribute segment flows accurately
    initial_aero = calculate_network_aerodynamics(
        system=system,
        nodes=nodes,
        segments=segments,
        terminals_by_id=terminals_by_id,
        fittings_by_id=fittings_by_id,
        auto_distribute_flows=True,
        silencers_by_id=silencers_by_id,
    )
    if not initial_aero.segments:
        return AutoSizeSummary(0, 0, 0, initial_aero)

    nodes_by_id = {n.id: n for n in nodes if n.id is not None}
    segs_by_id = {s.id: s for s in segments if s.id is not None and s.system_id == system.id}

    # Build parent/child tree from SegmentAeroResult orientation (u -> v)
    children_of: dict[int, list[int]] = defaultdict(list)
    seg_to_child: dict[int, DuctSegment] = {}
    bfs_children: list[int] = []
    for sr in initial_aero.segments:
        seg = segs_by_id.get(sr.segment_id)
        if seg is None:
            continue
        children_of[sr.start_node_id].append(sr.end_node_id)
        seg_to_child[sr.end_node_id] = seg
        bfs_children.append(sr.end_node_id)

    changed_segs = 0
    # Step 2: Bottom-up sizing (leaves -> root) so trunk area is >= max child branch area
    for v in reversed(bfs_children):
        seg = seg_to_child[v]
        kids = children_of.get(v, [])
        is_leaf = len(kids) == 0
        v_limit = max_branch_velocity_ms if is_leaf else max_trunk_velocity_ms
        flow = float(seg.flow_m3h)
        if flow <= 0.0:
            continue

        target_shape = force_shape if force_shape is not None else (
            DuctShape.RECT if seg.is_rect else DuctShape.ROUND
        )
        old_sig = seg.section_signature

        # Minimum area from downstream children so trunks don't neck down toward the fan
        max_child_area_m2 = 0.0
        for ch_v in kids:
            ch_seg = seg_to_child.get(ch_v)
            if ch_seg is not None:
                max_child_area_m2 = max(max_child_area_m2, ch_seg.area_m2)

        node_v = nodes_by_id.get(v)
        term_diam = 0
        if (
            is_leaf
            and node_v is not None
            and node_v.node_type == NodeType.TERMINAL
            and node_v.terminal_catalog_id in terminals_by_id
        ):
            term_diam = int(terminals_by_id[node_v.terminal_catalog_id].connection_diameter_mm)

        if target_shape == DuctShape.RECT:
            min_area_mm2 = int(round(max_child_area_m2 * 1_000_000.0))
            w, h = _pick_rect_size(flow, v_limit, min_area_mm2=min_area_mm2)
            seg.duct_shape = DuctShape.RECT
            seg.rect_width_mm = w
            seg.rect_height_mm = h
            seg.diameter_mm = int(max(50, round(seg.hydraulic_diameter_mm)))
        else:
            min_d = 100
            if max_child_area_m2 > 0:
                min_d = max(100, int(round(math.sqrt(4.0 * max_child_area_m2 / math.pi) * 1000.0 - 1.0)))
            picked_d = _pick_round_diameter(flow, v_limit, min_diam_mm=min_d)
            if term_diam > picked_d:
                # Match terminal neck if velocity stays reasonable
                picked_d = term_diam
            elif 0 < term_diam < picked_d:
                area_t = math.pi * ((term_diam / 1000.0) ** 2) / 4.0
                if (flow / 3600.0) / area_t <= v_limit * 1.12:
                    picked_d = max(min_d, term_diam)
            seg.duct_shape = DuctShape.ROUND
            seg.rect_width_mm = 0
            seg.rect_height_mm = 0
            seg.diameter_mm = picked_d

        if seg.section_signature != old_sig:
            changed_segs += 1

    # Step 3: Update collinear 2-segment nodes (promote/demote REDUCER)
    incident: dict[int, list[DuctSegment]] = defaultdict(list)
    for seg in segs_by_id.values():
        incident[seg.start_node_id].append(seg)
        incident[seg.end_node_id].append(seg)

    promoted = 0
    demoted = 0
    for nid, inc_segs in incident.items():
        if len(inc_segs) != 2:
            continue
        node = nodes_by_id.get(nid)
        if node is None or node.node_type in BOX_NODE_TYPES:
            continue
        s1, s2 = inc_segs
        o1_id = s1.end_node_id if s1.start_node_id == nid else s1.start_node_id
        o2_id = s2.end_node_id if s2.start_node_id == nid else s2.start_node_id
        o1, o2 = nodes_by_id.get(o1_id), nodes_by_id.get(o2_id)
        if o1 is None or o2 is None:
            continue
        diff_sec = s1.section_signature != s2.section_signature
        collinear = _are_collinear(node, o1, o2)
        if diff_sec and collinear and node.node_type in (NodeType.JUNCTION, NodeType.OPEN_END):
            node.node_type = NodeType.REDUCER
            promoted += 1
        elif not diff_sec and node.node_type == NodeType.REDUCER:
            node.node_type = NodeType.JUNCTION
            demoted += 1

    final_aero = calculate_network_aerodynamics(
        system=system,
        nodes=nodes,
        segments=segments,
        terminals_by_id=terminals_by_id,
        fittings_by_id=fittings_by_id,
        auto_distribute_flows=True,
        silencers_by_id=silencers_by_id,
    )
    return AutoSizeSummary(
        changed_segments=changed_segs,
        promoted_reducers=promoted,
        demoted_reducers=demoted,
        aero=final_aero,
    )


def _insert_damper_on_segment(
    seg: DuctSegment,
    nodes: list[NetworkNode],
    segments: list[DuctSegment],
    damper_idx: int,
    on_save_node: Callable[[NetworkNode], object] | None = None,
    on_save_segment: Callable[[DuctSegment], object] | None = None,
) -> NetworkNode | None:
    """Split straight segment `seg` near its upstream/midpoint and insert a `NodeType.DAMPER`."""
    nodes_by_id = {n.id: n for n in nodes if n.id is not None}
    na = nodes_by_id.get(seg.start_node_id)
    nb = nodes_by_id.get(seg.end_node_id)
    if na is None or nb is None or seg.length_mm < 260.0:
        return None
    if na.node_type in BOX_NODE_TYPES and nb.node_type in BOX_NODE_TYPES:
        return None

    mx = round((na.x_mm + nb.x_mm) / 2.0, 1)
    my = round((na.y_mm + nb.y_mm) / 2.0, 1)
    rot = math.degrees(math.atan2(nb.y_mm - na.y_mm, nb.x_mm - na.x_mm))

    next_node_id = max((n.id or 0 for n in nodes), default=0) + 1
    damper_node = NetworkNode(
        id=None if on_save_node is not None else next_node_id,
        system_id=seg.system_id,
        node_type=NodeType.DAMPER,
        x_mm=mx,
        y_mm=my,
        rotation_deg=round(rot, 1),
        label=f"ДК{damper_idx}",
        damper_angle_deg=0.0,
    )
    if on_save_node is not None:
        on_save_node(damper_node)
    nodes.append(damper_node)

    old_end_id = seg.end_node_id
    old_end_port = seg.end_port
    half_len = round(max(120.0, seg.length_mm / 2.0), 1)

    seg.end_node_id = damper_node.id or next_node_id
    seg.end_port = None
    seg.length_mm = half_len
    if on_save_segment is not None:
        on_save_segment(seg)

    next_seg_id = max((s.id or 0 for s in segments), default=0) + 1
    seg2 = DuctSegment(
        id=None if on_save_segment is not None else next_seg_id,
        system_id=seg.system_id,
        start_node_id=damper_node.id or next_node_id,
        end_node_id=old_end_id,
        duct_catalog_id=seg.duct_catalog_id,
        diameter_mm=seg.diameter_mm,
        length_mm=half_len,
        roughness_mm=seg.roughness_mm,
        flow_m3h=seg.flow_m3h,
        start_port=None,
        end_port=old_end_port,
        duct_shape=seg.duct_shape,
        rect_width_mm=seg.rect_width_mm,
        rect_height_mm=seg.rect_height_mm,
    )
    if on_save_segment is not None:
        on_save_segment(seg2)
    segments.append(seg2)
    return damper_node


def auto_balance_network_dampers(
    system: VentSystem,
    nodes: list[NetworkNode],
    segments: list[DuctSegment],
    target_imbalance_pct: float = 5.0,
    auto_insert_missing: bool = True,
    terminals_by_id: dict[int, TerminalCatalogItem] | None = None,
    fittings_by_id: dict[int, FittingCatalogItem] | None = None,
    silencers_by_id: dict[int, SilencerCatalogItem] | None = None,
    on_save_node: Callable[[NetworkNode], object] | None = None,
    on_save_segment: Callable[[DuctSegment], object] | None = None,
) -> tuple[NetworkAeroResult, list[DamperBalanceRow]]:
    """Calculate exact throttle damper angles (0..82 deg) to balance all branches <= target_imbalance_pct."""
    terminals_by_id = terminals_by_id or {}
    fittings_by_id = fittings_by_id or {}
    silencers_by_id = silencers_by_id or {}

    # 1. Open all dampers in this system to 0 deg to find true unthrottled main ring
    sys_dampers = [
        n for n in nodes
        if n.system_id == system.id and n.node_type == NodeType.DAMPER
    ]
    for d in sys_dampers:
        d.damper_angle_deg = 0.0
        if on_save_node is not None:
            on_save_node(d)

    base_aero = calculate_network_aerodynamics(
        system=system,
        nodes=nodes,
        segments=segments,
        terminals_by_id=terminals_by_id,
        fittings_by_id=fittings_by_id,
        auto_distribute_flows=True,
        silencers_by_id=silencers_by_id,
    )
    if len(base_aero.branches) <= 1:
        return base_aero, []

    main_branch = next((b for b in base_aero.branches if b.is_main_ring), base_aero.branches[0])
    main_seg_set = set(main_branch.segment_ids)

    # Count how many branches use each segment so a damper placed/tuned on a branch only affects that branch
    seg_branch_usage: dict[int, int] = defaultdict(int)
    for b in base_aero.branches:
        for sid in b.segment_ids:
            seg_branch_usage[sid] += 1

    nodes_by_id = {n.id: n for n in nodes if n.id is not None}
    segs_by_id = {s.id: s for s in segments if s.id is not None and s.system_id == system.id}
    damper_counter = sum(1 for n in nodes if n.system_id == system.id and n.node_type == NodeType.DAMPER)

    branch_damper_map: dict[int, tuple[NetworkNode, DuctSegment, bool]] = {}

    # 2. Match or auto-insert a dedicated damper on each unbalanced branch
    for b in base_aero.branches:
        if b.is_main_ring or b.imbalance_pct <= target_imbalance_pct:
            continue
        unique_sids = [sid for sid in b.segment_ids if sid not in main_seg_set and seg_branch_usage[sid] == 1]
        if not unique_sids:
            unique_sids = [sid for sid in b.segment_ids if sid not in main_seg_set]
        found_pair: tuple[NetworkNode, DuctSegment] | None = None
        for sid in unique_sids:
            seg = segs_by_id.get(sid)
            if seg is None:
                continue
            for nid in (seg.start_node_id, seg.end_node_id):
                nd = nodes_by_id.get(nid)
                if nd is not None and nd.node_type == NodeType.DAMPER:
                    found_pair = (nd, seg)
                    break
            if found_pair is not None:
                break

        if found_pair is not None:
            branch_damper_map[b.terminal_node_id] = (found_pair[0], found_pair[1], False)
        elif auto_insert_missing and unique_sids:
            # Pick longest eligible unique segment on this branch
            cand_segs = [segs_by_id[sid] for sid in unique_sids if sid in segs_by_id and segs_by_id[sid].length_mm >= 260.0]
            if cand_segs:
                best_seg = max(cand_segs, key=lambda s: s.length_mm)
                damper_counter += 1
                inserted = _insert_damper_on_segment(
                    best_seg,
                    nodes,
                    segments,
                    damper_counter,
                    on_save_node=on_save_node,
                    on_save_segment=on_save_segment,
                )
                if inserted is not None and inserted.id is not None:
                    nodes_by_id[inserted.id] = inserted
                    segs_by_id = {s.id: s for s in segments if s.id is not None and s.system_id == system.id}
                    branch_damper_map[b.terminal_node_id] = (inserted, best_seg, True)

    # Re-evaluate baseline after any damper insertions (at 0 deg open)
    base_aero = calculate_network_aerodynamics(
        system=system,
        nodes=nodes,
        segments=segments,
        terminals_by_id=terminals_by_id,
        fittings_by_id=fittings_by_id,
        auto_distribute_flows=True,
        silencers_by_id=silencers_by_id,
    )
    main_ring_target_pa = max((b.total_loss_pa for b in base_aero.branches), default=0.0)
    base_branch_by_term = {b.terminal_node_id: b for b in base_aero.branches}

    # 3. Binary-search exact damper angle for each branch
    for term_nid, (damper_node, _seg, _ins) in branch_damper_map.items():
        b0 = base_branch_by_term.get(term_nid)
        if b0 is None:
            continue
        need_drop = main_ring_target_pa - b0.total_loss_pa
        if need_drop <= 0.5:
            continue
        lo, hi = 0.0, 82.0
        for _ in range(22):
            mid = (lo + hi) / 2.0
            damper_node.damper_angle_deg = mid
            probe = calculate_network_aerodynamics(
                system=system,
                nodes=nodes,
                segments=segments,
                terminals_by_id=terminals_by_id,
                fittings_by_id=fittings_by_id,
                auto_distribute_flows=False,
                silencers_by_id=silencers_by_id,
            )
            pb = next((x for x in probe.branches if x.terminal_node_id == term_nid), None)
            if pb is None:
                break
            if pb.total_loss_pa < main_ring_target_pa:
                lo = mid
            else:
                hi = mid
        damper_node.damper_angle_deg = round((lo + hi) / 2.0, 1)
        if on_save_node is not None:
            on_save_node(damper_node)

    final_aero = calculate_network_aerodynamics(
        system=system,
        nodes=nodes,
        segments=segments,
        terminals_by_id=terminals_by_id,
        fittings_by_id=fittings_by_id,
        auto_distribute_flows=True,
        silencers_by_id=silencers_by_id,
    )

    rows: list[DamperBalanceRow] = []
    for b in final_aero.branches:
        info = branch_damper_map.get(b.terminal_node_id)
        b_init = base_branch_by_term.get(b.terminal_node_id, b)
        target_drop = max(0.0, round(main_ring_target_pa - b_init.total_loss_pa, 1))
        if info is not None:
            d_node, d_seg, auto_ins = info
            ang = round(float(d_node.damper_angle_deg), 1)
            rows.append(
                DamperBalanceRow(
                    branch_id=b.branch_id,
                    terminal_label=b.terminal_label,
                    damper_node_id=d_node.id,
                    damper_label=d_node.label or f"ДК#{d_node.id}",
                    section_text=d_seg.section_label,
                    flow_m3h=round(d_seg.flow_m3h, 1),
                    target_drop_pa=target_drop,
                    angle_deg=ang,
                    damper_zeta=calc_damper_zeta(ang),
                    branch_loss_after_pa=b.total_loss_pa,
                    imbalance_after_pct=b.imbalance_pct,
                    auto_inserted=auto_ins,
                )
            )
        else:
            last_seg = segs_by_id.get(b.segment_ids[-1]) if b.segment_ids else None
            rows.append(
                DamperBalanceRow(
                    branch_id=b.branch_id,
                    terminal_label=b.terminal_label,
                    damper_node_id=None,
                    damper_label="Главное кольцо (открыто)" if b.is_main_ring else "Не требуется",
                    section_text=last_seg.section_label if last_seg else "-",
                    flow_m3h=round(last_seg.flow_m3h, 1) if last_seg else 0.0,
                    target_drop_pa=target_drop,
                    angle_deg=0.0,
                    damper_zeta=0.0,
                    branch_loss_after_pa=b.total_loss_pa,
                    imbalance_after_pct=b.imbalance_pct,
                    auto_inserted=False,
                )
            )
    return final_aero, rows


@dataclass(slots=True)
class UnitThermalResult:
    node_id: int
    unit_label: str
    system_code: str
    flow_m3h: float
    t_outdoor_c: float
    t_after_recovery_c: float
    t_supply_target_c: float
    recovery_eff_pct: float
    recovered_heat_kw: float
    required_heater_kw: float


def calculate_unit_thermal_balance(
    unit: NetworkNode,
    flow_m3h: float,
    outdoor_winter_temp_c: float = -26.0,
    indoor_temp_c: float = 20.0,
    supply_target_temp_c: float = 20.0,
) -> UnitThermalResult:
    """Calculate winter heat recovery (kW) and required air heater capacity (kW) per SP 60.13330."""
    q = max(0.0, float(flow_m3h))
    eta = float(unit.recovery_eff_pct) if unit.node_type == NodeType.ERV else 0.0
    eta = max(0.0, min(95.0, eta))

    if eta > 0.0 and indoor_temp_c > outdoor_winter_temp_c:
        t_after_rec = outdoor_winter_temp_c + (eta / 100.0) * (indoor_temp_c - outdoor_winter_temp_c)
    else:
        t_after_rec = outdoor_winter_temp_c

    q_rec_kw = max(0.0, AIR_VOLUMETRIC_HEAT_FACTOR_KW * q * (t_after_rec - outdoor_winter_temp_c))
    q_heat_kw = max(0.0, AIR_VOLUMETRIC_HEAT_FACTOR_KW * q * (supply_target_temp_c - t_after_rec))

    return UnitThermalResult(
        node_id=unit.id or 0,
        unit_label=unit.label or ("ПВУ" if unit.node_type == NodeType.ERV else "ПУ"),
        system_code="",
        flow_m3h=round(q, 1),
        t_outdoor_c=round(outdoor_winter_temp_c, 1),
        t_after_recovery_c=round(t_after_rec, 1),
        t_supply_target_c=round(supply_target_temp_c, 1),
        recovery_eff_pct=round(eta, 1),
        recovered_heat_kw=round(q_rec_kw, 2),
        required_heater_kw=round(q_heat_kw, 2),
    )


def build_systems_schedule(
    project: ProjectData,
    catalog_repo: CatalogRepository | None = None,
    update_unit_heater_kw: bool = False,
) -> list[SystemScheduleRow]:
    """Build GOST 21.602-2016 'Характеристика отопительно-вентиляционных систем' rows."""
    terms = (
        {t.id: t for t in catalog_repo.list_terminals() if t.id is not None}
        if catalog_repo
        else {}
    )
    fittings = (
        {f.id: f for f in catalog_repo.list_fittings() if f.id is not None}
        if catalog_repo
        else {}
    )
    silencers = (
        {s.id: s for s in catalog_repo.list_silencers() if s.id is not None}
        if catalog_repo
        else {}
    )
    fans_by_id: dict[int, FanCatalogItem] = (
        {f.id: f for f in catalog_repo.list_fans() if f.id is not None}
        if catalog_repo
        else {}
    )
    rooms_by_id = {r.id: r for r in project.rooms if r.id is not None}

    t_out = float(project.meta.outdoor_winter_temp_c)
    t_in = float(project.meta.indoor_temp_c)
    t_sup = float(project.meta.supply_target_temp_c)

    schedule: list[SystemScheduleRow] = []
    for sys_obj in project.systems:
        sys_nodes = [
            n for n in project.nodes
            if n.system_id == sys_obj.id or n.exhaust_system_id == sys_obj.id
        ]
        sys_segs = [s for s in project.segments if s.system_id == sys_obj.id]
        if sys_nodes and sys_segs:
            aero = calculate_network_aerodynamics(
                system=sys_obj,
                nodes=sys_nodes,
                segments=sys_segs,
                terminals_by_id=terms,
                fittings_by_id=fittings,
                silencers_by_id=silencers,
            )
            flow = aero.total_flow_m3h
            pressure = aero.main_ring_loss_pa
        else:
            flow = 0.0
            pressure = 0.0

        # Served rooms list
        served_room_names: list[str] = []
        seen_rids: set[int] = set()
        for n in sys_nodes:
            if n.room_id is not None and n.room_id in rooms_by_id and n.room_id not in seen_rids:
                if n.node_type in UNIT_NODE_TYPES:
                    continue
                seen_rids.add(n.room_id)
                rm = rooms_by_id[n.room_id]
                served_room_names.append(f"{rm.number} {rm.name}".strip())
        served_str = ", ".join(served_room_names) if served_room_names else "По плану"

        # Equipment / fan identification
        unit_node = next((n for n in sys_nodes if n.node_type in UNIT_NODE_TYPES), None)
        fan_node = next(
            (
                n
                for n in sys_nodes
                if n.node_type in (NodeType.FAN, NodeType.RADIAL_FAN) and n.system_id == sys_obj.id
            ),
            None,
        )
        fan_cat: FanCatalogItem | None = None
        if fan_node is not None and fan_node.fan_catalog_id in fans_by_id:
            fan_cat = fans_by_id[fan_node.fan_catalog_id]  # type: ignore[index]
        elif sys_obj.fan_catalog_id in fans_by_id:
            fan_cat = fans_by_id[sys_obj.fan_catalog_id]  # type: ignore[index]

        fan_power_kw = round((fan_cat.power_w / 1000.0), 2) if fan_cat is not None else 0.0

        if unit_node is not None:
            u_kind = "ПВУ с рекуперацией" if unit_node.node_type == NodeType.ERV else "Приточная установка"
            equip_name = f"{u_kind} {unit_node.label}".strip()
        elif fan_node is not None and fan_node.node_type == NodeType.RADIAL_FAN:
            if fan_cat is not None:
                equip_name = f"Вентилятор радиальный {fan_cat.model_name}"
            else:
                equip_name = (
                    f"Вентилятор радиальный (улитка) {fan_node.label or sys_obj.code} "
                    f"({fan_node.inlet_section_label}→↑{fan_node.outlet_section_label})"
                )
        elif fan_cat is not None:
            equip_name = f"Вентилятор {fan_cat.model_name}"
        elif fan_node is not None:
            equip_name = f"Вентилятор {fan_node.label or sys_obj.code}"
        else:
            equip_name = "Естеств. / по расчёту"

        rec_info = "—"
        rec_kw = 0.0
        heat_info = "—"
        heat_kw = 0.0
        heat_dp = 0.0

        if unit_node is not None and sys_obj.system_type == SystemType.SUPPLY:
            th = calculate_unit_thermal_balance(
                unit_node,
                flow_m3h=flow,
                outdoor_winter_temp_c=t_out,
                indoor_temp_c=t_in,
                supply_target_temp_c=t_sup,
            )
            if unit_node.node_type == NodeType.ERV:
                rec_kw = th.recovered_heat_kw
                rec_info = f"η={th.recovery_eff_pct:g}%, {t_out:g}→{th.t_after_recovery_c:+.1f} °C ({rec_kw:.2f} кВт)"
            if unit_node.heater_enabled:
                if update_unit_heater_kw or unit_node.heater_power_kw <= 0.0:
                    unit_node.heater_power_kw = th.required_heater_kw
                heat_kw = round(
                    unit_node.heater_power_kw if unit_node.heater_power_kw > 0 else th.required_heater_kw,
                    2,
                )
                heat_dp = float(unit_node.heater_loss_pa)
                htype = "Водяной" if unit_node.heater_type == HeaterType.WATER else "Электрический"
                heat_info = (
                    f"{htype}, {th.t_after_recovery_c:+.1f}→{t_sup:+.0f} °C, "
                    f"Qрасч={th.required_heater_kw:.2f} кВт"
                )
        elif unit_node is not None and sys_obj.system_type == SystemType.EXHAUST and unit_node.node_type == NodeType.ERV:
            rec_info = f"Через рекуператор ПВУ (η={unit_node.recovery_eff_pct:g}%)"

        schedule.append(
            SystemScheduleRow(
                system_code=sys_obj.code,
                system_name=sys_obj.name,
                system_type_label="Приточная" if sys_obj.system_type == SystemType.SUPPLY else "Вытяжная",
                served_rooms=served_str,
                unit_or_fan_name=equip_name,
                flow_m3h=round(flow, 0),
                pressure_pa=round(pressure, 1),
                fan_power_kw=fan_power_kw,
                recovery_info=rec_info,
                recovered_heat_kw=rec_kw,
                heater_info=heat_info,
                heater_power_kw=heat_kw,
                heater_loss_pa=round(heat_dp, 0),
            )
        )
    return schedule
