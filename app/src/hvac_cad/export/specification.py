"""Equipment specification & room explication builders (GOST 21.110-2013 / SP 60.13330)."""
from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

from hvac_cad.calc import calculate_room_air_exchange
from hvac_cad.calc.aerodynamics import effective_segment_length_mm
from hvac_cad.config import (
    CATALOG_MANUFACTURER,
    STANDARD_DUCT_PIECE_LENGTH_MM,
    STANDARD_ELBOW_ANGLES_DEG,
)
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.arktos_data import (
    CROSS_DIMENSIONS_MM,
    reducer_length_mm,
    steel_thickness_mm,
    tee_dimensions_mm,
)
from hvac_cad.domain.duct_kinds import is_flexible_segment
from hvac_cad.domain.enums import (
    UNIT_NODE_TYPES,
    DischargeCapType,
    HeaterType,
    NodeType,
    UnitPort,
)
from hvac_cad.domain.project_models import ProjectData
from hvac_cad.export.callouts import find_system_root_ids, is_auto_end_elbow_90
from hvac_cad.gui.scene.box_geometry import box_size, segment_end_points

_NONSTANDARD = " (нестандартный)"


@dataclass(slots=True)
class SpecRow:
    pos: str
    name: str
    model: str
    manufacturer: str
    unit: str
    qty: float


@dataclass(slots=True)
class RoomExplicationRow:
    number: str
    name: str
    area_m2: float
    height_m: float
    volume_m3: float
    supply_m3h: float
    exhaust_m3h: float


def build_room_explication(project: ProjectData) -> list[RoomExplicationRow]:
    """Compute/collect room explication rows for drawing tables and Excel."""
    rows: list[RoomExplicationRow] = []
    for room in project.rooms:
        res = calculate_room_air_exchange(room, update_room=True)
        rows.append(
            RoomExplicationRow(
                number=room.number,
                name=room.name,
                area_m2=round(room.area_m2, 1),
                height_m=round(room.height_m, 2),
                volume_m3=round(res.volume_m3, 1),
                supply_m3h=round(res.required_supply_m3h, 0),
                exhaust_m3h=round(res.required_exhaust_m3h, 0),
            )
        )
    return rows


def _thickness_text(diameter_mm: float) -> str:
    return f"{steel_thickness_mm(int(diameter_mm)):.2f}".replace(".", ",")


def _unit_vector(x0: float, y0: float, x1: float, y1: float) -> tuple[float, float] | None:
    dx = x1 - x0
    dy = y1 - y0
    ln = math.hypot(dx, dy)
    if ln < 1e-9:
        return None
    return dx / ln, dy / ln


def _nearest_elbow_angle(turn_deg: float) -> int:
    best = int(STANDARD_ELBOW_ANGLES_DEG[0])
    best_diff = 1e9
    for a in STANDARD_ELBOW_ANGLES_DEG:
        diff = abs(float(a) - turn_deg)
        if diff < best_diff:
            best_diff = diff
            best = int(a)
    return best


def build_equipment_specification(
    project: ProjectData,
    catalog_repo: CatalogRepository | None = None,
) -> list[SpecRow]:
    """Aggregate equipment, silencers, ducts (m) and fittings (pcs) into GOST specification rows."""
    fans_by_id = (
        {f.id: f for f in catalog_repo.list_fans() if f.id is not None}
        if catalog_repo
        else {}
    )
    terms_by_id = (
        {t.id: t for t in catalog_repo.list_terminals() if t.id is not None}
        if catalog_repo
        else {}
    )
    silencers_by_id = (
        {s.id: s for s in catalog_repo.list_silencers() if s.id is not None}
        if catalog_repo
        else {}
    )
    nodes_by_id = {n.id: n for n in project.nodes if n.id is not None}

    spec_rows: list[SpecRow] = []
    pos_idx = 1

    # 1. Fans (from FAN and RADIAL_FAN nodes on plan, fallback to system fan_catalog_id)
    fan_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type == NodeType.FAN:
            flow_part = f", L={node.flow_m3h:g} м³/ч" if node.flow_m3h > 0 else ""
            if node.fan_catalog_id and node.fan_catalog_id in fans_by_id:
                f = fans_by_id[node.fan_catalog_id]
                key = (
                    f"Вентилятор канальный Ø{f.connection_diameter_mm}{flow_part}",
                    f.model_name,
                    f.manufacturer_name or "По каталогу",
                )
            else:
                model_lbl = f"L={node.flow_m3h:g} м³/ч" if node.flow_m3h > 0 else (node.label or "По расчёту")
                key = ("Вентилятор вентиляционной системы", model_lbl, "-")
            fan_counts[key] += 1
        elif node.node_type == NodeType.RADIAL_FAN:
            flow_part = f", L={node.flow_m3h:g} м³/ч" if node.flow_m3h > 0 else ""
            ports_part = f"всас {node.inlet_section_label}, выброс ↑ {node.outlet_section_label}"
            if node.fan_catalog_id and node.fan_catalog_id in fans_by_id:
                f = fans_by_id[node.fan_catalog_id]
                pwr_kw = round(f.power_w / 1000.0, 2)
                key = (
                    f"Вентилятор радиальный вытяжной (улитка, {ports_part}, N={pwr_kw:g} кВт{flow_part})",
                    f.model_name,
                    f.manufacturer_name or "По каталогу",
                )
            else:
                model_lbl = node.label or "ВР (улитка)"
                key = (
                    f"Вентилятор радиальный вытяжной (улитка, {ports_part}{flow_part})",
                    model_lbl,
                    "По проекту",
                )
            fan_counts[key] += 1
    if not fan_counts:
        for sys_obj in project.systems:
            if sys_obj.fan_catalog_id and sys_obj.fan_catalog_id in fans_by_id:
                f = fans_by_id[sys_obj.fan_catalog_id]
                key = (f"Вентилятор канальный Ø{f.connection_diameter_mm}", f.model_name, f.manufacturer_name or "По каталогу")
                fan_counts[key] += 1
    for (name, model, mfg), count in sorted(fan_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(count)))
        pos_idx += 1

    # 2. Air terminals (diffusers, grilles, valves)
    term_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type == NodeType.TERMINAL:
            if node.terminal_catalog_id and node.terminal_catalog_id in terms_by_id:
                t = terms_by_id[node.terminal_catalog_id]
                raw = t.model_name.strip()
                parts = raw.split()
                code_idx = next(
                    (
                        i
                        for i, tok in enumerate(parts)
                        if i > 0 and any(ch.isupper() or ch.isdigit() for ch in tok) and (
                            "-" in tok or tok.isupper()
                        )
                    ),
                    None,
                )
                if code_idx is not None:
                    desc_prefix = " ".join(parts[:code_idx])
                    short_code = " ".join(parts[code_idx:])
                    spec_name = f"{desc_prefix} Ø{t.connection_diameter_mm}"
                    spec_model = short_code
                else:
                    spec_name = f"Воздухораспределитель Ø{t.connection_diameter_mm}"
                    spec_model = raw
                key = (
                    spec_name,
                    spec_model,
                    t.manufacturer_name or CATALOG_MANUFACTURER,
                )
            else:
                key = ("Воздухораспределитель / решётка", node.label or "Типовой", "-")
            term_counts[key] += 1
    for (name, model, mfg), count in sorted(term_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(count)))
        pos_idx += 1

    # 2а. Вытяжные зонты (относятся к разделу вытяжных устройств / решёток, а не установок)
    umb_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type != NodeType.UMBRELLA:
            continue
        bw, bh = box_size(node)
        w = round(bw)
        h = round(bh)
        inc_u = [
            s
            for s in project.segments
            if s.start_node_id == node.id or s.end_node_id == node.id
        ]
        conn_d = max((int(s.diameter_mm) for s in inc_u), default=0)
        model = f"ЗВ-{w}×{h}-Ø{conn_d}" if conn_d > 0 else f"ЗВ-{w}×{h}"
        umb_counts[(f"Зонт вытяжной {w}×{h} мм", model, "По проекту")] += 1
    for (name, model, mfg), count in sorted(umb_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(count)))
        pos_idx += 1

    # 3. Silencers
    sil_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type != NodeType.SILENCER:
            continue
        sil = silencers_by_id.get(node.silencer_catalog_id) if node.silencer_catalog_id is not None else None
        if sil is not None:
            key = (
                f"Шумоглушитель трубчатый Ø{sil.connection_diameter_mm}, L={sil.length_mm} мм",
                sil.model_name,
                sil.manufacturer_name or "По каталогу",
            )
        else:
            key = ("Шумоглушитель круглый", node.label or "По сети", "-")
        sil_counts[key] += 1
    for (name, model, mfg), count in sorted(sil_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(count)))
        pos_idx += 1

    # ------------------------------------------------------------------
    # Топология: какие трубы подходят к каждому узлу
    # ------------------------------------------------------------------
    incident: dict[int, list] = defaultdict(list)  # node_id -> [(seg, other_node)]
    for seg in project.segments:
        a = nodes_by_id.get(seg.start_node_id)
        b = nodes_by_id.get(seg.end_node_id)
        if a is None or b is None:
            continue
        incident[a.id].append((seg, b))
        incident[b.id].append((seg, a))

    def is_fitting_node(node) -> bool:
        cnt = len(incident.get(node.id, []))
        if node.node_type in (NodeType.ELBOW, NodeType.REDUCER, NodeType.CROSS):
            return True
        if node.node_type == NodeType.JUNCTION and cnt >= 3:
            return True
        return False

    # Длины переходов (для обрезки труб)
    reducer_len: dict[int, float] = {}
    for node in project.nodes:
        if node.node_type != NodeType.REDUCER or node.id is None:
            continue
        inc_segs = [s for s, _o in incident.get(node.id, [])]
        if len(inc_segs) >= 2 and inc_segs[0].section_signature != inc_segs[1].section_signature:
            w_vals = sorted({int(round(s.plan_width_mm)) for s in inc_segs})
            if len(w_vals) >= 2:
                reducer_len[node.id] = float(reducer_length_mm(w_vals[-1], w_vals[0])[0])
            else:
                reducer_len[node.id] = 150.0

    # 4. Ducts in pieces (шт., стандартная длина прямого участка L=3,0 м), nipples (КН) and couplings (КМ)
    piece_mm = float(STANDARD_DUCT_PIECE_LENGTH_MM)
    duct_len_mm: dict[tuple[bool, str, int, int], float] = defaultdict(float)
    nipple_counts: dict[int, int] = defaultdict(int)
    coupling_counts: dict[int, int] = defaultdict(int)
    for seg in project.segments:
        a = nodes_by_id.get(seg.start_node_id)
        b = nodes_by_id.get(seg.end_node_id)
        flexible = is_flexible_segment(seg) and not seg.is_rect
        shape_key, s_a, s_b = seg.section_signature
        base = float(effective_segment_length_mm(seg, nodes_by_id, silencers_by_id))
        length = base
        if not flexible and base > 0:
            for node in (a, b):
                if node is not None and node.id in reducer_len:
                    length -= min(reducer_len[node.id] / 2.0, base * 0.9)
        length = max(0.0, length)
        duct_len_mm[(flexible, shape_key, s_a, s_b)] += length
        if flexible or seg.is_rect or a is None or b is None:
            continue
        diam = int(seg.diameter_mm)
        if length > 0:
            pieces = int(math.ceil(length / piece_mm - 1e-9))
            if pieces > 1:
                nipple_counts[diam] += pieces - 1
        if is_fitting_node(a) and is_fitting_node(b):
            coupling_counts[diam] += 1

    # Вертикальные участки выброса вверх для радиальных «улиток» (добавляем к длинам воздуховодов)
    for node in project.nodes:
        if node.node_type != NodeType.RADIAL_FAN or node.id is None:
            continue
        rise = max(0.0, float(node.vertical_rise_mm))
        if rise <= 0.0:
            continue
        dis_segs = [
            s
            for s, _o in incident.get(node.id, [])
            if (s.start_port if s.start_node_id == node.id else s.end_port) == UnitPort.DISCHARGE
        ]
        if not dis_segs:
            d_st = max(80, int(node.stack_diameter_mm))
            duct_len_mm[(False, "round", d_st, 0)] += rise
            pieces = int(math.ceil(rise / piece_mm - 1e-9))
            if pieces > 1:
                nipple_counts[d_st] += pieces - 1
        else:
            s_out = dis_segs[0]
            sh_k, sa, sb = s_out.section_signature
            duct_len_mm[(False, sh_k, sa, sb)] += rise
            if not s_out.is_rect:
                pieces = int(math.ceil(rise / piece_mm - 1e-9))
                if pieces > 1:
                    nipple_counts[int(s_out.diameter_mm)] += pieces - 1
    # Простое разделение круглой трубы узлом с двумя трубами одного диаметра — стык, нужен ниппель
    for node in project.nodes:
        if node.node_type != NodeType.JUNCTION or node.id is None:
            continue
        inc = incident.get(node.id, [])
        if len(inc) != 2:
            continue
        (s1, _o1), (s2, _o2) = inc
        if s1.is_rect or s2.is_rect or is_flexible_segment(s1) or is_flexible_segment(s2):
            continue
        if int(s1.diameter_mm) == int(s2.diameter_mm):
            nipple_counts[int(s1.diameter_mm)] += 1

    for flexible, shape_key, s_a, s_b in sorted(duct_len_mm):
        total_mm = duct_len_mm[(flexible, shape_key, s_a, s_b)]
        if total_mm <= 0.0:
            continue
        pieces_qty = max(1, int(math.ceil(total_mm / piece_mm - 1e-9)))
        route_m = round(total_mm / 1000.0, 1)
        route_txt = f"{route_m:g}".replace(".", ",")
        if flexible:
            name = f"Воздуховод гибкий Ø{s_a} мм, L=3,0 м (трасса {route_txt} м)"
            model = f"Гибкий Ø{s_a}"
            mfg = "-"
        elif shape_key == "rect":
            th_txt = _thickness_text(max(s_a, s_b))
            name = f"Воздуховод прямоугольный {s_a}×{s_b}, L=3,0 м, сталь {th_txt} мм (трасса {route_txt} м)"
            model = f"ВП-{s_a}×{s_b}-3000"
            mfg = CATALOG_MANUFACTURER
        else:
            name = (
                f"Воздуховод круглый КВ-{s_a}, L=3,0 м, сталь {_thickness_text(s_a)} мм "
                f"(трасса {route_txt} м)"
            )
            model = f"КВ-{s_a}-3000"
            mfg = CATALOG_MANUFACTURER
        spec_rows.append(
            SpecRow(
                pos=str(pos_idx),
                name=name,
                model=model,
                manufacturer=mfg,
                unit="шт.",
                qty=float(pieces_qty),
            )
        )
        pos_idx += 1

    # 5. Fittings: elbows, reducers, tees, crosses, dampers, caps (round & rectangular)
    root_ids = find_system_root_ids(project.nodes, project.segments)
    fit_counts: dict[tuple[int, int, int, str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.id is None:
            continue
        inc = incident.get(node.id, [])

        # Автоматический вертикальный отвод 90° (или заглушка) на конце ветки в помещении
        if len(inc) == 1 and node.node_type in (NodeType.OPEN_END, NodeType.TERMINAL):
            if node.id not in root_ids:
                lead = inc[0][0]
                w_sort = int(round(lead.plan_width_mm))
                if is_auto_end_elbow_90(node, len(inc), root_ids):
                    if lead.is_rect:
                        key = (
                            1, 90, w_sort,
                            f"Отвод прямоугольный 90° {lead.section_label}",
                            f"ОП-90-{lead.section_label}",
                            CATALOG_MANUFACTURER,
                        )
                    else:
                        key = (
                            1, 90, int(lead.diameter_mm),
                            f"Отвод 90° Ø{lead.diameter_mm}",
                            f"КО-У-90-{lead.diameter_mm}",
                            CATALOG_MANUFACTURER,
                        )
                    fit_counts[key] += 1
                elif node.node_type == NodeType.OPEN_END:
                    if lead.is_rect:
                        key = (
                            6, w_sort, 0,
                            f"Заглушка прямоугольная {lead.section_label}",
                            f"ЗП-{lead.section_label}",
                            CATALOG_MANUFACTURER,
                        )
                    else:
                        key = (
                            6, int(lead.diameter_mm), 0,
                            f"Заглушка круглая Ø{lead.diameter_mm}",
                            f"КЗ-{lead.diameter_mm}",
                            CATALOG_MANUFACTURER,
                        )
                    fit_counts[key] += 1
            continue

        if node.node_type == NodeType.ELBOW or (
            node.node_type in (NodeType.JUNCTION, NodeType.OPEN_END) and len(inc) == 2
        ):
            lead = max((s for s, _o in inc), key=lambda s: s.area_m2, default=None)
            diam = int(lead.diameter_mm) if lead is not None else 160
            angle = 90
            has_turn = node.node_type == NodeType.ELBOW
            if len(inc) >= 2:
                s0, _o0 = inc[0]
                s1, _o1 = inc[1]
                p0a, p0b = segment_end_points(
                    nodes_by_id[s0.start_node_id], nodes_by_id[s0.end_node_id], s0.start_port, s0.end_port
                )
                p1a, p1b = segment_end_points(
                    nodes_by_id[s1.start_node_id], nodes_by_id[s1.end_node_id], s1.start_port, s1.end_port
                )
                far0 = p0b if s0.start_node_id == node.id else p0a
                far1 = p1b if s1.start_node_id == node.id else p1a
                v1 = _unit_vector(node.x_mm, node.y_mm, far0[0], far0[1])
                v2 = _unit_vector(node.x_mm, node.y_mm, far1[0], far1[1])
                if v1 is not None and v2 is not None:
                    dot = max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1]))
                    turn_deg = 180.0 - math.degrees(math.acos(dot))
                    has_turn = has_turn or (turn_deg >= 7.5)
                    angle = _nearest_elbow_angle(turn_deg)
            if has_turn:
                if lead is not None and lead.is_rect:
                    key = (
                        1, angle, int(lead.rect_width_mm),
                        f"Отвод прямоугольный {angle}° {lead.section_label}",
                        f"ОП-{angle}-{lead.section_label}",
                        CATALOG_MANUFACTURER,
                    )
                else:
                    key = (
                        1, angle, diam,
                        f"Отвод {angle}° Ø{diam}",
                        f"КО-У-{angle}-{diam}",
                        CATALOG_MANUFACTURER,
                    )
                fit_counts[key] += 1

        elif node.node_type == NodeType.REDUCER:
            inc_segs = [s for s, _o in inc]
            uniq_sigs = {s.section_signature for s in inc_segs}
            if len(inc_segs) >= 2 and len(uniq_sigs) >= 2:
                ordered = sorted(inc_segs, key=lambda s: (s.area_m2, s.plan_width_mm), reverse=True)
                big_s, small_s = ordered[0], ordered[-1]
                if not big_s.is_rect and not small_s.is_rect:
                    big, small = int(big_s.diameter_mm), int(small_s.diameter_mm)
                    found = bool(reducer_length_mm(big, small)[1])
                    rtype = getattr(node.reducer_type, "value", node.reducer_type)
                    is_side = str(rtype) == "side"
                    code = f"КП-У-{2 if is_side else 1}-{big}-{small}"
                    kind = "односторонний" if is_side else "центральный"
                    name = f"Переход {kind} Ø{big}→Ø{small}" + ("" if found else _NONSTANDARD)
                    key = (2, big, small, name, code, CATALOG_MANUFACTURER)
                elif big_s.is_rect != small_s.is_rect:
                    name = f"Переход прям./кругл. {big_s.section_label}→{small_s.section_label}"
                    code = f"ПП-{big_s.section_label}-{small_s.section_label}"
                    key = (
                        2, int(round(big_s.plan_width_mm)), int(round(small_s.plan_width_mm)),
                        name, code, CATALOG_MANUFACTURER,
                    )
                else:
                    name = f"Переход прямоугольный {big_s.section_label}→{small_s.section_label}"
                    code = f"ПП-{big_s.section_label}-{small_s.section_label}"
                    key = (
                        2, int(big_s.rect_width_mm), int(small_s.rect_width_mm),
                        name, code, CATALOG_MANUFACTURER,
                    )
            else:
                key = (2, 0, 0, "Переход (сечения не заданы)", "По сети", CATALOG_MANUFACTURER)
            fit_counts[key] += 1

        elif node.node_type == NodeType.DAMPER:
            lead = max((s for s, _o in inc), key=lambda s: s.area_m2, default=None)
            if lead is not None and lead.is_rect:
                key = (
                    5, int(lead.rect_width_mm), int(lead.rect_height_mm),
                    f"Дроссель-клапан прямоугольный {lead.section_label}",
                    f"ДП-{lead.section_label}",
                    CATALOG_MANUFACTURER,
                )
            else:
                diam = int(lead.diameter_mm) if lead is not None else 160
                key = (
                    5,
                    diam,
                    0,
                    f"Дроссель-клапан круглый Ø{diam}",
                    f"РВК-{diam}",
                    CATALOG_MANUFACTURER,
                )
            fit_counts[key] += 1

        elif node.node_type in (NodeType.JUNCTION, NodeType.CROSS) and len(inc) >= 3:
            vecs = []
            for s, o in inc:
                vecs.append((_unit_vector(node.x_mm, node.y_mm, o.x_mm, o.y_mm), s))
            best_pair = (0, 1)
            best_dot = 2.0
            for i in range(len(vecs)):
                for j in range(i + 1, len(vecs)):
                    vi, vj = vecs[i][0], vecs[j][0]
                    if vi is None or vj is None:
                        continue
                    d = vi[0] * vj[0] + vi[1] * vj[1]
                    if d < best_dot:
                        best_dot = d
                        best_pair = (i, j)
            main_seg = max((vecs[best_pair[0]][1], vecs[best_pair[1]][1]), key=lambda s: s.area_m2)
            others = [vecs[k][1] for k in range(len(vecs)) if k not in best_pair]
            branch_seg = max(others, key=lambda s: s.area_m2) if others else main_seg
            is_cross = node.node_type == NodeType.CROSS or len(inc) >= 4
            any_rect = main_seg.is_rect or branch_seg.is_rect
            if any_rect:
                if is_cross:
                    name = f"Крестовина {main_seg.section_label}/{branch_seg.section_label}"
                    code = f"КрП-{main_seg.section_label}-{branch_seg.section_label}"
                    key = (4, int(round(main_seg.plan_width_mm)), int(round(branch_seg.plan_width_mm)), name, code, CATALOG_MANUFACTURER)
                else:
                    name = f"Тройник {main_seg.section_label}/{branch_seg.section_label}"
                    code = f"ТП-{main_seg.section_label}-{branch_seg.section_label}"
                    key = (3, int(round(main_seg.plan_width_mm)), int(round(branch_seg.plan_width_mm)), name, code, CATALOG_MANUFACTURER)
            else:
                main_d = int(main_seg.diameter_mm)
                branch_d = int(branch_seg.diameter_mm)
                if is_cross:
                    found = (main_d, branch_d) in CROSS_DIMENSIONS_MM
                    name = f"Крестовина Ø{main_d}/Ø{branch_d}" + ("" if found else _NONSTANDARD)
                    key = (4, main_d, branch_d, name, f"КК-У-{main_d}-{branch_d}", CATALOG_MANUFACTURER)
                else:
                    found = bool(tee_dimensions_mm(main_d, branch_d)[2])
                    name = f"Тройник Ø{main_d}/Ø{branch_d}" + ("" if found else _NONSTANDARD)
                    key = (3, main_d, branch_d, name, f"КТ-У-{main_d}-{branch_d}", CATALOG_MANUFACTURER)
            fit_counts[key] += 1

    # Переходы от плоского/круглого патрубка «улитки», оголовки стояков и гибкие вставки
    flex_counts: dict[tuple[str, str], int] = defaultdict(int)

    def _add_flange_transition(
        sig_from: tuple[str, int, int],
        lbl_from: str,
        sig_to: tuple[str, int, int],
        lbl_to: str,
    ) -> None:
        if sig_from == sig_to:
            return
        sh1, a1, _b1 = sig_from
        sh2, a2, _b2 = sig_to
        w_big = max(a1, a2)
        w_small = min(a1, a2)
        if sh1 != sh2:
            fit_counts[(
                2, w_big, w_small,
                f"Переход прям./кругл. {lbl_from}→{lbl_to}",
                f"ППК-{lbl_from}-{lbl_to}",
                CATALOG_MANUFACTURER,
            )] += 1
        elif sh1 == "rect":
            fit_counts[(
                2, w_big, w_small,
                f"Переход прямоугольный {lbl_from}→{lbl_to}",
                f"ПП-{lbl_from}-{lbl_to}",
                CATALOG_MANUFACTURER,
            )] += 1
        else:
            d_big, d_small = max(a1, a2), min(a1, a2)
            fit_counts[(
                2, d_big, d_small,
                f"Переход концентрический Ø{d_big}→Ø{d_small}",
                f"КП-{d_big}-{d_small}",
                CATALOG_MANUFACTURER,
            )] += 1

    for node in project.nodes:
        if node.node_type != NodeType.RADIAL_FAN or node.id is None:
            continue
        inc_list = incident.get(node.id, [])
        in_segs = [
            s
            for s, _o in inc_list
            if (s.start_port if s.start_node_id == node.id else s.end_port) != UnitPort.DISCHARGE
        ]
        dis_segs = [
            s
            for s, _o in inc_list
            if (s.start_port if s.start_node_id == node.id else s.end_port) == UnitPort.DISCHARGE
        ]

        # Всас: переход при несовпадении сечения + опциональная гибкая вставка
        if len(in_segs) == 1:
            s_in = in_segs[0]
            _add_flange_transition(
                s_in.section_signature,
                s_in.section_label,
                node.inlet_section_signature,
                node.inlet_section_label,
            )
        if node.flex_inlet:
            if node.inlet_is_rect:
                flex_counts[(
                    f"Гибкая вставка прямоугольная {node.inlet_section_label} (на всасе)",
                    f"ГВП-{node.inlet_section_label}",
                )] += 1
            else:
                flex_counts[(
                    f"Гибкая вставка круглая Ø{node.inlet_diameter_mm} (на всасе)",
                    f"ГВК-{node.inlet_diameter_mm}",
                )] += 1

        # Выброс вверх: гибкая вставка + либо стояк с переходом и оголовком, либо уход в горизонт с отводом 90°
        if node.flex_outlet:
            if node.outlet_is_rect:
                flex_counts[(
                    f"Гибкая вставка прямоугольная {node.outlet_section_label} (на выбросе)",
                    f"ГВП-{node.outlet_section_label}",
                )] += 1
            else:
                flex_counts[(
                    f"Гибкая вставка круглая Ø{node.outlet_diameter_mm} (на выбросе)",
                    f"ГВК-{node.outlet_diameter_mm}",
                )] += 1

        if not dis_segs:
            d_st = max(80, int(node.stack_diameter_mm))
            _add_flange_transition(
                node.outlet_section_signature,
                node.outlet_section_label,
                ("round", d_st, 0),
                f"Ø{d_st}",
            )
            if node.discharge_cap == DischargeCapType.CAP_UMBRELLA:
                fit_counts[(
                    7, d_st, 0,
                    f"Зонт крышный вытяжной Ø{d_st}",
                    f"ЗК-{d_st}",
                    CATALOG_MANUFACTURER,
                )] += 1
            elif node.discharge_cap == DischargeCapType.DEFLECTOR:
                fit_counts[(
                    7, d_st, 1,
                    f"Дефлектор вентиляционный Ø{d_st}",
                    f"ДФ-{d_st}",
                    CATALOG_MANUFACTURER,
                )] += 1
            elif node.discharge_cap == DischargeCapType.ELBOW_OUT:
                fit_counts[(
                    1, 90, d_st,
                    f"Отвод 90° наружный с защитной сеткой Ø{d_st}",
                    f"КО-У-90-{d_st}-С",
                    CATALOG_MANUFACTURER,
                )] += 1
        else:
            s_out = dis_segs[0]
            _add_flange_transition(
                node.outlet_section_signature,
                node.outlet_section_label,
                s_out.section_signature,
                s_out.section_label,
            )
            if s_out.is_rect:
                fit_counts[(
                    1, 90, int(round(s_out.plan_width_mm)),
                    f"Отвод прямоугольный 90° {s_out.section_label}",
                    f"ОП-90-{s_out.section_label}",
                    CATALOG_MANUFACTURER,
                )] += 1
            else:
                fit_counts[(
                    1, 90, int(s_out.diameter_mm),
                    f"Отвод 90° Ø{s_out.diameter_mm}",
                    f"КО-У-90-{s_out.diameter_mm}",
                    CATALOG_MANUFACTURER,
                )] += 1

    for key in sorted(fit_counts):
        _order, _d1, _d2, name, model, mfg = key
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(fit_counts[key])))
        pos_idx += 1

    for (fname, fmodel), fcnt in sorted(flex_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), fname, fmodel, CATALOG_MANUFACTURER, "шт.", float(fcnt)))
        pos_idx += 1

    # 5а. Соединители: ниппели и муфты
    for diam in sorted(nipple_counts):
        spec_rows.append(
            SpecRow(
                str(pos_idx),
                f"Ниппель Ø{diam}",
                f"КН-У-{diam}",
                CATALOG_MANUFACTURER,
                "шт.",
                float(nipple_counts[diam]),
            )
        )
        pos_idx += 1
    for diam in sorted(coupling_counts):
        spec_rows.append(
            SpecRow(
                str(pos_idx),
                f"Муфта Ø{diam}",
                f"КМ-{diam}",
                CATALOG_MANUFACTURER,
                "шт.",
                float(coupling_counts[diam]),
            )
        )
        pos_idx += 1

    # 6. Ventilation units and collectors
    box_counts: dict[tuple[str, str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type not in UNIT_NODE_TYPES and node.node_type != NodeType.COLLECTOR:
            continue
        bw, bh = box_size(node)
        w = int(round(bw))
        h = int(round(bh))
        if node.node_type == NodeType.COLLECTOR:
            key = (
                f"Коллектор вентиляционный {w}×{h} мм",
                "По расчёту",
                "-",
            )
        elif node.node_type == NodeType.ERV:
            eta = float(node.recovery_eff_pct or 0.0)
            dp = float(node.unit_loss_pa or 0.0)
            flow_str = f"L={node.flow_m3h:g} м³/ч, " if node.flow_m3h > 0 else ""
            key = (
                f"ПВУ с рекуперацией {w}×{h} мм",
                f"{flow_str}η={eta:g} %, ΔP={dp:g} Па",
                "По расчёту",
            )
        else:  # NodeType.SUPPLY_UNIT
            dp = float(node.unit_loss_pa or 0.0)
            flow_str = f"L={node.flow_m3h:g} м³/ч, " if node.flow_m3h > 0 else ""
            key = (
                f"Приточная установка {w}×{h} мм",
                f"{flow_str}ΔP={dp:g} Па",
                "По расчёту",
            )
        box_counts[key] += 1
    for (name, model, mfg), count in sorted(box_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, mfg, "шт.", float(count)))
        pos_idx += 1

    # 7. Heaters (only for units with the heater flag turned on)
    heater_counts: dict[tuple[str, str], int] = defaultdict(int)
    for node in project.nodes:
        if node.node_type not in UNIT_NODE_TYPES or not node.heater_enabled:
            continue
        ptype = "водяной" if node.heater_type == HeaterType.WATER else "электрический"
        kw = float(node.heater_power_kw or 0.0)
        dp = float(node.heater_loss_pa or 0.0)
        key = (f"Нагреватель {ptype}, {kw:g} кВт", f"ΔP={dp:g} Па")
        heater_counts[key] += 1
    for (name, model), count in sorted(heater_counts.items()):
        spec_rows.append(SpecRow(str(pos_idx), name, model, "-", "шт.", float(count)))
        pos_idx += 1

    return spec_rows
