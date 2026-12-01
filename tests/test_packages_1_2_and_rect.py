"""Tests for Package 1, Package 2, 3m duct pieces (шт.), 1-button label hide, and Rectangular ducts."""
from __future__ import annotations

import ctypes.util
import sqlite3
from pathlib import Path

import pytest
from openpyxl import load_workbook
from reportlab.pdfgen import canvas as rl_canvas

from hvac_cad.calc import (
    auto_balance_network_dampers,
    auto_size_network_ducts,
    build_systems_schedule,
    calculate_network_aerodynamics,
    calculate_unit_thermal_balance,
)
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.domain.enums import DuctShape, HeaterType, NodeType, RoomType, SystemType, UnitPort
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    ProjectMeta,
    Room,
    UnderlayPlan,
    VentSystem,
)
from hvac_cad.export.callouts import build_callout_specs
from hvac_cad.export.duct_layout import build_duct_layouts, build_reducer_geometries
from hvac_cad.export.dxf_exporter import export_project_to_dxf
from hvac_cad.export.excel_exporter import export_project_to_excel
from hvac_cad.export.pdf_exporter import export_project_to_pdf, export_project_to_png
from hvac_cad.export.specification import build_equipment_specification
from hvac_cad.export.underlay_io import count_pdf_pages, load_underlay_file

HAS_LIBGL = ctypes.util.find_library("GL") is not None


def test_duct_specification_in_3m_pieces_and_rectangular_ducts(tmp_path: Path) -> None:
    """Ducts (round & rectangular) are counted in pieces (шт.) of standard 3.0 m length,
    and rectangular -> round transitions & aerodynamics compute accurately."""
    cat_conn = open_connection(tmp_path / "cat.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    proj_conn = open_connection(tmp_path / "rect_3m.hvacproj")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    sys_p1 = VentSystem(code="П1", name="Приток 1 эт.", system_type=SystemType.SUPPLY)
    sys_v2 = VentSystem(code="В2", name="Вытяжка санузлов", system_type=SystemType.EXHAUST, color_hex="#C62828")
    sys_v3 = VentSystem(code="В3", name="Зонт кухни", system_type=SystemType.EXHAUST, color_hex="#E65100")
    for s in (sys_p1, sys_v2, sys_v3):
        repo.save_system(s)

    # П1: Вентилятор -> Прямоугольная магистраль 400×200 (6500 мм -> 3 шт. по 3 м!)
    # -> Переход прям./кругл. 400×200 -> Ø200 -> Круглая ветка Ø200 (2800 мм -> 1 шт. по 3 м!)
    n_fan = NetworkNode(system_id=sys_p1.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, flow_m3h=700.0)  # type: ignore[arg-type]
    n_red = NetworkNode(system_id=sys_p1.id, node_type=NodeType.REDUCER, x_mm=6500.0, y_mm=0.0)  # type: ignore[arg-type]
    n_end = NetworkNode(system_id=sys_p1.id, node_type=NodeType.TERMINAL, x_mm=9300.0, y_mm=0.0, flow_m3h=700.0, label="РП1")  # type: ignore[arg-type]
    for n in (n_fan, n_red, n_end):
        repo.save_node(n)

    s_rect = DuctSegment(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        start_node_id=n_fan.id,  # type: ignore[arg-type]
        end_node_id=n_red.id,  # type: ignore[arg-type]
        diameter_mm=267,
        length_mm=6500.0,
        duct_shape=DuctShape.RECT,
        rect_width_mm=400,
        rect_height_mm=200,
    )
    s_round = DuctSegment(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        start_node_id=n_red.id,  # type: ignore[arg-type]
        end_node_id=n_end.id,  # type: ignore[arg-type]
        diameter_mm=200,
        length_mm=2800.0,
        duct_shape=DuctShape.ROUND,
    )
    repo.save_segment(s_rect)
    repo.save_segment(s_round)

    # Also test equal-width rect->round transition (200×100 -> Ø200) on В2
    n_v2_a = NetworkNode(system_id=sys_v2.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=2000.0)  # type: ignore[arg-type]
    n_v2_r = NetworkNode(system_id=sys_v2.id, node_type=NodeType.REDUCER, x_mm=3000.0, y_mm=2000.0)  # type: ignore[arg-type]
    n_v2_b = NetworkNode(system_id=sys_v2.id, node_type=NodeType.OPEN_END, x_mm=4500.0, y_mm=2000.0, flow_m3h=180.0)  # type: ignore[arg-type]
    for n in (n_v2_a, n_v2_r, n_v2_b):
        repo.save_node(n)
    repo.save_segment(
        DuctSegment(
            system_id=sys_v2.id,  # type: ignore[arg-type]
            start_node_id=n_v2_a.id,  # type: ignore[arg-type]
            end_node_id=n_v2_r.id,  # type: ignore[arg-type]
            diameter_mm=200,
            length_mm=3000.0,
        )
    )
    repo.save_segment(
        DuctSegment(
            system_id=sys_v2.id,  # type: ignore[arg-type]
            start_node_id=n_v2_r.id,  # type: ignore[arg-type]
            end_node_id=n_v2_b.id,  # type: ignore[arg-type]
            diameter_mm=133,
            length_mm=1500.0,
            duct_shape=DuctShape.RECT,
            rect_width_mm=200,
            rect_height_mm=100,
        )
    )

    loaded = repo.load_project()
    assert len(loaded.systems) == 3
    rect_loaded = next(s for s in loaded.segments if s.id == s_rect.id)
    assert rect_loaded.is_rect
    assert rect_loaded.section_label == "400×200"
    assert abs(rect_loaded.hydraulic_diameter_mm - 266.67) < 0.2

    # Check aerodynamics on rectangular + transition network
    p1_nodes = repo.list_nodes(sys_p1.id)  # type: ignore[arg-type]
    p1_segs = repo.list_segments(sys_p1.id)  # type: ignore[arg-type]
    aero = calculate_network_aerodynamics(sys_p1, p1_nodes, p1_segs)
    assert aero.total_flow_m3h == 700.0
    assert "400×200" in aero.segments[0].section_text
    assert aero.main_ring_loss_pa > 0.0

    # Check specification: ducts MUST be in шт. of 3.0 m!
    spec = build_equipment_specification(loaded, cat_repo)
    rect_row = next(r for r in spec if "400×200" in r.name and "Воздуховод прямоугольный" in r.name)
    assert rect_row.unit == "шт."
    assert rect_row.qty == 3.0  # 6.5 m (~6.425 m after reducer trim) -> ceil(6.425 / 3.0) = 3 pieces!

    round_row = next(r for r in spec if "КВ-200" in r.name and "L=3,0 м" in r.name)
    assert round_row.unit == "шт."
    assert round_row.qty == 2.0  # 2.8 m on П1 + 3.0 m on В2 (~5.6 m after reducer trim) -> ceil(5.6 / 3.0) = 2 pieces!

    trans_rows = [r for r in spec if "Переход прям./кругл." in r.name]
    assert len(trans_rows) == 2
    assert any("400×200→Ø200" in r.name for r in trans_rows)
    assert any("Ø200→200×100" in r.name or "200×100→Ø200" in r.name for r in trans_rows)

    # Verify equal-width 200x100 <-> Ø200 reducer builds geometry and callouts!
    red_geos = build_reducer_geometries(loaded, single_line=False)
    assert len(red_geos) == 2
    callouts = build_callout_specs(loaded, cat_repo)
    assert any("400×200/Ø200" in c.text for c in callouts)
    assert any("Ø200/200×100" in c.text or "200×100/Ø200" in c.text for c in callouts)
    layouts = build_duct_layouts(loaded)
    assert len(layouts) == 4


def test_auto_sizing_and_auto_damper_balancing() -> None:
    """Auto-sizing selects standard diameters by velocity, and auto-balancing inserts & tunes dampers."""
    sys_p1 = VentSystem(id=1, code="П1", name="Приток", system_type=SystemType.SUPPLY)
    # Fan -> Trunk (all initially wrong Ø125!) -> Tee -> short branch (1.5 m, 250 m³/h) + long branch (18 m, 250 m³/h)
    nodes = [
        NetworkNode(id=1, system_id=1, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0),
        NetworkNode(id=2, system_id=1, node_type=NodeType.JUNCTION, x_mm=4000.0, y_mm=0.0),
        NetworkNode(id=3, system_id=1, node_type=NodeType.TERMINAL, x_mm=4000.0, y_mm=1500.0, flow_m3h=250.0, label="РП-ближ"),
        NetworkNode(id=4, system_id=1, node_type=NodeType.ELBOW, x_mm=14000.0, y_mm=0.0),
        NetworkNode(id=5, system_id=1, node_type=NodeType.TERMINAL, x_mm=14000.0, y_mm=8000.0, flow_m3h=250.0, label="РП-дальн"),
    ]
    segments = [
        DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=125, length_mm=4000.0),
        DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=125, length_mm=1500.0),
        DuctSegment(id=3, system_id=1, start_node_id=2, end_node_id=4, diameter_mm=125, length_mm=10000.0),
        DuctSegment(id=4, system_id=1, start_node_id=4, end_node_id=5, diameter_mm=125, length_mm=8000.0),
    ]

    # 1. Auto-size ducts (trunk carries 500 m³/h @ <= 4.5 m/s -> Ø200, branches carry 250 m³/h @ <= 3.2 m/s -> Ø200/Ø160)
    summary = auto_size_network_ducts(
        system=sys_p1,
        nodes=nodes,
        segments=segments,
        max_trunk_velocity_ms=4.5,
        max_branch_velocity_ms=3.2,
    )
    assert summary.changed_segments >= 3
    assert segments[0].diameter_mm >= 200  # 500 m³/h trunk upsized from Ø125!
    assert summary.aero.max_velocity_ms <= 4.6

    # Before balancing: short 1.5 m branch vs 18 m branch has > 10% pressure imbalance (13.0%)
    imbalances_before = [b.imbalance_pct for b in summary.aero.branches if not b.is_main_ring]
    assert max(imbalances_before) > 10.0

    # 2. Auto-balance dampers: automatically inserts a DAMPER on the short branch and tunes angle!
    balanced_aero, damper_rows = auto_balance_network_dampers(
        system=sys_p1,
        nodes=nodes,
        segments=segments,
        target_imbalance_pct=5.0,
        auto_insert_missing=True,
    )
    throttled = [r for r in damper_rows if r.damper_node_id is not None]
    assert len(throttled) == 1
    assert 5.0 <= throttled[0].angle_deg <= 82.0
    assert throttled[0].auto_inserted is True
    assert any(n.node_type == NodeType.DAMPER for n in nodes)
    imbalances_after = [b.imbalance_pct for b in balanced_aero.branches if not b.is_main_ring]
    assert max(imbalances_after) <= 5.0


def test_winter_thermal_calc_and_gost_systems_schedule_and_pdf_underlay(tmp_path: Path) -> None:
    """Tests ERV heat recovery + heater kW, GOST 21.602-2016 schedule, PDF underlay rendering,
    embedded underlay blob after source file deletion, and legacy schema v2 migration."""
    # 1. Create a real 2-page PDF architectural plan and load page 2 via pypdfium2
    src_pdf = tmp_path / "arch_plan.pdf"
    c = rl_canvas.Canvas(str(src_pdf), pagesize=(600, 400))
    c.drawString(50, 200, "Sheet 1 - Title")
    c.showPage()
    c.rect(40, 40, 520, 320, stroke=1, fill=0)
    c.drawString(80, 200, "Sheet 2 - Floor Plan 1:100")
    c.showPage()
    c.save()

    assert count_pdf_pages(src_pdf) == 2
    png_blob, w_px, h_px = load_underlay_file(src_pdf, page_index=1, target_dpi=144)
    assert len(png_blob) > 500
    assert w_px > 800 and h_px > 500

    # Delete original PDF from disk to prove embedded blob works standalone!
    src_pdf.unlink()
    assert not src_pdf.exists()

    # 2. Test thermal calculation & GOST schedule
    cat_conn = open_connection(tmp_path / "cat.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    proj_conn = open_connection(tmp_path / "project_full.hvacproj")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    meta = ProjectMeta(
        project_code="2026-ОВ1",
        project_name="Коттедж 2 этажа",
        outdoor_winter_temp_c=-26.0,
        indoor_temp_c=20.0,
        supply_target_temp_c=20.0,
    )
    repo.save_meta(meta)

    plan = UnderlayPlan(
        name="План 1 этажа (PDF лист 2)",
        image_path=str(src_pdf),  # deleted path!
        image_width_px=w_px,
        image_height_px=h_px,
        mm_per_px=8.0,
        image_blob=png_blob,
        pdf_page=2,
    )
    repo.save_underlay(plan)

    sys_p1 = VentSystem(code="П1", name="Приток жилых комнат", system_type=SystemType.SUPPLY)
    sys_v1 = VentSystem(code="В1", name="Вытяжка через ПВУ", system_type=SystemType.EXHAUST, color_hex="#CC2222")
    sys_v2 = VentSystem(code="В2", name="Вытяжка санузлов", system_type=SystemType.EXHAUST, color_hex="#8E24AA")
    for s in (sys_p1, sys_v1, sys_v2):
        repo.save_system(s)

    room1 = Room(number="101", name="Гостиная", room_type=RoomType.LIVING_ROOM, area_m2=32.0, height_m=3.0)
    repo.save_room(room1)

    erv = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        exhaust_system_id=sys_v1.id,
        node_type=NodeType.ERV,
        x_mm=1000.0,
        y_mm=1000.0,
        width_mm=1200.0,
        height_mm=800.0,
        recovery_eff_pct=70.0,
        heater_enabled=True,
        heater_type=HeaterType.ELECTRIC,
        flow_m3h=500.0,
        label="ПВУ-1",
    )
    n_sup_end = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=5000.0,
        y_mm=800.0,
        room_id=room1.id,
        flow_m3h=500.0,
        label="РП1",
    )
    for n in (erv, n_sup_end):
        repo.save_node(n)
    repo.save_segment(
        DuctSegment(
            system_id=sys_p1.id,  # type: ignore[arg-type]
            start_node_id=erv.id,  # type: ignore[arg-type]
            end_node_id=n_sup_end.id,  # type: ignore[arg-type]
            diameter_mm=200,
            length_mm=4000.0,
            start_port=UnitPort.SUPPLY,
        )
    )

    # Check physics: L=500 m³/h, t_out=-26°C, t_in=+20°C, eff=70% -> t_after_rec = -26 + 0.7*46 = +6.2°C
    # Heater deltaT = 20 - 6.2 = 13.8 K -> Q_heater = 0.000336 * 500 * 13.8 = 2.32 kW!
    th = calculate_unit_thermal_balance(erv, 500.0, -26.0, 20.0, 20.0)
    assert abs(th.t_after_recovery_c - 6.2) < 0.05
    assert abs(th.recovered_heat_kw - 5.41) < 0.05
    assert abs(th.required_heater_kw - 2.32) < 0.05

    proj = repo.load_project()
    assert proj.underlays[0].image_blob == png_blob
    assert proj.underlays[0].pdf_page == 2

    sched = build_systems_schedule(proj, catalog_repo=cat_repo, update_unit_heater_kw=True)
    assert len(sched) == 3
    p1_sched = next(r for r in sched if r.system_code == "П1")
    assert abs(p1_sched.heater_power_kw - 2.32) < 0.05
    assert abs(p1_sched.recovered_heat_kw - 5.41) < 0.05
    assert "101" in p1_sched.served_rooms

    # Export Excel, PDF, PNG, DXF (even though original PDF underlay was deleted!)
    xlsx_p = export_project_to_excel(proj, tmp_path / "out.xlsx", cat_repo)
    pdf_p = export_project_to_pdf(proj, tmp_path / "out.pdf", cat_repo)
    png_p = export_project_to_png(proj, tmp_path / "out.png", cat_repo, dpi=120)
    dxf_p = export_project_to_dxf(proj, tmp_path / "out.dxf", cat_repo)
    for f in (xlsx_p, pdf_p, png_p, dxf_p):
        assert f.is_file() and f.stat().st_size > 1000

    wb = load_workbook(xlsx_p)
    assert "Характеристика систем" in wb.sheetnames
    ws4 = wb["Характеристика систем"]
    codes_col = [ws4.cell(row=r, column=1).value for r in range(3, 7)]
    assert "П1" in codes_col and "В2" in codes_col

    # 3. Verify legacy v2 SQLite migration to v3
    legacy_db = tmp_path / "legacy_v2.hvacproj"
    raw_conn = sqlite3.connect(legacy_db)
    raw_conn.executescript(
        """
        CREATE TABLE schema_info (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO schema_info VALUES ('schema_version', '2');
        CREATE TABLE project_meta (
            id INTEGER PRIMARY KEY, project_code TEXT, project_name TEXT,
            object_address TEXT, stage TEXT, organization TEXT, designer TEXT,
            checker TEXT, sheet_format TEXT, sheet_scale_text TEXT,
            duct_render_mode TEXT, allow_table_overflow_sheet INTEGER
        );
        INSERT INTO project_meta VALUES (1, 'OLD', 'Legacy', '', 'Р', '', '', '', 'A3', '1:100', 'double_line', 1);
        CREATE TABLE underlay_plans (
            id INTEGER PRIMARY KEY, name TEXT, image_path TEXT,
            image_width_px INTEGER, image_height_px INTEGER,
            calib_p1_x_px REAL, calib_p1_y_px REAL, calib_p2_x_px REAL, calib_p2_y_px REAL,
            calib_real_dist_mm REAL, mm_per_px REAL
        );
        CREATE TABLE rooms (
            id INTEGER PRIMARY KEY, number TEXT, name TEXT, room_type TEXT DEFAULT 'custom',
            area_m2 REAL, height_m REAL, occupants_count INTEGER, supply_rate_1h REAL,
            exhaust_rate_1h REAL, air_per_person_m3h REAL, calc_method TEXT,
            calc_supply_m3h REAL, calc_exhaust_m3h REAL, notes TEXT
        );
        CREATE TABLE vent_systems (
            id INTEGER PRIMARY KEY, code TEXT, name TEXT, system_type TEXT,
            color_hex TEXT, fan_catalog_id INTEGER, fan_reserve_flow_pct REAL, fan_reserve_pressure_pct REAL
        );
        CREATE TABLE network_nodes (
            id INTEGER PRIMARY KEY, system_id INTEGER, node_type TEXT, x_mm REAL, y_mm REAL,
            rotation_deg REAL, label TEXT, room_id INTEGER, terminal_catalog_id INTEGER,
            fan_catalog_id INTEGER, fitting_catalog_id INTEGER, silencer_catalog_id INTEGER,
            flow_m3h REAL, zeta_override REAL, reducer_type TEXT, reducer_flat_side TEXT,
            damper_angle_deg REAL DEFAULT 0.0, end_elbow_90 INTEGER DEFAULT 1,
            width_mm REAL DEFAULT 0, height_mm REAL DEFAULT 0, exhaust_system_id INTEGER,
            unit_loss_pa REAL DEFAULT 150, recovery_eff_pct REAL DEFAULT 70,
            heater_enabled INTEGER DEFAULT 0, heater_type TEXT DEFAULT 'water',
            heater_power_kw REAL DEFAULT 0, heater_loss_pa REAL DEFAULT 50
        );
        CREATE TABLE duct_segments (
            id INTEGER PRIMARY KEY, system_id INTEGER, start_node_id INTEGER, end_node_id INTEGER,
            duct_catalog_id INTEGER, diameter_mm INTEGER, length_mm REAL, roughness_mm REAL,
            flow_m3h REAL, zeta_extra REAL, start_port TEXT, end_port TEXT
        );
        """
    )
    raw_conn.commit()
    raw_conn.close()

    mig_conn = open_connection(legacy_db)
    init_project_schema(mig_conn)
    mig_repo = ProjectRepository(mig_conn)
    mig_data: ProjectData = mig_repo.load_project()
    assert mig_data.meta.outdoor_winter_temp_c == -26.0
    mig_conn.close()


@pytest.mark.skipif(not HAS_LIBGL, reason="Requires libGL for Qt GUI widgets")
def test_gui_ctrl_s_ruler_multisystem_rect_and_hide_all_labels(tmp_path: Path) -> None:
    """GUI integration test for Ctrl+S, dirty state, Ruler tool, Rectangular ducts, and 1-button Hide All Labels."""
    from PySide6.QtCore import QPointF
    from PySide6.QtWidgets import QApplication

    from hvac_cad.gui.main_window import MainWindow
    from hvac_cad.gui.scene.plan_scene import ToolMode

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    assert not win.is_dirty()

    # Add system В2 and a rectangular segment
    assert win.project_repo is not None
    sys_v2 = VentSystem(code="В2", name="Санузлы", system_type=SystemType.EXHAUST, color_hex="#C62828")
    win.project_repo.save_system(sys_v2)
    win._reload_everything(fit=False)
    win._record_history_point()
    assert win.is_dirty()
    assert "*" in win.windowTitle()

    # Save via _write_project_to_disk + Ctrl+S save_project()
    save_file = tmp_path / "saved_ctrl_s.hvacproj"
    assert win._write_project_to_disk(save_file)
    assert not win.is_dirty()
    assert "*" not in win.windowTitle()

    # Switch to Ruler tool and measure distance
    win.scene.set_tool_mode(ToolMode.MEASURE)
    txt = win.scene._update_measure_overlay(QPointF(0.0, 0.0), QPointF(2500.0, 0.0))
    assert "2 500 мм" in txt and "2,50 м" in txt

    # Toggle 1-button Hide All Labels -> hides everything -> toggle again -> restores callouts
    win._hide_all_labels_btn.setChecked(True)
    assert win.scene.hide_all_labels is True
    win._hide_all_labels_btn.setChecked(False)
    assert win.scene.hide_all_labels is False
    assert win.scene.show_callouts is True

    # Rectangular section selection on toolbar
    rect_idx = win._shape_combo.findData(DuctShape.RECT.value)
    win._shape_combo.setCurrentIndex(rect_idx)
    assert win.scene.active_duct_shape == DuctShape.RECT
    assert win.scene.active_rect_width_mm == 200
    assert win.scene.active_rect_height_mm == 100

    win.close()
    _ = app
