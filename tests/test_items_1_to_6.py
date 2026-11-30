"""Comprehensive tests for Items #1–#6 (silencer port alignment, exact angles, GOST callouts,
automatic 90° branch-end elbows, transit vs demand flow UI, and equipment m³/h capacity)."""
from __future__ import annotations

import ctypes.util
import math
import sqlite3
from pathlib import Path

import pytest

from hvac_cad.calc.aerodynamics import calculate_network_aerodynamics
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.db.schema_project import PROJECT_SCHEMA_VERSION
from hvac_cad.domain.enums import NodeType, SystemType, UnitPort
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    VentSystem,
    apply_box_defaults,
)
from hvac_cad.export import (
    build_equipment_specification,
    export_project_to_dxf,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.export.callouts import (
    box_obstacle_rects,
    build_callout_specs,
    place_callouts,
)
from hvac_cad.export.duct_layout import build_box_layout
from hvac_cad.export.silencers import build_silencer_geometry
from hvac_cad.gui.scene.geometry import (
    is_angle_multiple,
    snap_continuation_point,
    snap_ortho_angle,
)


def _make_catalog_repo() -> CatalogRepository:
    conn = open_connection(":memory:")
    init_catalog_schema(conn)
    seed_catalog_if_empty(conn)
    return CatalogRepository(conn)


def test_item1_silencer_aligned_with_erv_ports_and_exports(tmp_path: Path) -> None:
    """Silencers connected to ERV ports (±250 mm offset) must stay strictly horizontal (0°)."""
    cat = _make_catalog_repo()
    sil_250 = next(
        (s for s in cat.list_silencers() if s.connection_diameter_mm == 250),
        cat.list_silencers()[0],
    )

    sup = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    exh = VentSystem(id=2, code="В1", name="Вытяжка", system_type=SystemType.EXHAUST)

    erv = NetworkNode(
        id=1,
        system_id=1,
        exhaust_system_id=2,
        node_type=NodeType.ERV,
        x_mm=1000.0,
        y_mm=1000.0,
        flow_m3h=600.0,
        label="ПВУ1",
    )
    apply_box_defaults(erv)  # 1200x800 -> ports at y=750 (SUPPLY) and y=1250 (EXHAUST)

    sil_sup = NetworkNode(
        id=2,
        system_id=1,
        node_type=NodeType.SILENCER,
        x_mm=2200.0,
        y_mm=750.0,
        silencer_catalog_id=sil_250.id,
        label="Ш1",
    )
    # Downstream side reducer whose far node was shifted by 62.5 mm
    red_sup = NetworkNode(
        id=3,
        system_id=1,
        node_type=NodeType.REDUCER,
        x_mm=3100.0,
        y_mm=687.5,
    )
    end_sup = NetworkNode(
        id=4,
        system_id=1,
        node_type=NodeType.OPEN_END,
        x_mm=4500.0,
        y_mm=687.5,
        flow_m3h=250.0,
    )

    sil_exh = NetworkNode(
        id=5,
        system_id=2,
        node_type=NodeType.SILENCER,
        x_mm=2200.0,
        y_mm=1250.0,
        silencer_catalog_id=sil_250.id,
        label="Ш2",
    )
    end_exh = NetworkNode(
        id=6,
        system_id=2,
        node_type=NodeType.OPEN_END,
        x_mm=3800.0,
        y_mm=1250.0,
        flow_m3h=250.0,
    )

    segs = [
        DuctSegment(
            id=1,
            system_id=1,
            start_node_id=1,
            end_node_id=2,
            diameter_mm=250,
            length_mm=600.0,
            start_port=UnitPort.SUPPLY,
        ),
        DuctSegment(
            id=2,
            system_id=1,
            start_node_id=2,
            end_node_id=3,
            diameter_mm=250,
            length_mm=900.0,
        ),
        DuctSegment(
            id=3,
            system_id=1,
            start_node_id=3,
            end_node_id=4,
            diameter_mm=125,
            length_mm=1400.0,
        ),
        DuctSegment(
            id=4,
            system_id=2,
            start_node_id=1,
            end_node_id=5,
            diameter_mm=250,
            length_mm=600.0,
            start_port=UnitPort.EXHAUST,
        ),
        DuctSegment(
            id=5,
            system_id=2,
            start_node_id=5,
            end_node_id=6,
            diameter_mm=250,
            length_mm=1600.0,
        ),
    ]
    project = ProjectData(systems=[sup, exh], nodes=[erv, sil_sup, red_sup, end_sup, sil_exh, end_exh], segments=segs)
    sil_geo = build_silencer_geometry(project, cat)

    ax_sup = sil_geo.axis(sil_sup)
    ax_exh = sil_geo.axis(sil_exh)
    assert abs(abs(ax_sup[0]) - 1.0) < 1e-6 and abs(ax_sup[1]) < 1e-6
    assert abs(abs(ax_exh[0]) - 1.0) < 1e-6 and abs(ax_exh[1]) < 1e-6

    # Trimmed segment from ERV port to silencer must also be strictly horizontal at y=750
    tp = sil_geo.trimmed_points(segs[0])
    assert tp is not None
    assert abs(tp[0][1] - 750.0) < 1e-6 and abs(tp[1][1] - 750.0) < 1e-6

    # Verify PDF, PNG, and DXF exports both with callouts ON and OFF
    for flag in (True, False):
        pdf_p = export_project_to_pdf(project, tmp_path / f"plan_{flag}.pdf", cat, show_callouts=flag)
        png_p = export_project_to_png(project, tmp_path / f"plan_{flag}.png", cat, dpi=150, show_callouts=flag)
        dxf_p = export_project_to_dxf(project, tmp_path / f"plan_{flag}.dxf", cat, show_callouts=flag)
        assert pdf_p.stat().st_size > 1000
        assert png_p.stat().st_size > 5000
        assert dxf_p.stat().st_size > 1000


def test_item2_exact_angles_and_side_reducer_continuation() -> None:
    """Horizontal, vertical, and 15°-step continuations must have 0.000° drift even off-grid."""
    # Off-grid start (e.g. ERV port at y=750 or side-reducer shift at y=687.5)
    sx, sy = snap_ortho_angle((1600.0, 687.5), (3200.0, 710.0), step_deg=15.0)
    assert sy == 687.5
    assert sx > 1600.0

    vx, vy = snap_ortho_angle((1612.5, 750.0), (1630.0, 2400.0), step_deg=15.0)
    assert vx == 1612.5
    assert vy > 750.0

    # Side reducer shifted start node by -62.5 mm over 1800 mm (~-1.99° raw incoming vector):
    # Continuing straight (0° turn) MUST lock to exact 0.0° (y == 687.5), NOT propagate -1.99°!
    cx, cy = snap_continuation_point((2000.0, 750.0), (3800.0, 687.5), (5200.0, 680.0))
    assert cy == 687.5
    assert cx > 3800.0

    # 2° crooked segment must be rejected by is_angle_multiple
    assert not is_angle_multiple((0.0, 0.0), (1000.0, 35.0), step_deg=15.0)
    assert is_angle_multiple((0.0, 0.0), (1000.0, 0.0), step_deg=15.0)
    assert is_angle_multiple((0.0, 0.0), (1000.0, 1000.0), step_deg=15.0)


def test_item3_universal_gost_callouts_and_no_overlaps() -> None:
    """Every non-duct element gets a readable GOST callout and shelves do not overlap."""
    cat = _make_catalog_repo()
    term_cat = cat.list_terminals()[0]
    sil_cat = cat.list_silencers()[0]
    fan_cat = cat.list_fans()[0]

    sup = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    nodes = [
        NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, fan_catalog_id=fan_cat.id, flow_m3h=500.0),
        NetworkNode(id=2, system_id=1, node_type=NodeType.SILENCER, x_mm=800.0, y_mm=0.0, silencer_catalog_id=sil_cat.id),
        NetworkNode(id=3, system_id=1, node_type=NodeType.JUNCTION, x_mm=1800.0, y_mm=0.0),  # tee 250/125
        NetworkNode(id=4, system_id=1, node_type=NodeType.REDUCER, x_mm=2400.0, y_mm=0.0),   # reducer 250/125
        NetworkNode(id=5, system_id=1, node_type=NodeType.DAMPER, x_mm=3000.0, y_mm=0.0, damper_angle_deg=30.0),
        NetworkNode(id=6, system_id=1, node_type=NodeType.ELBOW, x_mm=3800.0, y_mm=0.0),     # 45° elbow
        NetworkNode(id=7, system_id=1, node_type=NodeType.OPEN_END, x_mm=4500.0, y_mm=700.0, flow_m3h=150.0, end_elbow_90=True),
        NetworkNode(id=8, system_id=1, node_type=NodeType.TERMINAL, x_mm=1800.0, y_mm=1200.0, terminal_catalog_id=term_cat.id, flow_m3h=200.0, end_elbow_90=True),
    ]
    segs = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=250, length_mm=800.0),
        DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=250, length_mm=1000.0),
        DuctSegment(id=3, system_id=1, start_node_id=3, end_node_id=4, diameter_mm=250, length_mm=600.0),
        DuctSegment(id=4, system_id=1, start_node_id=4, end_node_id=5, diameter_mm=125, length_mm=600.0),
        DuctSegment(id=5, system_id=1, start_node_id=5, end_node_id=6, diameter_mm=125, length_mm=800.0),
        DuctSegment(id=6, system_id=1, start_node_id=6, end_node_id=7, diameter_mm=125, length_mm=990.0),
        DuctSegment(id=7, system_id=1, start_node_id=3, end_node_id=8, diameter_mm=125, length_mm=1200.0),
    ]
    proj = ProjectData(systems=[sup], nodes=nodes, segments=segs)
    specs = build_callout_specs(proj, cat)
    texts = {s.node_id: s.text for s in specs}

    assert "Вентилятор" in texts[1] and "500 м³/ч" in texts[1]
    assert texts[2].startswith("Шумоглушитель Ø")
    assert texts[3] == "Тройник Ø250/Ø125"
    assert texts[4] == "Переход Ø250/Ø125"
    assert texts[5] == "Дроссель Ø125 (30°)"
    assert texts[6] == "Отвод 45° Ø125"
    assert texts[7] == "Отвод 90° Ø125 (150 м³/ч)"
    assert "+ Отвод 90°" in texts[8] and "200 м³/ч" in texts[8]

    placed = place_callouts(
        specs,
        leader_len_mm=240.0,
        measure_shelf_mm=lambda t: len(t) * 55.0 + 60.0,
        row_height_mm=130.0,
        obstacle_rects=box_obstacle_rects(proj),
    )
    assert len(placed) == len(specs)

    # Verify shelves do not overlap each other
    boxes = []
    for pc in placed:
        w = len(pc.text) * 55.0 + 60.0
        boxes.append((pc.shelf_left, pc.shelf_y - 125.0, pc.shelf_left + w, pc.shelf_y))
    for i in range(len(boxes)):
        for j in range(i + 1, len(boxes)):
            a, b = boxes[i], boxes[j]
            overlaps = a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
            assert not overlaps, f"Callout shelves overlapped: {placed[i].text} vs {placed[j].text}"


def test_item4_and_item6_end_elbow_90_migration_spec_and_capacity_check() -> None:
    """Test legacy DB migration for end_elbow_90, spec КО-У-90/КЗ, aero losses, and unit m³/h check."""
    # 1. Legacy v3 SQLite migration without end_elbow_90 column
    conn = open_connection(":memory:")
    init_project_schema(conn)
    conn.execute("ALTER TABLE network_nodes DROP COLUMN end_elbow_90")
    conn.commit()
    cols_before = {r[1] for r in conn.execute("PRAGMA table_info(network_nodes)").fetchall()}
    assert "end_elbow_90" not in cols_before

    init_project_schema(conn)
    cols_after = {r[1] for r in conn.execute("PRAGMA table_info(network_nodes)").fetchall()}
    assert "end_elbow_90" in cols_after

    repo = ProjectRepository(conn)
    sys_sup = VentSystem(code="П1", system_type=SystemType.SUPPLY)
    sys_exh = VentSystem(code="В1", system_type=SystemType.EXHAUST)
    repo.save_system(sys_sup)
    repo.save_system(sys_exh)

    erv = NetworkNode(
        system_id=sys_sup.id or 1,
        exhaust_system_id=sys_exh.id or 2,
        node_type=NodeType.ERV,
        x_mm=0.0,
        y_mm=0.0,
        flow_m3h=400.0,  # Nominal capacity 400 m³/h
        label="ПВУ1",
    )
    apply_box_defaults(erv)
    repo.save_node(erv)

    branch_with_elbow = NetworkNode(
        system_id=sys_sup.id or 1,
        node_type=NodeType.OPEN_END,
        x_mm=3000.0,
        y_mm=-250.0,
        flow_m3h=300.0,
        end_elbow_90=True,
    )
    repo.save_node(branch_with_elbow)
    tee = NetworkNode(
        system_id=sys_sup.id or 1,
        node_type=NodeType.JUNCTION,
        x_mm=1800.0,
        y_mm=-250.0,
    )
    repo.save_node(tee)
    branch_capped = NetworkNode(
        system_id=sys_sup.id or 1,
        node_type=NodeType.OPEN_END,
        x_mm=1800.0,
        y_mm=-1500.0,
        flow_m3h=250.0,
        end_elbow_90=False,
    )
    repo.save_node(branch_capped)
    repo.save_segment(
        DuctSegment(
            system_id=sys_sup.id or 1,
            start_node_id=erv.id or 1,
            end_node_id=tee.id or 3,
            diameter_mm=200,
            length_mm=1200.0,
            start_port=UnitPort.SUPPLY,
        )
    )
    repo.save_segment(
        DuctSegment(
            system_id=sys_sup.id or 1,
            start_node_id=tee.id or 3,
            end_node_id=branch_with_elbow.id or 2,
            diameter_mm=160,
            length_mm=1200.0,
        )
    )
    repo.save_segment(
        DuctSegment(
            system_id=sys_sup.id or 1,
            start_node_id=tee.id or 3,
            end_node_id=branch_capped.id or 4,
            diameter_mm=125,
            length_mm=1250.0,
        )
    )

    loaded = repo.load_project()
    loaded_by_id = {n.id: n for n in loaded.nodes}
    assert loaded_by_id[branch_with_elbow.id].end_elbow_90 is True
    assert loaded_by_id[branch_capped.id].end_elbow_90 is False

    # 2. Specification check: КО-У-90-160 + КЗ-125 + ПВУ L=400 м³/ч
    cat = _make_catalog_repo()
    spec = build_equipment_specification(loaded, cat)
    models = {r.model: r for r in spec}
    assert "КО-У-90-160" in models and models["КО-У-90-160"].qty == 1.0
    assert "КЗ-125" in models and models["КЗ-125"].qty == 1.0
    erv_rows = [r for r in spec if "ПВУ" in r.name]
    assert len(erv_rows) == 1 and "L=400 м³/ч" in erv_rows[0].model

    # Box layout header includes L=400 м³/ч
    blay = build_box_layout(loaded_by_id[erv.id])
    assert blay is not None and "L=400 м³/ч" in blay.labels[0].text

    # 3. Aerodynamic calculation: total demand = 300 + 250 = 550 > 400 m³/h -> warning!
    res_deficit = calculate_network_aerodynamics(
        system=sys_sup,
        nodes=loaded.nodes,
        segments=loaded.segments,
    )
    assert math.isclose(res_deficit.total_flow_m3h, 550.0, abs_tol=0.5)
    assert any("Нехватка мощности оборудования" in w for w in res_deficit.warnings)

    # Raising ERV capacity to 600 m³/h clears the deficit warning
    loaded_by_id[erv.id].flow_m3h = 600.0
    res_ok = calculate_network_aerodynamics(
        system=sys_sup,
        nodes=loaded.nodes,
        segments=loaded.segments,
    )
    assert not any("Нехватка мощности оборудования" in w for w in res_ok.warnings)

    # Turning off end_elbow_90 on branch_with_elbow reduces its local_zeta_sum
    seg_to_elbow_with = next(s for s in res_ok.segments if s.end_node_id == branch_with_elbow.id)
    loaded_by_id[branch_with_elbow.id].end_elbow_90 = False
    res_no_elbow = calculate_network_aerodynamics(
        system=sys_sup,
        nodes=loaded.nodes,
        segments=loaded.segments,
    )
    seg_to_elbow_without = next(s for s in res_no_elbow.segments if s.end_node_id == branch_with_elbow.id)
    assert seg_to_elbow_with.local_zeta_sum > seg_to_elbow_without.local_zeta_sum


@pytest.mark.skipif(ctypes.util.find_library("GL") is None, reason="Headless OpenGL libs unavailable")
def test_qt_toolbar_callouts_properties_and_snapping() -> None:
    """Headless Qt test verifying toolbar callout toggle, PropertiesDock fields, and scene snapping."""
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from hvac_cad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    sc = win.scene
    sys_sup = sc._systems_by_type[SystemType.SUPPLY]

    # Place ERV + branch with reducer + open end
    assert sc._drop_box("erv", 1000.0, 1000.0, heater=False)
    erv_item = next(it for it in sc._node_items.values() if it.node.node_type == NodeType.ERV)
    erv_node = erv_item.node

    # Select ERV in PropertiesDock -> must show Производительность spinbox, no end_elbow_chk
    win.props_dock.set_selected_item(erv_item)
    assert not win.props_dock._node_flow_spin.isHidden()
    assert win.props_dock._end_elbow_chk.isHidden()
    win.props_dock._node_flow_spin.setValue(750.0)
    win.props_dock._apply_changes()
    assert erv_node.flow_m3h == 750.0
    assert "L=750" in erv_item._text.text()

    # Off-grid horizontal snapping from node at y=687.5 must preserve exact y=687.5
    off_node = NetworkNode(system_id=sys_sup.id or 1, node_type=NodeType.OPEN_END, x_mm=2500.0, y_mm=687.5)
    win._persist_node(off_node)
    sc._add_node_item(off_node, sys_sup.color_hex)
    end_node = NetworkNode(system_id=sys_sup.id or 1, node_type=NodeType.OPEN_END, x_mm=3500.0, y_mm=687.5, flow_m3h=180.0)
    win._persist_node(end_node)
    sc._add_node_item(end_node, sys_sup.color_hex)
    seg = DuctSegment(system_id=sys_sup.id or 1, start_node_id=off_node.id or 0, end_node_id=end_node.id or 0, diameter_mm=125, length_mm=1000.0)
    win._persist_segment(seg)
    sc._add_duct_item(seg, off_node, end_node, sys_sup.color_hex)

    sc._draw_start_node = end_node
    sc._draw_prev_node = off_node
    sx, sy, _ = sc._snap_draw_point(QPointF(4620.0, 700.0), sys_sup.id or 1)
    assert sy == 687.5
    sc._cancel_active_operation()

    # Branch end node must show end_elbow_chk and have a visible GOST callout
    end_item = sc._node_items[end_node.id]  # type: ignore[index]
    win.props_dock.set_selected_item(end_item)
    assert not win.props_dock._end_elbow_chk.isHidden()
    assert end_item._callout is not None and end_item._callout.isVisible()
    assert "Отвод 90°" in end_item._callout._text

    # Toolbar toggle hides and restores callouts
    win._callouts_chk.setChecked(False)
    assert not end_item._callout.isVisible()
    win._callouts_chk.setChecked(True)
    assert end_item._callout.isVisible()

    win.close()
    del app
