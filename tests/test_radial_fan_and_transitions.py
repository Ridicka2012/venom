"""Tests for centrifugal radial exhaust scroll fan ('улитка', выброс вверх ↑) and flat↔round transitions."""
from __future__ import annotations

import ctypes.util
import sqlite3
from pathlib import Path

import pytest

from hvac_cad.calc.aerodynamics import calculate_network_aerodynamics
from hvac_cad.calc.fan_selection import select_fans_for_network
from hvac_cad.calc.network_automation import build_systems_schedule
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.db.connection import open_connection
from hvac_cad.db.project_repo import ProjectRepository
from hvac_cad.db.schema_catalog import init_catalog_schema
from hvac_cad.db.schema_project import PROJECT_DDL, init_project_schema
from hvac_cad.db.seed_catalog import seed_catalog_if_empty
from hvac_cad.domain.enums import (
    DischargeCapType,
    DuctShape,
    FanType,
    NodeType,
    SystemType,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    VentSystem,
    apply_box_defaults,
)
from hvac_cad.export import (
    build_equipment_specification,
    export_project_to_dxf,
    export_project_to_excel,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.export.callouts import find_system_root_ids
from hvac_cad.export.duct_layout import build_box_layout, build_reducer_geometries
from hvac_cad.gui.scene.box_geometry import box_ports, box_size, is_open_port

HAS_LIBGL = ctypes.util.find_library("GL") is not None


def test_radial_fan_seed_and_legacy_schema_check_migration(tmp_path: Path) -> None:
    """Catalog seeds radial scroll fans (incl. 1.1 kW) and legacy DB CHECK constraint upgrades cleanly."""
    cat_conn = open_connection(":memory:")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    radial_fans = [f for f in cat_repo.list_fans() if f.fan_type == FanType.RADIAL]
    assert len(radial_fans) >= 5
    fan_1100w = next((f for f in radial_fans if abs(f.power_w - 1100.0) < 1.0), None)
    assert fan_1100w is not None
    assert fan_1100w.connection_diameter_mm == 250

    # Round exhaust umbrellas ЗК-* seeded in terminals
    round_umbrellas = [t for t in cat_repo.list_terminals() if "зонт вытяжной круглый зк-" in t.model_name.lower()]
    assert len(round_umbrellas) >= 5

    # Simulate a legacy v3 project DB where network_nodes CHECK lacked 'radial_fan'
    db_file = tmp_path / "legacy_v3.hvac.sqlite"
    legacy_ddl = PROJECT_DDL.replace(", 'radial_fan'", "")
    raw = sqlite3.connect(str(db_file))
    raw.row_factory = sqlite3.Row
    raw.executescript(legacy_ddl)
    raw.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (3)")
    raw.execute("INSERT INTO vent_systems (id, code, name, system_type) VALUES (1, 'В1', 'Вытяжная В1', 'exhaust')")
    raw.execute(
        "INSERT INTO network_nodes (id, system_id, node_type, x_mm, y_mm, label, flow_m3h) "
        "VALUES (1, 1, 'umbrella', 0.0, 0.0, 'ЗВ1', 1600.0)"
    )
    raw.commit()
    raw.close()

    conn = open_connection(db_file)
    init_project_schema(conn)
    repo = ProjectRepository(conn)

    rf = NetworkNode(
        system_id=1,
        node_type=NodeType.RADIAL_FAN,
        x_mm=3400.0,
        y_mm=0.0,
        label="ВР1",
        flow_m3h=1800.0,
        fan_catalog_id=fan_1100w.id,
        rotation_deg=90.0,
        inlet_shape=DuctShape.RECT,
        inlet_diameter_mm=250,
        inlet_width_mm=300,
        inlet_height_mm=200,
        outlet_shape=DuctShape.RECT,
        outlet_diameter_mm=250,
        outlet_width_mm=250,
        outlet_height_mm=180,
        vertical_rise_mm=2400.0,
        stack_diameter_mm=250,
        discharge_cap=DischargeCapType.DEFLECTOR,
        flex_inlet=True,
        flex_outlet=True,
    )
    apply_box_defaults(rf)
    repo.save_node(rf)
    assert rf.id is not None

    loaded = {n.id: n for n in repo.list_nodes(1)}
    assert 1 in loaded  # existing umbrella preserved
    got = loaded[rf.id]
    assert got.node_type == NodeType.RADIAL_FAN
    assert got.rotation_deg == pytest.approx(90.0)
    assert got.inlet_shape == DuctShape.RECT
    assert (got.inlet_width_mm, got.inlet_height_mm) == (300, 200)
    assert got.outlet_shape == DuctShape.RECT
    assert (got.outlet_width_mm, got.outlet_height_mm) == (250, 180)
    assert got.vertical_rise_mm == pytest.approx(2400.0)
    assert got.stack_diameter_mm == 250
    assert got.discharge_cap == DischargeCapType.DEFLECTOR
    assert got.flex_inlet is True
    assert got.flex_outlet is True

    # Crucial regression check: saving a DuctSegment after network_nodes migration MUST NOT fail
    # with 'no such table: main._network_nodes_old'!
    seg_migrated = DuctSegment(
        system_id=1,
        start_node_id=1,
        end_node_id=rf.id,
        end_port=UnitPort.EXHAUST,
        diameter_mm=250,
        length_mm=3000.0,
    )
    repo.save_segment(seg_migrated)
    assert seg_migrated.id is not None
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()

    # Also verify auto-repair of an ALREADY corrupted file whose duct_segments references '_network_nodes_old'
    broken_file = tmp_path / "broken_old_fk.hvac.sqlite"
    b_raw = sqlite3.connect(str(broken_file))
    broken_ddl = PROJECT_DDL.replace(
        "REFERENCES network_nodes(id)",
        'REFERENCES "_network_nodes_old"(id)',
    )
    b_raw.executescript(broken_ddl)
    b_raw.execute("INSERT OR REPLACE INTO schema_version (version) VALUES (3)")
    b_raw.execute("INSERT INTO vent_systems (id, code, name, system_type) VALUES (1, 'В1', 'Вытяжка', 'exhaust')")
    b_raw.execute(
        "INSERT INTO network_nodes (id, system_id, node_type, x_mm, y_mm, label) "
        "VALUES (1, 1, 'open_end', 0.0, 0.0, 'В1'), (2, 1, 'radial_fan', 3000.0, 0.0, 'ВР1')"
    )
    b_raw.commit()
    b_raw.close()

    healed_conn = open_connection(broken_file)
    init_project_schema(healed_conn)
    healed_repo = ProjectRepository(healed_conn)
    s_new = DuctSegment(
        system_id=1,
        start_node_id=1,
        end_node_id=2,
        end_port=UnitPort.EXHAUST,
        diameter_mm=315,
        length_mm=2500.0,
    )
    healed_repo.save_segment(s_new)
    assert s_new.id is not None
    assert healed_conn.execute("PRAGMA foreign_key_check").fetchall() == []
    healed_conn.close()


def test_radial_fan_vertical_upward_discharge_aero_spec_and_exports(tmp_path: Path) -> None:
    """Standalone upward discharge ('выброс вверх ↑'): flat->round transition, stack, cap, flex, exports."""
    cat_conn = open_connection(":memory:")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)
    fan_1100w = next(f for f in cat_repo.list_fans() if abs(f.power_w - 1100.0) < 1.0)

    proj_conn = open_connection(":memory:")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    exh = VentSystem(code="В1", name="Местная вытяжка от зонта", system_type=SystemType.EXHAUST, color_hex="#C62828")
    repo.save_system(exh)
    assert exh.id is not None

    umb = NetworkNode(
        system_id=exh.id,
        node_type=NodeType.UMBRELLA,
        x_mm=0.0,
        y_mm=0.0,
        label="ЗВ1",
        flow_m3h=1700.0,
        width_mm=1000.0,
        height_mm=600.0,
    )
    repo.save_node(umb)

    rf = NetworkNode(
        system_id=exh.id,
        node_type=NodeType.RADIAL_FAN,
        x_mm=4500.0,
        y_mm=0.0,
        label="ВР1",
        flow_m3h=1800.0,
        fan_catalog_id=fan_1100w.id,
        inlet_shape=DuctShape.ROUND,
        inlet_diameter_mm=250,
        outlet_shape=DuctShape.RECT,
        outlet_width_mm=250,
        outlet_height_mm=180,
        vertical_rise_mm=2500.0,
        stack_diameter_mm=250,
        discharge_cap=DischargeCapType.CAP_UMBRELLA,
        flex_inlet=True,
        flex_outlet=True,
    )
    apply_box_defaults(rf)
    repo.save_node(rf)

    seg = DuctSegment(
        system_id=exh.id,
        start_node_id=umb.id or 0,
        end_node_id=rf.id or 0,
        end_port=UnitPort.EXHAUST,
        diameter_mm=250,
        length_mm=3600.0,
    )
    repo.save_segment(seg)

    nodes = repo.list_nodes(exh.id)
    segs = repo.list_segments(exh.id)
    aero_with_stack = calculate_network_aerodynamics(exh, nodes, segs, auto_distribute_flows=True)
    for s in segs:
        repo.save_segment(s)
    assert aero_with_stack.total_flow_m3h == pytest.approx(1700.0)

    # Compare against zero vertical stack & open cap without transition: stack + flat->round + cap must add ΔP > 25 Pa
    rf_zero = NetworkNode(
        id=rf.id,
        system_id=exh.id,
        node_type=NodeType.RADIAL_FAN,
        x_mm=rf.x_mm,
        y_mm=rf.y_mm,
        inlet_shape=DuctShape.ROUND,
        inlet_diameter_mm=250,
        outlet_shape=DuctShape.ROUND,
        outlet_diameter_mm=250,
        vertical_rise_mm=0.0,
        stack_diameter_mm=250,
        discharge_cap=DischargeCapType.TORCH,
    )
    apply_box_defaults(rf_zero)
    aero_no_stack = calculate_network_aerodynamics(exh, [umb, rf_zero], segs, auto_distribute_flows=True)
    assert aero_with_stack.main_ring_loss_pa > aero_no_stack.main_ring_loss_pa + 25.0

    # Fan selection & GOST schedule
    radial_pool = [f for f in cat_repo.list_fans() if f.fan_type == FanType.RADIAL]
    cands = select_fans_for_network(radial_pool, aero_with_stack.total_flow_m3h, aero_with_stack.main_ring_loss_pa, preferred_diameter_mm=250)
    assert any(c.fan.id == fan_1100w.id for c in cands)

    proj = repo.load_project()
    assert rf.id in find_system_root_ids(proj.nodes, proj.segments)
    sched = build_systems_schedule(proj, catalog_repo=cat_repo)
    assert len(sched) == 1
    assert "улитка" in sched[0].unit_or_fan_name.lower() or "вц 14-46" in sched[0].unit_or_fan_name.lower()
    assert sched[0].fan_power_kw == pytest.approx(1.10)

    # Specification check: scroll fan, flat->round transition 250×180->Ø250, roof cap ЗК-250, flex connectors, 3m duct pieces
    spec_rows = build_equipment_specification(proj, cat_repo)
    names = "\n".join(f"{r.name} | {r.model} | {r.qty} {r.unit}" for r in spec_rows)
    assert "Вентилятор радиальный вытяжной" in names
    assert "ППК-250×180-Ø250" in names
    assert "ЗК-250" in names
    assert "ГВК-250" in names
    assert "ГВП-250×180" in names
    # Horizontal ~3.6m + vertical 2.5m = ~6.1m -> ceil(6.1 / 3.0) = 3 pieces of 3.0m Ø250 duct
    duct_row = next(r for r in spec_rows if "КВ-250" in r.name and "L=3,0 м" in r.name)
    assert duct_row.unit == "шт."
    assert duct_row.qty >= 2.0

    # Geometry & 4-way rotation check
    for deg, expected_exh_nrm in (
        (0.0, (-1.0, 0.0)),
        (90.0, (0.0, -1.0)),
        (180.0, (1.0, 0.0)),
        (270.0, (0.0, 1.0)),
    ):
        rf.rotation_deg = deg
        ports = box_ports(rf)
        assert ports[UnitPort.EXHAUST][1] == expected_exh_nrm
        assert is_open_port(rf, UnitPort.DISCHARGE) is False
    w0, h0 = box_size(NetworkNode(system_id=1, node_type=NodeType.RADIAL_FAN, width_mm=700, height_mm=600, rotation_deg=0))
    w90, h90 = box_size(NetworkNode(system_id=1, node_type=NodeType.RADIAL_FAN, width_mm=700, height_mm=600, rotation_deg=90))
    assert (w0, h0) == (700.0, 600.0)
    assert (w90, h90) == (600.0, 700.0)

    rf.rotation_deg = 0.0
    bl = build_box_layout(rf)
    assert len(bl.circles) >= 3  # volute, impeller eye, upward stack symbol
    assert len(bl.polygons) >= 2

    # Export to PDF, PNG, DXF, Excel
    pdf_path = export_project_to_pdf(proj, tmp_path / "radial_project.pdf", cat_repo)
    png_path = export_project_to_png(proj, tmp_path / "radial_plan.png", cat_repo, dpi=120)
    dxf_path = export_project_to_dxf(proj, tmp_path / "radial_plan.dxf", cat_repo)
    xlsx_path = export_project_to_excel(proj, tmp_path / "radial_spec.xlsx", cat_repo)
    for p in (pdf_path, png_path, dxf_path, xlsx_path):
        assert p.exists() and p.stat().st_size > 500


def test_radial_fan_hybrid_horizontal_discharge_with_flat_to_round_reducer() -> None:
    """Hybrid mode: flat duct from DISCHARGE port -> REDUCER (250×180 -> Ø250) -> round duct -> outdoor OPEN_END."""
    cat_conn = open_connection(":memory:")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    proj_conn = open_connection(":memory:")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    exh = VentSystem(code="В2", name="Вытяжка с горизонтальным выбросом", system_type=SystemType.EXHAUST)
    repo.save_system(exh)
    assert exh.id is not None

    in_grille = NetworkNode(system_id=exh.id, node_type=NodeType.OPEN_END, x_mm=0.0, y_mm=0.0, label="ВРШ1", flow_m3h=1500.0)
    rf = NetworkNode(
        system_id=exh.id,
        node_type=NodeType.RADIAL_FAN,
        x_mm=3000.0,
        y_mm=0.0,
        label="ВР2",
        flow_m3h=1500.0,
        inlet_shape=DuctShape.ROUND,
        inlet_diameter_mm=250,
        outlet_shape=DuctShape.RECT,
        outlet_width_mm=250,
        outlet_height_mm=180,
        vertical_rise_mm=1200.0,
    )
    apply_box_defaults(rf)
    red = NetworkNode(system_id=exh.id, node_type=NodeType.REDUCER, x_mm=5000.0, y_mm=0.0, label="ПП1")
    out_end = NetworkNode(system_id=exh.id, node_type=NodeType.OPEN_END, x_mm=8000.0, y_mm=0.0, label="Выброс", flow_m3h=0.0)
    for n in (in_grille, rf, red, out_end):
        repo.save_node(n)

    s_suction = DuctSegment(
        system_id=exh.id,
        start_node_id=in_grille.id or 0,
        end_node_id=rf.id or 0,
        end_port=UnitPort.EXHAUST,
        diameter_mm=250,
        length_mm=2650.0,
    )
    s_flat = DuctSegment(
        system_id=exh.id,
        start_node_id=rf.id or 0,
        start_port=UnitPort.DISCHARGE,
        end_node_id=red.id or 0,
        duct_shape=DuctShape.RECT,
        rect_width_mm=250,
        rect_height_mm=180,
        diameter_mm=209,
        length_mm=1650.0,
    )
    s_round_out = DuctSegment(
        system_id=exh.id,
        start_node_id=red.id or 0,
        end_node_id=out_end.id or 0,
        duct_shape=DuctShape.ROUND,
        diameter_mm=250,
        length_mm=3000.0,
    )
    for s in (s_suction, s_flat, s_round_out):
        repo.save_segment(s)

    nodes = repo.list_nodes(exh.id)
    segs = repo.list_segments(exh.id)
    aero = calculate_network_aerodynamics(exh, nodes, segs, auto_distribute_flows=True)
    for s in segs:
        repo.save_segment(s)

    # Outdoor OPEN_END must NOT be counted as an indoor branch sink; total flow stays 1500 m3/h
    assert aero.total_flow_m3h == pytest.approx(1500.0)
    assert len(aero.branches) == 1
    # Both discharge segments carry the full 1500 m3/h in series
    by_id = {s.id: s for s in segs}
    assert by_id[s_flat.id].flow_m3h == pytest.approx(1500.0)
    assert by_id[s_round_out.id].flow_m3h == pytest.approx(1500.0)

    proj = repo.load_project()
    reducers = build_reducer_geometries(proj)
    assert len(reducers) == 1  # 250×180 -> Ø250 reducer rendered in 2D layout

    spec_rows = build_equipment_specification(proj, cat_repo)
    # Exactly ONE flat-to-round transition (on the REDUCER node, since flange 250×180 matches s_flat 250×180!)
    ppk_rows = [r for r in spec_rows if "Переход прям./кругл." in r.name]
    assert sum(r.qty for r in ppk_rows) == pytest.approx(1.0)
    # Vertical rise 1.2m + horizontal ~1.55m (with 10% reserve ~2.9–3.1m) -> counted in 3.0m pieces (шт.)
    rect_rows = [r for r in spec_rows if "Воздуховод прямоугольный" in r.name and "250×180" in r.name]
    assert len(rect_rows) == 1
    assert rect_rows[0].unit == "шт."
    assert rect_rows[0].qty >= 1.0


@pytest.mark.skipif(not HAS_LIBGL, reason="Qt GUI requires libGL.so.1 (runs on CI)")
def test_gui_radial_fan_snap_rotation_properties_and_rect_round_reducer() -> None:
    """Offscreen Qt test: library items, snap radial scroll fan onto exhaust duct, flat<->round reducer, properties."""
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from hvac_cad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    assert app is not None

    win = MainWindow()
    try:
        # 1. Verify LibraryDock has universal radial scroll fan, flat<->round reducer,
        #    and umbrellas placed under «Вытяжные решётки» (not «Установки»)!
        tree = win.library_dock._tree
        found_radial = False
        found_rect_round = False
        found_umbrella_in_exhaust = False
        found_round_umbrella_in_exhaust = False
        found_umbrella_in_units = False
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            top_title = top.text(0)
            for j in range(top.childCount()):
                ch = top.child(j)
                txt = ch.text(0)
                if "улитка" in txt.lower():
                    found_radial = True
                if "плоская ↔ круглая" in txt.lower():
                    found_rect_round = True
                if top_title == "Вытяжные решётки":
                    if "зонт вытяжной прямоугольный" in txt.lower():
                        found_umbrella_in_exhaust = True
                    if "зонт вытяжной круглый зк-" in txt.lower():
                        found_round_umbrella_in_exhaust = True
                if top_title == "Установки" and "зонт" in txt.lower():
                    found_umbrella_in_units = True
        assert found_radial
        assert found_rect_round
        assert found_umbrella_in_exhaust
        assert found_round_umbrella_in_exhaust
        assert not found_umbrella_in_units

        # 2. Build an exhaust duct Ø200 and snap a radial scroll fan right onto its open end
        sc = win.scene
        exh = sc._active_system_for_type(SystemType.EXHAUST)
        assert exh is not None and exh.id is not None
        n1 = NetworkNode(system_id=exh.id, node_type=NodeType.OPEN_END, x_mm=0.0, y_mm=0.0, label="ВРШ1")
        n2 = NetworkNode(system_id=exh.id, node_type=NodeType.OPEN_END, x_mm=4000.0, y_mm=0.0)
        win._persist_node(n1)
        win._persist_node(n2)
        sc._add_node_item(n1, exh.color_hex)
        sc._add_node_item(n2, exh.color_hex)
        seg = DuctSegment(system_id=exh.id, start_node_id=n1.id or 0, end_node_id=n2.id or 0, diameter_mm=200, length_mm=4000.0)
        win._persist_segment(seg)
        sc._add_duct_item(seg, n1, n2, exh.color_hex)

        assert sc._drop_radial_fan(0, 4000.0, 0.0, raw_pos=QPointF(4000.0, 0.0))
        rf_items = [it for it in sc._node_items.values() if it.node.node_type == NodeType.RADIAL_FAN]
        assert len(rf_items) == 1
        rf_item = rf_items[0]
        assert rf_item.node.inlet_diameter_mm == 200
        assert (rf_item.node.outlet_width_mm, rf_item.node.outlet_height_mm) == (220, 160)
        inc = sc.incident_ducts(rf_item.node.id)
        assert len(inc) == 1
        assert inc[0].segment.end_port == UnitPort.EXHAUST

        # 3. Drop «Переход плоская ↔ круглая труба» onto the exhaust duct -> splits into round + flat!
        assert sc._drop_rect_round_reducer(QPointF(1800.0, 0.0))
        shapes = {d.segment.duct_shape for d in sc._duct_items.values()}
        assert shapes == {DuctShape.ROUND, DuctShape.RECT}

        # 4. Inspect & edit RADIAL_FAN in PropertiesDock (rotate to 90°, flex connectors, rise H)
        props = win.props_dock
        props.set_selected_item(rf_item)
        assert not props._rf_rot_combo.isHidden()
        props._rf_rot_combo.setCurrentIndex(props._rf_rot_combo.findData(90))
        props._rf_rise_spin.setValue(2200.0)
        props._rf_flex_in_chk.setChecked(True)
        props._rf_flex_out_chk.setChecked(True)
        props._apply_changes()
        assert rf_item.node.rotation_deg == pytest.approx(90.0)
        assert rf_item.node.vertical_rise_mm == pytest.approx(2200.0)
        assert rf_item.node.flex_inlet is True
        assert rf_item.node.flex_outlet is True

        # 5. Unified «Скрыть надписи» button hides node/box titles too
        win._hide_all_labels_btn.setChecked(True)
        assert rf_item._text.isVisible() is False
        win._hide_all_labels_btn.setChecked(False)
        assert rf_item._text.isVisible() is True
    finally:
        win._dirty = False
        win.close()
