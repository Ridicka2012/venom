"""Единый расчёт выносных сносок по ГОСТ для всех элементов сети (кроме воздуховодов).

Модуль не зависит от Qt и используется одновременно:
- на интерактивном плане (gui/scene/items.py, plan_scene.py),
- при экспорте в векторный PDF и растровый PNG (export/pdf_exporter.py),
- при экспорте в DXF (export/dxf_exporter.py).
"""
from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from hvac_cad.config import STANDARD_ELBOW_ANGLES_DEG
from hvac_cad.domain.catalog_models import (
    FanCatalogItem,
    SilencerCatalogItem,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import (
    BOX_NODE_TYPES,
    UNIT_NODE_TYPES,
    NodeType,
    SystemType,
    TerminalKind,
)
from hvac_cad.domain.project_models import DuctSegment, NetworkNode, ProjectData
from hvac_cad.export.silencers import SilencerGeometry
from hvac_cad.gui.scene.box_geometry import box_rect, segment_end_points

Point = tuple[float, float]


@dataclass(slots=True)
class CalloutSpec:
    """Описание сноски узла до раскладки полок."""

    node_id: int
    system_id: int
    anchor: Point          # точка на контуре элемента (мм плана, Y вниз)
    preferred_dir: Point   # предпочтительное направление выноски (единичный вектор, Y вниз)
    text: str


@dataclass(slots=True)
class PlacedCallout:
    """Готовая геометрия сноски с разведёнными без наложений полками (мм плана, Y вниз)."""

    node_id: int
    system_id: int
    text: str
    p0: Point          # точка на элементе
    p1: Point          # излом ножки у полки
    p2: Point          # дальний конец полки
    shelf_left: float  # левый край полки (X начала текста), мм плана
    shelf_y: float     # координата Y полки, мм плана


def find_system_root_ids(nodes: list[NetworkNode], segments: list[DuctSegment]) -> set[int]:
    """ID корневых узлов систем (установки, вентиляторы или крайний вход беcвентиляторной ветки)."""
    roots: set[int] = set()
    sys_has_equip: set[int] = set()
    for n in nodes:
        if n.id is None:
            continue
        if n.node_type in UNIT_NODE_TYPES or n.node_type in (
            NodeType.FAN,
            NodeType.RADIAL_FAN,
            NodeType.COLLECTOR,
        ):
            roots.add(n.id)
            sys_has_equip.add(n.system_id)
            if n.exhaust_system_id is not None:
                sys_has_equip.add(n.exhaust_system_id)

    # Если в системе нет ни установки, ни вентилятора, ни коллектора, и в ней >= 2 узлов,
    # первый крайний OPEN_END считается началом магистрали, а не опуском в помещение.
    deg: dict[int, int] = defaultdict(int)
    for s in segments:
        deg[s.start_node_id] += 1
        deg[s.end_node_id] += 1
    by_sys: dict[int, list[NetworkNode]] = defaultdict(list)
    for n in nodes:
        if n.id is not None and deg.get(n.id, 0) > 0:
            by_sys[n.system_id].append(n)
    for sys_id, snodes in by_sys.items():
        if sys_id in sys_has_equip:
            continue
        open_deg1 = [
            n for n in snodes
            if n.id is not None and n.node_type == NodeType.OPEN_END and deg.get(n.id, 0) == 1
        ]
        if len(open_deg1) >= 2 and open_deg1[0].id is not None:
            roots.add(open_deg1[0].id)
    return roots


def is_auto_end_elbow_90(
    node: NetworkNode,
    incident_count: int,
    root_ids: set[int] | None = None,
) -> bool:
    """True, если на конце ветки автоматически ставится вертикальный отвод 90°."""
    if incident_count != 1:
        return False
    if node.node_type not in (NodeType.OPEN_END, NodeType.TERMINAL):
        return False
    if root_ids and node.id in root_ids:
        return False
    return bool(getattr(node, "end_elbow_90", True))


def _nearest_elbow_angle(angle_deg: float) -> int:
    return min((int(a) for a in STANDARD_ELBOW_ANGLES_DEG), key=lambda a: abs(float(a) - angle_deg))


def _seg_dir_from_node(
    node: NetworkNode,
    seg: DuctSegment,
    other: NetworkNode,
) -> Point:
    """Единичный вектор от узла node вдоль участка seg (с учётом портов оборудования)."""
    if node.node_type in BOX_NODE_TYPES or other.node_type in BOX_NODE_TYPES:
        a_pt, b_pt = segment_end_points(
            node if seg.start_node_id == node.id else other,
            other if seg.start_node_id == node.id else node,
            seg.start_port,
            seg.end_port,
        )
        p_self, p_far = (a_pt, b_pt) if seg.start_node_id == node.id else (b_pt, a_pt)
    else:
        p_self = (node.x_mm, node.y_mm)
        p_far = (other.x_mm, other.y_mm)
    dx = p_far[0] - p_self[0]
    dy = p_far[1] - p_self[1]
    ln = math.hypot(dx, dy)
    if ln < 1e-6:
        return (1.0, 0.0)
    return (dx / ln, dy / ln)


def _pick_collinear_pair(items: list[tuple[DuctSegment, NetworkNode, Point]]) -> tuple[int, int] | None:
    best_pair: tuple[int, int] | None = None
    best_key: tuple[float, float] | None = None
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            u1 = items[i][2]
            u2 = items[j][2]
            dot = u1[0] * u2[0] + u1[1] * u2[1]
            if dot > -0.90:
                continue
            key = (-max(items[i][0].diameter_mm, items[j][0].diameter_mm), dot)
            if best_key is None or key < best_key:
                best_key = key
                best_pair = (i, j)
    return best_pair


def build_callout_specs(
    project: ProjectData,
    catalog_repo=None,
    sil_geo: SilencerGeometry | None = None,
) -> list[CalloutSpec]:
    """Сформировать спецификации сносок для всех элементов проекта (кроме воздуховодов)."""
    fans_by_id: dict[int, FanCatalogItem] = {}
    terms_by_id: dict[int, TerminalCatalogItem] = {}
    sils_by_id: dict[int, SilencerCatalogItem] = {}
    if catalog_repo is not None:
        try:
            fans_by_id = {f.id: f for f in catalog_repo.list_fans() if f.id is not None}
            terms_by_id = {t.id: t for t in catalog_repo.list_terminals() if t.id is not None}
            sils_by_id = {s.id: s for s in catalog_repo.list_silencers() if s.id is not None}
        except Exception:
            pass

    if sil_geo is None:
        sil_geo = SilencerGeometry(project.nodes, project.segments, sils_by_id)

    systems_by_id = {s.id: s for s in project.systems if s.id is not None}
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}
    root_ids = find_system_root_ids(project.nodes, project.segments)

    incident: dict[int, list[tuple[DuctSegment, NetworkNode, Point]]] = defaultdict(list)
    for seg in project.segments:
        a = nodes_by_id.get(seg.start_node_id)
        b = nodes_by_id.get(seg.end_node_id)
        if a is None or b is None or a.id is None or b.id is None:
            continue
        incident[a.id].append((seg, b, _seg_dir_from_node(a, seg, b)))
        incident[b.id].append((seg, a, _seg_dir_from_node(b, seg, a)))

    specs: list[CalloutSpec] = []

    for node in project.nodes:
        if node.id is None:
            continue
        inc = incident.get(node.id, [])
        n_inc = len(inc)
        sys_obj = systems_by_id.get(node.system_id)
        default_up = -1.0 if (sys_obj is None or sys_obj.system_type == SystemType.SUPPLY) else 1.0

        # 1. Коробочное оборудование (ПВУ, приточная установка, коллектор, зонт)
        # имеет собственный заголовок над рамкой (ПВУ1, L=... м³/ч, η=...%) и не требует полки-выноски
        if node.node_type in BOX_NODE_TYPES:
            continue

        # 2. Шумоглушитель
        if node.node_type == NodeType.SILENCER:
            length_mm, diam_mm = sil_geo.dims(node)
            ux, uy = sil_geo.axis(node)
            nx, ny = -uy, ux
            if ny * default_up < 0:
                nx, ny = -nx, -ny
            hw = max(diam_mm * 1.3, diam_mm + 80.0) / 2.0
            anchor = (node.x_mm + nx * hw, node.y_mm + ny * hw)
            text = f"Шумоглушитель Ø{diam_mm:.0f}×{length_mm:.0f}"
            specs.append(CalloutSpec(node.id, node.system_id, anchor, (0.6, default_up), text))
            continue

        # 3. Дроссель-клапан
        if node.node_type == NodeType.DAMPER:
            lead_seg = max(inc, key=lambda x: x[0].area_m2)[0] if inc else None
            diam = lead_seg.plan_width_mm if lead_seg is not None else 160.0
            sec_lbl = lead_seg.section_label if lead_seg is not None else "Ø160"
            ux, uy = inc[0][2] if inc else (1.0, 0.0)
            nx, ny = -uy, ux
            if ny * default_up < 0:
                nx, ny = -nx, -ny
            hw = max(diam / 2.0 + 35.0, 70.0)
            anchor = (node.x_mm + nx * hw * 0.85, node.y_mm + ny * hw * 0.85)
            text = f"Дроссель {sec_lbl}"
            if node.damper_angle_deg > 0:
                text += f" ({node.damper_angle_deg:.0f}°)"
            specs.append(CalloutSpec(node.id, node.system_id, anchor, (0.7, default_up), text))
            continue

        # 4. Вентилятор
        if node.node_type == NodeType.FAN:
            fan = fans_by_id.get(node.fan_catalog_id) if node.fan_catalog_id is not None else None
            diam = (
                fan.connection_diameter_mm
                if fan is not None
                else max((s.diameter_mm for s, _, _ in inc), default=160)
            )
            if fan is not None:
                text = f"Вентилятор {fan.model_name} (Ø{diam})"
            else:
                lbl = f" {node.label}" if node.label else ""
                text = f"Вентилятор{lbl} Ø{diam}"
            if node.flow_m3h > 0:
                text += f", {node.flow_m3h:.0f} м³/ч"
            anchor = (node.x_mm, node.y_mm - 90.0 * (-default_up))
            specs.append(CalloutSpec(node.id, node.system_id, anchor, (0.7, default_up), text))
            continue

        # 5. Воздухораспределитель (диффузор / решётка / клапан)
        if node.node_type == NodeType.TERMINAL:
            term = terms_by_id.get(node.terminal_catalog_id) if node.terminal_catalog_id is not None else None
            diam = (
                term.connection_diameter_mm
                if term is not None
                else max((s.diameter_mm for s, _, _ in inc), default=160)
            )
            if term is not None:
                low_name = term.model_name.lower()
                has_kind_word = any(
                    w in low_name for w in ("диффузор", "анемостат", "решетк", "решётк", "клапан")
                )
                if has_kind_word:
                    base_name = term.model_name
                elif term.kind == TerminalKind.DIFFUSER:
                    base_name = f"Диффузор {term.model_name}"
                elif term.kind == TerminalKind.GRILLE:
                    base_name = f"Решётка {term.model_name}"
                else:
                    base_name = f"Клапан {term.model_name}"
                text = base_name if f"{diam}" in base_name else f"{base_name} Ø{diam}"
            else:
                text = f"Диффузор Ø{diam}"
            if is_auto_end_elbow_90(node, n_inc, root_ids):
                text += " + Отвод 90°"
            if node.flow_m3h > 0:
                text += f" ({node.flow_m3h:.0f} м³/ч)"
            out_dir = (-inc[0][2][0], -inc[0][2][1]) if inc else (0.7, -0.7)
            pdir = (out_dir[0] if abs(out_dir[0]) > 0.2 else 0.7, out_dir[1] if abs(out_dir[1]) > 0.2 else -0.7)
            specs.append(CalloutSpec(node.id, node.system_id, (node.x_mm, node.y_mm), pdir, text))
            continue

        # 6. Переход между сечениями (круглыми или прямоугольными)
        if node.node_type == NodeType.REDUCER and n_inc == 2:
            s0, s1 = inc[0][0], inc[1][0]
            if s0.section_signature != s1.section_signature:
                if s0.area_m2 >= s1.area_m2:
                    big_s, small_s = s0, s1
                else:
                    big_s, small_s = s1, s0
                big_w = max(big_s.plan_width_mm, small_s.plan_width_mm)
                ux, uy = inc[0][2]
                nx, ny = -uy, ux
                if ny * default_up < 0:
                    nx, ny = -nx, -ny
                anchor = (node.x_mm + nx * (big_w * 0.35), node.y_mm + ny * (big_w * 0.35))
                text = f"Переход {big_s.section_label}/{small_s.section_label}"
                specs.append(CalloutSpec(node.id, node.system_id, anchor, (0.7, default_up), text))
            continue

        # 7. Крестовина (>= 4 участков или явный CROSS)
        if node.node_type == NodeType.CROSS or n_inc >= 4:
            if n_inc >= 3:
                pair = _pick_collinear_pair(inc)
                if pair is not None:
                    main_seg = max((inc[pair[0]][0], inc[pair[1]][0]), key=lambda s: s.area_m2)
                    branch_segs = sorted(
                        (inc[k][0] for k in range(n_inc) if k not in pair),
                        key=lambda s: s.area_m2,
                        reverse=True,
                    )
                else:
                    all_s = sorted((s for s, _, _ in inc), key=lambda s: s.area_m2, reverse=True)
                    main_seg = all_s[0]
                    branch_segs = [all_s[-1]]
                if not branch_segs:
                    branch_segs = [main_seg]
                b_labels = list(dict.fromkeys(s.section_label for s in branch_segs))
                b_txt = b_labels[0] if len(b_labels) == 1 else f"{b_labels[0]}·{b_labels[-1]}"
                text = f"Крестовина {main_seg.section_label}/{b_txt}"
                specs.append(CalloutSpec(node.id, node.system_id, (node.x_mm, node.y_mm), (0.7, default_up), text))
            continue

        # 8. Тройник (3 участка)
        if n_inc == 3:
            pair = _pick_collinear_pair(inc)
            if pair is not None:
                main_seg = max((inc[pair[0]][0], inc[pair[1]][0]), key=lambda s: s.area_m2)
                b_idx = (set(range(3)) - {pair[0], pair[1]}).pop()
                branch_seg = inc[b_idx][0]
                b_dir = inc[b_idx][2]
                opp = (-b_dir[0], -b_dir[1])
                anchor = (
                    node.x_mm + opp[0] * (main_seg.plan_width_mm * 0.4),
                    node.y_mm + opp[1] * (main_seg.plan_width_mm * 0.4),
                )
                pdir = (opp[0] if abs(opp[0]) > 0.25 else 0.7, opp[1] if abs(opp[1]) > 0.25 else default_up)
            else:
                all_s = sorted((s for s, _, _ in inc), key=lambda s: s.area_m2, reverse=True)
                main_seg, branch_seg = all_s[0], all_s[-1]
                anchor = (node.x_mm, node.y_mm)
                pdir = (0.7, default_up)
            text = f"Тройник {main_seg.section_label}/{branch_seg.section_label}"
            specs.append(CalloutSpec(node.id, node.system_id, anchor, pdir, text))
            continue

        # 9. Отвод в плане (2 участка с поворотом >= 7.5°)
        if n_inc == 2 and node.node_type in (NodeType.ELBOW, NodeType.JUNCTION, NodeType.OPEN_END):
            u1 = inc[0][2]
            u2 = inc[1][2]
            dot = max(-1.0, min(1.0, u1[0] * u2[0] + u1[1] * u2[1]))
            turn_deg = 180.0 - math.degrees(math.acos(dot))
            if turn_deg >= 7.5:
                ang = _nearest_elbow_angle(turn_deg)
                lead_seg = max((inc[0][0], inc[1][0]), key=lambda s: s.area_m2)
                diam = lead_seg.plan_width_mm
                bx = -(u1[0] + u2[0])
                by = -(u1[1] + u2[1])
                bl = math.hypot(bx, by)
                if bl > 1e-6:
                    bx, by = bx / bl, by / bl
                else:
                    bx, by = -u1[1], u1[0]
                anchor = (node.x_mm + bx * (diam * 0.35), node.y_mm + by * (diam * 0.35))
                pdir = (bx if abs(bx) > 0.25 else 0.7, by if abs(by) > 0.25 else default_up)
                text = f"Отвод {ang}° {lead_seg.section_label}"
                specs.append(CalloutSpec(node.id, node.system_id, anchor, pdir, text))
            continue

        # 10. Конечная точка ветки OPEN_END (1 участок): авто-отвод 90° или заглушка
        if n_inc == 1 and node.node_type == NodeType.OPEN_END:
            if node.id in root_ids:
                continue
            lead_seg = inc[0][0]
            in_u = inc[0][2]
            out_u = (-in_u[0], -in_u[1])
            if is_auto_end_elbow_90(node, n_inc, root_ids):
                text = f"Отвод 90° {lead_seg.section_label}"
            else:
                text = f"Заглушка {lead_seg.section_label}"
            if node.flow_m3h > 0:
                text += f" ({node.flow_m3h:.0f} м³/ч)"
            pdir = (out_u[0] if abs(out_u[0]) > 0.25 else 0.7, out_u[1] if abs(out_u[1]) > 0.25 else -0.7)
            specs.append(CalloutSpec(node.id, node.system_id, (node.x_mm, node.y_mm), pdir, text))

    return specs


def box_obstacle_rects(
    project: ProjectData,
    header_pad_mm: float = 220.0,
) -> list[tuple[float, float, float, float]]:
    """Прямоугольники оборудования и осевых полос воздуховодов, куда не должны попадать полки сносок."""
    rects: list[tuple[float, float, float, float]] = []
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}
    for n in project.nodes:
        if n.node_type in BOX_NODE_TYPES:
            x0, y0, x1, y1 = box_rect(n)
            rects.append((x0 - 40.0, y0 - header_pad_mm, x1 + 40.0, y1 + 40.0))

    # Добавляем полосы горизонтальных и вертикальных воздуховодов, чтобы полки сносок
    # не ложились прямо поверх труб и не зажимались между двумя параллельными магистралями
    for seg in project.segments:
        a = nodes_by_id.get(seg.start_node_id)
        b = nodes_by_id.get(seg.end_node_id)
        if a is None or b is None:
            continue
        pa, pb = segment_end_points(a, b, seg.start_port, seg.end_port)
        dx = abs(pb[0] - pa[0])
        dy = abs(pb[1] - pa[1])
        r = max(seg.diameter_mm * 0.65, 75.0)
        if dy < 30.0 and dx > 120.0:
            rects.append((min(pa[0], pb[0]), min(pa[1], pb[1]) - r, max(pa[0], pb[0]), max(pa[1], pb[1]) + r))
        elif dx < 30.0 and dy > 120.0:
            rects.append((min(pa[0], pb[0]) - r, min(pa[1], pb[1]), max(pa[0], pb[0]) + r, max(pa[1], pb[1])))
    return rects


def place_callouts(
    specs: list[CalloutSpec],
    leader_len_mm: float,
    measure_shelf_mm: Callable[[str], float],
    row_height_mm: float,
    obstacle_rects: list[tuple[float, float, float, float]] | None = None,
) -> list[PlacedCallout]:
    """Разложить полки сносок в мировых координатах (мм плана, Y вниз) без взаимного наложения."""
    placed: list[PlacedCallout] = []
    occupied: list[tuple[float, float, float, float]] = list(obstacle_rects or [])

    # Сортируем слева направо и сверху вниз для устойчивого каскада полок
    ordered = sorted(specs, key=lambda s: (round(s.anchor[0] / 80.0), s.anchor[1], s.node_id))

    tiers = (1.0, 1.75, 2.5, 3.25, 4.1, 5.0)
    pad_x = row_height_mm * 0.45
    pad_y = row_height_mm * 0.25

    for spec in ordered:
        ax, ay = spec.anchor
        shelf_w = max(leader_len_mm * 0.8, measure_shelf_mm(spec.text))
        pref_x = 1.0 if spec.preferred_dir[0] >= -0.15 else -1.0
        pref_y = -1.0 if spec.preferred_dir[1] <= 0.10 else 1.0

        dir_pairs = [
            (pref_x, pref_y),
            (-pref_x, pref_y),
            (pref_x, -pref_y),
            (-pref_x, -pref_y),
        ]

        chosen: tuple[Point, Point, float, float, tuple[float, float, float, float]] | None = None
        fallback: tuple[Point, Point, float, float, tuple[float, float, float, float]] | None = None

        for tier in tiers:
            for dx_sign, dy_sign in dir_pairs:
                dx = dx_sign * leader_len_mm * (0.75 + 0.25 * tier)
                dy = dy_sign * leader_len_mm * tier
                p1 = (ax + dx, ay + dy)
                if dx_sign > 0:
                    p2 = (p1[0] + shelf_w, p1[1])
                    s_left = p1[0]
                    s_right = p2[0]
                else:
                    p2 = (p1[0] - shelf_w, p1[1])
                    s_left = p2[0]
                    s_right = p1[0]
                # Текст всегда располагается НАД полкой (при Y вниз это интервал [p1_y - row_h, p1_y])
                box = (
                    s_left - pad_x,
                    p1[1] - row_height_mm - pad_y,
                    s_right + pad_x,
                    p1[1] + pad_y * 0.8,
                )
                if fallback is None:
                    fallback = (p1, p2, s_left, p1[1], box)
                collision = any(
                    box[0] < ox1 and ox0 < box[2] and box[1] < oy1 and oy0 < box[3]
                    for ox0, oy0, ox1, oy1 in occupied
                )
                if not collision:
                    chosen = (p1, p2, s_left, p1[1], box)
                    break
            if chosen is not None:
                break

        p1, p2, s_left, s_y, box = chosen if chosen is not None else fallback  # type: ignore[misc]
        occupied.append(box)
        placed.append(
            PlacedCallout(
                node_id=spec.node_id,
                system_id=spec.system_id,
                text=spec.text,
                p0=spec.anchor,
                p1=p1,
                p2=p2,
                shelf_left=s_left,
                shelf_y=s_y,
            )
        )

    return placed
