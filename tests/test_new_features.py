"""Автотесты новых возможностей: отводы 15°/30°/60°, дроссель-клапаны и зонт вытяжной 600×900."""
from __future__ import annotations

import math
import os
import sqlite3
from pathlib import Path

import pytest

from hvac_cad.calc import calc_damper_zeta, calc_elbow_zeta, calculate_network_aerodynamics
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.domain.enums import DuctRenderMode, FittingKind, NodeType, SystemType
from hvac_cad.domain.project_models import (
    DEFAULT_UMBRELLA_ZETA,
    DuctSegment,
    NetworkNode,
    VentSystem,
    apply_box_defaults,
    default_box_size_mm,
)
from hvac_cad.export import (
    build_equipment_specification,
    export_project_to_dxf,
    export_project_to_excel,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.export.duct_layout import build_box_layout, build_damper_layout, build_duct_layouts
from hvac_cad.gui.scene.box_geometry import segment_end_points
from hvac_cad.gui.scene.geometry import (
    elbow_bend_geometry,
    is_angle_multiple,
    snap_continuation_point,
    snap_ortho_angle,
)
from hvac_cad.gui.scene.smart_routing import plan_smart_extension, resolve_elbow_fitting


def test_catalog_elbows_15_30_60_and_legacy_db_migration(tmp_path: Path) -> None:
    # 1. Legacy DB with old CHECK constraint lacking elbow_15/30/60
    db_path = tmp_path / "legacy_catalog.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        CREATE TABLE manufacturers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            country TEXT NOT NULL DEFAULT '',
            website TEXT NOT NULL DEFAULT ''
        );
        INSERT INTO manufacturers (id, name) VALUES (1, 'Арктос');
        CREATE TABLE fitting_catalog (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (kind IN ('elbow_90', 'elbow_45', 'tee', 'reducer')),
            name TEXT NOT NULL,
            diameter_mm INTEGER NOT NULL CHECK (diameter_mm > 0),
            diameter2_mm INTEGER,
            angle_deg REAL NOT NULL DEFAULT 90.0,
            radius_ratio REAL NOT NULL DEFAULT 1.0,
            default_zeta REAL NOT NULL,
            manufacturer_id INTEGER REFERENCES manufacturers(id)
        );
        INSERT INTO fitting_catalog (id, kind, name, diameter_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id)
        VALUES (42, 'elbow_90', 'Отвод 90° Ø160', 160, 90.0, 1.0, 0.24, 1);
        """
    )
    conn.commit()

    # Run schema init + seed: must migrate CHECK constraint and populate 15°/30°/60° elbows
    init_catalog_schema(conn)
    seed_catalog_if_empty(conn)
    repo = CatalogRepository(conn)

    # Existing ID preserved
    e90_160 = repo.list_fittings(FittingKind.ELBOW_90, 160)
    assert any(item.id == 42 for item in e90_160)

    # All 5 standard elbow kinds present for all 19 round diameters
    for kind, expected_angle in (
        (FittingKind.ELBOW_15, 15.0),
        (FittingKind.ELBOW_30, 30.0),
        (FittingKind.ELBOW_45, 45.0),
        (FittingKind.ELBOW_60, 60.0),
        (FittingKind.ELBOW_90, 90.0),
    ):
        items = repo.list_fittings(kind=kind)
        assert len(items) == 19
        fit_160 = resolve_elbow_fitting(expected_angle, 160, repo)
        assert fit_160 is not None
        assert fit_160.kind == kind
        assert fit_160.angle_deg == pytest.approx(expected_angle)


def test_elbow_routing_snapping_and_geometry_15_30_60(tmp_path: Path) -> None:
    cat_conn = open_connection(tmp_path / "cat.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    repo = CatalogRepository(cat_conn)

    # Snapping at 15°, 30°, 60°
    for angle in (15.0, 30.0, 45.0, 60.0, 90.0):
        rad = math.radians(angle)
        raw_target = (1000.0 + 800.0 * math.cos(rad + 0.03), 800.0 * math.sin(rad + 0.03))
        sx, sy = snap_continuation_point((0.0, 0.0), (1000.0, 0.0), raw_target)
        assert is_angle_multiple((1000.0, 0.0), (sx, sy), step_deg=15.0)
        snapped_deg = math.degrees(math.atan2(sy, sx - 1000.0))
        assert snapped_deg == pytest.approx(angle, abs=0.2)

        # Smart extension promotes start_node to ELBOW with matching catalog item
        n_prev = NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0)
        n_start = NetworkNode(id=2, system_id=1, node_type=NodeType.OPEN_END, x_mm=1000.0, y_mm=0.0)
        step = plan_smart_extension(
            system_id=1,
            prev_node=n_prev,
            start_node=n_start,
            prev_diameter_mm=160,
            target_xy_mm=(sx, sy),
            new_diameter_mm=160,
            catalog_repo=repo,
        )
        assert n_start.node_type == NodeType.ELBOW
        assert step.inserted_elbow is not None
        assert step.inserted_elbow.angle_deg == pytest.approx(angle)

        # Bend arc geometry is valid for every angle
        eb = elbow_bend_geometry(
            (1000.0, 0.0),
            (-1.0, 0.0),
            (math.cos(rad), math.sin(rad)),
            160.0,
            1000.0,
            800.0,
        )
        assert eb is not None
        assert eb.turn_deg == pytest.approx(angle, abs=0.1)

    # Monotonicity of elbow local resistance
    assert 0.0 < calc_elbow_zeta(15.0) < calc_elbow_zeta(30.0) < calc_elbow_zeta(45.0) < calc_elbow_zeta(60.0) < calc_elbow_zeta(90.0)


def test_damper_and_umbrella_aerodynamics_spec_and_exports(tmp_path: Path) -> None:
    cat_conn = open_connection(tmp_path / "catalog.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    # Check default exhaust umbrella size is 600x900
    assert default_box_size_mm(NodeType.UMBRELLA) == (600.0, 900.0)

    proj_conn = open_connection(tmp_path / "kitchen_exhaust.hvac.sqlite")
    init_project_schema(proj_conn)
    proj_repo = ProjectRepository(proj_conn)

    sys_v1 = VentSystem(code="В1", name="Вытяжка В1", system_type=SystemType.EXHAUST, color_hex="#DD2222")
    proj_repo.save_system(sys_v1)
    assert sys_v1.id is not None

    # Exhaust fan -> 30° elbow -> inline damper -> exhaust umbrella (600x900)
    n_fan = NetworkNode(system_id=sys_v1.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, label="В1")
    fit_30 = resolve_elbow_fitting(30.0, 200, cat_repo)
    n_elbow30 = NetworkNode(
        system_id=sys_v1.id,
        node_type=NodeType.ELBOW,
        x_mm=1500.0,
        y_mm=0.0,
        fitting_catalog_id=fit_30.id if fit_30 else None,
    )
    # 30 deg ray for 2000 mm, then horizontal into umbrella
    rad30 = math.radians(30.0)
    dx30 = round(1200.0 * math.cos(rad30), 2)
    dy30 = round(1200.0 * math.sin(rad30), 2)
    fit_60 = resolve_elbow_fitting(60.0, 200, cat_repo)
    n_elbow60 = NetworkNode(
        system_id=sys_v1.id,
        node_type=NodeType.ELBOW,
        x_mm=1500.0 + dx30,
        y_mm=dy30,
        fitting_catalog_id=fit_60.id if fit_60 else None,
    )
    # After +60° from 30° we point straight down (+90° along Y)! Place inline damper and umbrella below
    ux = 1500.0 + dx30
    n_damper = NetworkNode(
        system_id=sys_v1.id,
        node_type=NodeType.DAMPER,
        x_mm=ux,
        y_mm=dy30 + 1000.0,
        rotation_deg=90.0,
        damper_angle_deg=0.0,
        label="ДК1",
    )
    n_umbrella = NetworkNode(
        system_id=sys_v1.id,
        node_type=NodeType.UMBRELLA,
        x_mm=ux,
        y_mm=dy30 + 2600.0,
        label="ЗВ1",
    )
    apply_box_defaults(n_umbrella)
    assert n_umbrella.width_mm == 600.0
    assert n_umbrella.height_mm == 900.0
    assert n_umbrella.zeta_override == pytest.approx(DEFAULT_UMBRELLA_ZETA)
    n_umbrella.flow_m3h = 600.0

    for node in (n_fan, n_elbow30, n_elbow60, n_damper, n_umbrella):
        proj_repo.save_node(node)

    # Verify pipe clips to top edge of 600x900 umbrella (y = center - 450)
    p_start, p_end = segment_end_points(n_damper, n_umbrella, None, None)
    assert p_end[1] == pytest.approx(n_umbrella.y_mm - 450.0)

    segs = [
        DuctSegment(system_id=sys_v1.id, start_node_id=n_fan.id, end_node_id=n_elbow30.id, diameter_mm=200, length_mm=1500.0),
        DuctSegment(system_id=sys_v1.id, start_node_id=n_elbow30.id, end_node_id=n_elbow60.id, diameter_mm=200, length_mm=1200.0),
        DuctSegment(system_id=sys_v1.id, start_node_id=n_elbow60.id, end_node_id=n_damper.id, diameter_mm=200, length_mm=1000.0),
        DuctSegment(system_id=sys_v1.id, start_node_id=n_damper.id, end_node_id=n_umbrella.id, diameter_mm=200, length_mm=1150.0),
    ]
    for s in segs:
        proj_repo.save_segment(s)

    project = proj_repo.load_project()
    fittings_map = {f.id: f for f in cat_repo.list_fittings() if f.id is not None}

    aero_open = calculate_network_aerodynamics(
        system=project.systems[0],
        nodes=project.nodes,
        segments=project.segments,
        fittings_by_id=fittings_map,
    )
    assert aero_open.total_flow_m3h == pytest.approx(600.0)

    # Throttle the damper to 45° -> pressure loss must increase substantially
    damper_loaded = next(n for n in project.nodes if n.node_type == NodeType.DAMPER)
    damper_loaded.damper_angle_deg = 45.0
    proj_repo.save_node(damper_loaded)
    project = proj_repo.load_project()

    aero_throttled = calculate_network_aerodynamics(
        system=project.systems[0],
        nodes=project.nodes,
        segments=project.segments,
        fittings_by_id=fittings_map,
    )
    assert calc_damper_zeta(45.0) > calc_damper_zeta(0.0)
    assert aero_throttled.main_ring_loss_pa > aero_open.main_ring_loss_pa + 20.0

    # Check box & damper layouts
    umb_loaded = next(n for n in project.nodes if n.node_type == NodeType.UMBRELLA)
    bl = build_box_layout(umb_loaded)
    assert bl is not None
    assert bl.rect == pytest.approx((ux - 300.0, umb_loaded.y_mm - 450.0, ux + 300.0, umb_loaded.y_mm + 450.0))
    assert len(bl.circles) == 1
    assert len(bl.lines) == 4  # 4 corner hip lines of pyramidal exhaust hood

    dg = build_damper_layout(damper_loaded, project)
    assert len(dg.body_corners) == 4
    assert len(dg.flange_lines) == 2

    layouts = build_duct_layouts(project)
    assert len(layouts) == 4

    # Check equipment specification rows
    spec_rows = build_equipment_specification(project, cat_repo)
    models = {r.model for r in spec_rows}
    names = {r.name for r in spec_rows}
    assert "КО-У-30-200" in models
    assert "КО-У-60-200" in models
    assert "РВК-200" in models
    assert "ЗВ-600×900-Ø200" in models
    assert "Зонт вытяжной 600×900 мм" in names

    # Verify all 4 exporters in both double-line and single-line modes
    for mode in (DuctRenderMode.DOUBLE_LINE, DuctRenderMode.SINGLE_LINE):
        project.meta.duct_render_mode = mode
        suffix = mode.value
        pdf_p = tmp_path / f"out_{suffix}.pdf"
        png_p = tmp_path / f"out_{suffix}.png"
        dxf_p = tmp_path / f"out_{suffix}.dxf"
        export_project_to_pdf(project, pdf_p, catalog_repo=cat_repo)
        export_project_to_png(project, png_p, catalog_repo=cat_repo)
        export_project_to_dxf(project, dxf_p, catalog_repo=cat_repo)
        assert pdf_p.stat().st_size > 1000
        assert png_p.stat().st_size > 1000
        assert dxf_p.stat().st_size > 500

    xlsx_p = tmp_path / "out.xlsx"
    export_project_to_excel(project, xlsx_p, catalog_repo=cat_repo)
    assert xlsx_p.stat().st_size > 1000


def test_gui_drag_drop_elbows_damper_and_umbrella(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))

    try:
        from PySide6.QtCore import QPointF
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        pytest.skip(f"Qt GUI libraries unavailable in headless container: {exc}")

    from hvac_cad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    scene = win.scene

    # 1. Place Exhaust Umbrella (default 600x900) onto empty plan
    assert scene._drop_box("umbrella", 2000.0, 2000.0, False, raw_pos=QPointF(2000.0, 2000.0)) is True
    umbrellas = [it.node for it in scene._node_items.values() if it.node.node_type == NodeType.UMBRELLA]
    assert len(umbrellas) == 1
    assert umbrellas[0].width_mm == 600.0
    assert umbrellas[0].height_mm == 900.0

    # 2. Build a straight duct segment and test dropping Damper + Elbows 15°/30°/60°
    exh = scene._systems_by_type[SystemType.EXHAUST]
    n1 = NetworkNode(system_id=exh.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, label="В1")
    n2 = NetworkNode(system_id=exh.id, node_type=NodeType.OPEN_END, x_mm=3000.0, y_mm=0.0)
    win._persist_node(n1)
    win._persist_node(n2)
    scene._add_node_item(n1, exh.color_hex)
    scene._add_node_item(n2, exh.color_hex)
    seg = DuctSegment(system_id=exh.id, start_node_id=n1.id, end_node_id=n2.id, diameter_mm=160, length_mm=3000.0)
    win._persist_segment(seg)
    scene._add_duct_item(seg, n1, n2, exh.color_hex)

    # Drop inline damper at x=1200
    assert scene._drop_damper(QPointF(1200.0, 0.0)) is True
    dampers = [it for it in scene._node_items.values() if it.node.node_type == NodeType.DAMPER]
    assert len(dampers) == 1

    # Drop 30° elbow onto the free end (3000, 0)
    assert scene._drop_elbow(30, QPointF(3000.0, 40.0)) is True
    elbows = [it for it in scene._node_items.values() if it.node.node_type == NodeType.ELBOW]
    assert len(elbows) == 1

    # Drop 15° elbow onto the middle of the second segment (around x=2100, y=0)
    assert scene._drop_elbow(15, QPointF(2100.0, -30.0)) is True
    elbows = [it for it in scene._node_items.values() if it.node.node_type == NodeType.ELBOW]
    assert len(elbows) == 2
    # Fan and inline damper remain anchored while the free tail rotates!
    assert n1.x_mm == pytest.approx(0.0) and n1.y_mm == pytest.approx(0.0)

    # Inspect umbrella, damper, and elbow in PropertiesDock without error
    umb_item = scene._node_items[umbrellas[0].id]
    win.props_dock.set_selected_item(umb_item)
    win.props_dock._box_w_spin.setValue(800.0)
    win.props_dock._box_h_spin.setValue(1000.0)
    win.props_dock._node_flow_spin.setValue(650.0)
    win.props_dock._apply_changes()
    assert umbrellas[0].width_mm == pytest.approx(800.0)
    assert umbrellas[0].height_mm == pytest.approx(1000.0)
    assert umbrellas[0].flow_m3h == pytest.approx(650.0)

    win.props_dock.set_selected_item(dampers[0])
    win.props_dock._damper_angle_spin.setValue(35.0)
    win.props_dock._apply_changes()
    assert dampers[0].node.damper_angle_deg == pytest.approx(35.0)
    win.props_dock._preview_widget.grab()

    win.props_dock.set_selected_item(elbows[0])
    win.props_dock._preview_widget.grab()
    idx_60 = win.props_dock._elbow_angle_combo.findData(60)
    assert idx_60 >= 0
    win.props_dock._elbow_angle_combo.setCurrentIndex(idx_60)
    win.props_dock._apply_changes()

    # Drop another exhaust umbrella directly onto the open end of the rotated duct
    open_ends = [
        it.node for it in scene._node_items.values()
        if it.node.node_type == NodeType.OPEN_END and len(scene.incident_ducts(it.node.id)) == 1
    ]
    assert len(open_ends) == 1
    oe_pos = QPointF(open_ends[0].x_mm, open_ends[0].y_mm)
    assert scene._drop_box("umbrella", oe_pos.x(), oe_pos.y(), False, raw_pos=oe_pos) is True
    all_umbrellas = [it.node for it in scene._node_items.values() if it.node.node_type == NodeType.UMBRELLA]
    assert len(all_umbrellas) == 2

    # Force full scene render to an offscreen QImage to verify all paint() methods (2-line & 1-line)
    from PySide6.QtGui import QImage, QPainter
    img = QImage(800, 600, QImage.Format.Format_ARGB32)
    painter = QPainter(img)
    scene.render(painter)
    scene.set_render_mode(DuctRenderMode.SINGLE_LINE)
    scene.render(painter)
    painter.end()

    # Delete damper -> merges two adjacent segments cleanly
    scene.clearSelection()
    dampers[0].setSelected(True)
    scene.delete_selected_items()
    assert not any(it.node.node_type == NodeType.DAMPER for it in scene._node_items.values())

    win.close()
    app.processEvents()
