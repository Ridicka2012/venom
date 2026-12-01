"""Smart duct routing logic: automatic elbow, reducer, and tee insertion."""
from __future__ import annotations
import math
from dataclasses import dataclass
from hvac_cad.config import DEFAULT_STEEL_ROUGHNESS_MM
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.arktos_data import elbow_length_mm, reducer_length_mm
from hvac_cad.domain.catalog_models import FittingCatalogItem
from hvac_cad.domain.enums import DuctShape, FittingKind, NodeType
from hvac_cad.domain.project_models import DuctSegment, NetworkNode
from hvac_cad.gui.scene.geometry import calc_segment_length_mm

# Зазор между торцом колена и началом перехода (мм)
REDUCER_GAP_MM = 50.0


@dataclass(slots=True)
class SmartStepResult:
    """Result of extending a duct polyline from start_node to target point."""
    new_nodes: list[NetworkNode]
    updated_nodes: list[NetworkNode]
    new_segments: list[DuctSegment]
    end_node: NetworkNode
    inserted_elbow: FittingCatalogItem | None = None
    inserted_reducer: FittingCatalogItem | None = None
def detect_turn_angle_deg(
    p_prev: tuple[float, float],
    p_curr: tuple[float, float],
    p_next: tuple[float, float],
) -> float:
    """Compute deflection angle in degrees between incoming (p_prev->p_curr) and outgoing (p_curr->p_next) vectors."""
    v1x = p_curr[0] - p_prev[0]
    v1y = p_curr[1] - p_prev[1]
    v2x = p_next[0] - p_curr[0]
    v2y = p_next[1] - p_curr[1]
    n1 = math.hypot(v1x, v1y)
    n2 = math.hypot(v2x, v2y)
    if n1 < 1e-6 or n2 < 1e-6:
        return 0.0
    cos_a = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (n1 * n2)))
    return math.degrees(math.acos(cos_a))
_ELBOW_KIND_BY_ANGLE: tuple[tuple[float, FittingKind], ...] = (
    (15.0, FittingKind.ELBOW_15),
    (30.0, FittingKind.ELBOW_30),
    (45.0, FittingKind.ELBOW_45),
    (60.0, FittingKind.ELBOW_60),
    (90.0, FittingKind.ELBOW_90),
)


def resolve_elbow_fitting(
    turn_angle_deg: float,
    diameter_mm: int,
    catalog_repo: CatalogRepository | None,
) -> FittingCatalogItem | None:
    """Find matching 15°/30°/45°/60°/90° elbow in catalog for the given turn angle and diameter."""
    if catalog_repo is None or turn_angle_deg < 7.5:
        return None
    kind = min(_ELBOW_KIND_BY_ANGLE, key=lambda pair: abs(turn_angle_deg - pair[0]))[1]
    items = catalog_repo.list_fittings(kind=kind, diameter_mm=diameter_mm)
    return items[0] if items else None
def resolve_reducer_fitting(
    d1_mm: int,
    d2_mm: int,
    catalog_repo: CatalogRepository | None,
) -> FittingCatalogItem | None:
    """Find matching concentric reducer in catalog when diameter changes."""
    if catalog_repo is None or d1_mm == d2_mm:
        return None
    return catalog_repo.find_reducer(d1_mm, d2_mm)
def reducer_offset_mm(
    total_len_mm: float,
    reducer_len_mm: float,
    elbow_trim_mm: float,
) -> float:
    """Расстояние от начального узла до центра перехода, вставленного на участке.

    Переход (его длина по каталогу) не должен налезать на колено у начального узла.
    Если участок слишком короткий, переход ставится в его середину.
    """
    offset = elbow_trim_mm + reducer_len_mm / 2.0 + REDUCER_GAP_MM
    if offset > total_len_mm * 0.6:
        offset = total_len_mm * 0.5
    return offset
def plan_smart_extension(
    system_id: int,
    prev_node: NetworkNode | None,
    start_node: NetworkNode,
    prev_diameter_mm: int | None,
    target_xy_mm: tuple[float, float],
    new_diameter_mm: int,
    existing_end_node: NetworkNode | None = None,
    catalog_repo: CatalogRepository | None = None,
    prev_duct_shape: DuctShape = DuctShape.ROUND,
    prev_rect_width_mm: int = 200,
    prev_rect_height_mm: int = 100,
    new_duct_shape: DuctShape = DuctShape.ROUND,
    new_rect_width_mm: int = 200,
    new_rect_height_mm: int = 100,
) -> SmartStepResult:
    """Compute nodes and segments for a smart duct step:
    1. Turn >= 15° at start_node -> promotes start_node to ELBOW and links catalog elbow.
    2. Section change (round<->rect or diameter/width/height change):
       - Straight continuation -> promotes start_node to REDUCER and links catalog reducer.
       - Combined turn + section change -> keeps ELBOW at start_node and inserts an extra
         REDUCER node after the elbow (distance depends on elbow and reducer catalog lengths).
    """
    new_nodes: list[NetworkNode] = []
    updated_nodes: list[NetworkNode] = []
    new_segments: list[DuctSegment] = []
    inserted_elbow: FittingCatalogItem | None = None
    inserted_reducer: FittingCatalogItem | None = None
    total_len = calc_segment_length_mm((start_node.x_mm, start_node.y_mm), target_xy_mm)
    if total_len < 10.0:
        raise ValueError("Segment length is too small.")
    turn_angle = 0.0
    if prev_node is not None:
        turn_angle = detect_turn_angle_deg(
            (prev_node.x_mm, prev_node.y_mm),
            (start_node.x_mm, start_node.y_mm),
            target_xy_mm,
        )
    is_turn = prev_node is not None and turn_angle >= 10.0
    prev_sig = (
        None
        if prev_diameter_mm is None
        else (
            ("rect", int(prev_rect_width_mm), int(prev_rect_height_mm))
            if prev_duct_shape == DuctShape.RECT
            else ("round", int(prev_diameter_mm), int(prev_diameter_mm))
        )
    )
    new_sig = (
        ("rect", int(new_rect_width_mm), int(new_rect_height_mm))
        if new_duct_shape == DuctShape.RECT
        else ("round", int(new_diameter_mm), int(new_diameter_mm))
    )
    is_diam_change = prev_sig is not None and prev_sig != new_sig
    prev_w = int(prev_rect_width_mm) if prev_duct_shape == DuctShape.RECT else int(prev_diameter_mm or new_diameter_mm)
    new_w = int(new_rect_width_mm) if new_duct_shape == DuctShape.RECT else int(new_diameter_mm)
    # Promote start_node if it was a plain OPEN_END
    if is_turn and start_node.node_type in (NodeType.OPEN_END, NodeType.ELBOW):
        start_node.node_type = NodeType.ELBOW
        elbow_diam = prev_diameter_mm if prev_diameter_mm is not None else new_diameter_mm
        if prev_duct_shape == DuctShape.ROUND:
            inserted_elbow = resolve_elbow_fitting(turn_angle, elbow_diam, catalog_repo)
        if inserted_elbow is not None:
            start_node.fitting_catalog_id = inserted_elbow.id
        start_node.rotation_deg = round(turn_angle, 1)
        updated_nodes.append(start_node)
    # Resolve end node
    if existing_end_node is not None:
        end_node = existing_end_node
        if end_node.node_type == NodeType.OPEN_END:
            end_node.node_type = NodeType.JUNCTION
            tee_items = (
                catalog_repo.list_fittings(FittingKind.TEE, new_diameter_mm)
                if (catalog_repo and new_duct_shape == DuctShape.ROUND)
                else []
            )
            if tee_items:
                end_node.fitting_catalog_id = tee_items[0].id
            updated_nodes.append(end_node)
    else:
        end_node = NetworkNode(
            system_id=system_id,
            node_type=NodeType.OPEN_END,
            x_mm=target_xy_mm[0],
            y_mm=target_xy_mm[1],
        )
        new_nodes.append(end_node)
    # Case A: section change WITHOUT turn -> start_node becomes REDUCER (if not FAN/JUNCTION)
    if is_diam_change and not is_turn and start_node.node_type in (NodeType.OPEN_END, NodeType.REDUCER):
        start_node.node_type = NodeType.REDUCER
        if prev_duct_shape == DuctShape.ROUND and new_duct_shape == DuctShape.ROUND:
            inserted_reducer = resolve_reducer_fitting(prev_diameter_mm, new_diameter_mm, catalog_repo)  # type: ignore[arg-type]
        if inserted_reducer is not None:
            start_node.fitting_catalog_id = inserted_reducer.id
        updated_nodes.append(start_node)
        new_segments.append(
            DuctSegment(
                system_id=system_id,
                start_node_id=start_node.id or 0,
                end_node_id=end_node.id or 0,
                diameter_mm=new_diameter_mm,
                length_mm=round(total_len, 1),
                roughness_mm=DEFAULT_STEEL_ROUGHNESS_MM,
                duct_shape=new_duct_shape,
                rect_width_mm=new_rect_width_mm,
                rect_height_mm=new_rect_height_mm,
            )
        )
        return SmartStepResult(
            new_nodes=new_nodes,
            updated_nodes=updated_nodes,
            new_segments=new_segments,
            end_node=end_node,
            inserted_elbow=inserted_elbow,
            inserted_reducer=inserted_reducer,
        )
    # Case B: BOTH turn AND section change (or section change after FAN/JUNCTION) -> insert REDUCER node
    if is_diam_change and total_len >= 120.0:
        assert prev_diameter_mm is not None
        if prev_duct_shape == DuctShape.ROUND and new_duct_shape == DuctShape.ROUND:
            inserted_reducer = resolve_reducer_fitting(prev_diameter_mm, new_diameter_mm, catalog_repo)
        reducer_len, _found = reducer_length_mm(prev_w, new_w) if prev_w != new_w else (150.0, False)
        elbow_trim = elbow_length_mm(turn_angle, prev_w) if is_turn else 0.0
        offset = reducer_offset_mm(total_len, reducer_len, elbow_trim)
        ux = (target_xy_mm[0] - start_node.x_mm) / total_len
        uy = (target_xy_mm[1] - start_node.y_mm) / total_len
        red_node = NetworkNode(
            system_id=system_id,
            node_type=NodeType.REDUCER,
            x_mm=round(start_node.x_mm + ux * offset, 2),
            y_mm=round(start_node.y_mm + uy * offset, 2),
            fitting_catalog_id=inserted_reducer.id if inserted_reducer else None,
        )
        new_nodes.append(red_node)
        # Two segments: [start -> reducer @ prev_section] and [reducer -> end @ new_section]
        new_segments.append(
            DuctSegment(
                system_id=system_id,
                start_node_id=start_node.id or 0,
                end_node_id=0,  # resolved after saving red_node
                diameter_mm=prev_diameter_mm,
                length_mm=round(offset, 1),
                roughness_mm=DEFAULT_STEEL_ROUGHNESS_MM,
                duct_shape=prev_duct_shape,
                rect_width_mm=prev_rect_width_mm,
                rect_height_mm=prev_rect_height_mm,
            )
        )
        new_segments.append(
            DuctSegment(
                system_id=system_id,
                start_node_id=0,  # resolved after saving red_node
                end_node_id=end_node.id or 0,
                diameter_mm=new_diameter_mm,
                length_mm=round(total_len - offset, 1),
                roughness_mm=DEFAULT_STEEL_ROUGHNESS_MM,
                duct_shape=new_duct_shape,
                rect_width_mm=new_rect_width_mm,
                rect_height_mm=new_rect_height_mm,
            )
        )
        return SmartStepResult(
            new_nodes=new_nodes,
            updated_nodes=updated_nodes,
            new_segments=new_segments,
            end_node=end_node,
            inserted_elbow=inserted_elbow,
            inserted_reducer=inserted_reducer,
        )
    # Case C: normal single segment
    new_segments.append(
        DuctSegment(
            system_id=system_id,
            start_node_id=start_node.id or 0,
            end_node_id=end_node.id or 0,
            diameter_mm=new_diameter_mm,
            length_mm=round(total_len, 1),
            roughness_mm=DEFAULT_STEEL_ROUGHNESS_MM,
            duct_shape=new_duct_shape,
            rect_width_mm=new_rect_width_mm,
            rect_height_mm=new_rect_height_mm,
        )
    )
    return SmartStepResult(
        new_nodes=new_nodes,
        updated_nodes=updated_nodes,
        new_segments=new_segments,
        end_node=end_node,
        inserted_elbow=inserted_elbow,
        inserted_reducer=inserted_reducer,
    )
def project_point_onto_segment(
    pt_mm: tuple[float, float],
    a_mm: tuple[float, float],
    b_mm: tuple[float, float],
) -> tuple[tuple[float, float], float]:
    """Return closest point on segment AB to `pt_mm` and Euclidean distance in mm."""
    vx = b_mm[0] - a_mm[0]
    vy = b_mm[1] - a_mm[1]
    seg_len2 = vx * vx + vy * vy
    if seg_len2 < 1e-6:
        return (a_mm, math.hypot(pt_mm[0] - a_mm[0], pt_mm[1] - a_mm[1]))
    t = ((pt_mm[0] - a_mm[0]) * vx + (pt_mm[1] - a_mm[1]) * vy) / seg_len2
    t = max(0.05, min(0.95, t))  # Keep split away from endpoints
    proj = (round(a_mm[0] + t * vx, 2), round(a_mm[1] + t * vy, 2))
    dist = math.hypot(pt_mm[0] - proj[0], pt_mm[1] - proj[1])
    return (proj, dist)
