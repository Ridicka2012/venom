"""Базовые автотесты целостности проекта HVAC CAD MVP (код, БД, геометрия, расчёты, экспорт, GUI)."""
from __future__ import annotations

import ast
import os
from pathlib import Path

import pytest

from hvac_cad.calc import (
    calculate_building_air_balance,
    calculate_network_aerodynamics,
    select_fans_for_network,
)
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.domain.enums import AirCalcMethod, NodeType, SystemType
from hvac_cad.domain.project_models import DuctSegment, NetworkNode, Room, VentSystem
from hvac_cad.export import (
    export_project_to_dxf,
    export_project_to_excel,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.gui.scene.geometry import calc_segment_length_mm, elbow_bend_geometry
from hvac_cad.gui.scene.smart_routing import detect_turn_angle_deg


def test_all_python_modules_parse_cleanly() -> None:
    src_root = Path(__file__).resolve().parent.parent / "app" / "src" / "hvac_cad"
    py_files = sorted(src_root.rglob("*.py"))
    assert len(py_files) >= 45
    for path in py_files:
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def test_pure_cad_geometry_and_routing() -> None:
    assert calc_segment_length_mm((0.0, 0.0), (3000.0, 4000.0)) == pytest.approx(5000.0)
    turn = detect_turn_angle_deg((0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0))
    assert turn == pytest.approx(90.0)
    eb = elbow_bend_geometry((1000.0, 0.0), (-1.0, 0.0), (0.0, 1.0), 200.0, 1000.0, 1000.0)
    assert eb is not None
    assert eb.turn_deg == pytest.approx(90.0)


def test_catalog_seed_and_project_roundtrip(tmp_path: Path) -> None:
    cat_conn = open_connection(tmp_path / "catalog.db")
    init_catalog_schema(cat_conn)
    assert seed_catalog_if_empty(cat_conn) is True
    cat_repo = CatalogRepository(cat_conn)

    assert len(cat_repo.list_ducts()) >= 19
    assert len(cat_repo.list_fans()) > 0
    assert len(cat_repo.list_terminals()) > 0
    assert len(cat_repo.list_silencers()) > 0

    proj_conn = open_connection(tmp_path / "demo.hvac.sqlite")
    init_project_schema(proj_conn)
    proj_repo = ProjectRepository(proj_conn)

    room = Room(
        number="101",
        name="Офис",
        area_m2=30.0,
        height_m=3.0,
        occupants_count=4,
        calc_method=AirCalcMethod.MAX_OF_RATE_AND_PEOPLE,
    )
    proj_repo.save_room(room)

    balance = calculate_building_air_balance(proj_repo.load_project().rooms)
    assert balance.total_supply_m3h == 240.0

    sys_p1 = VentSystem(code="П1", name="Приток П1", system_type=SystemType.SUPPLY)
    proj_repo.save_system(sys_p1)
    assert sys_p1.id is not None

    n_fan = NetworkNode(system_id=sys_p1.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0)
    n_term = NetworkNode(
        system_id=sys_p1.id,
        node_type=NodeType.TERMINAL,
        x_mm=3000.0,
        y_mm=0.0,
        flow_m3h=240.0,
    )
    proj_repo.save_node(n_fan)
    proj_repo.save_node(n_term)
    assert n_fan.id is not None and n_term.id is not None

    seg = DuctSegment(
        system_id=sys_p1.id,
        start_node_id=n_fan.id,
        end_node_id=n_term.id,
        diameter_mm=160,
        length_mm=3000.0,
    )
    proj_repo.save_segment(seg)

    project = proj_repo.load_project()
    aero = calculate_network_aerodynamics(
        system=project.systems[0],
        nodes=project.nodes,
        segments=project.segments,
    )
    assert aero.total_flow_m3h == 240.0
    assert aero.main_ring_loss_pa > 0.0

    candidates = select_fans_for_network(
        cat_repo.list_fans(),
        aero.total_flow_m3h,
        aero.main_ring_loss_pa,
        preferred_diameter_mm=160,
    )
    assert len(candidates) > 0

    pdf_path = tmp_path / "sheet.pdf"
    png_path = tmp_path / "sheet.png"
    xlsx_path = tmp_path / "spec.xlsx"
    dxf_path = tmp_path / "plan.dxf"

    export_project_to_pdf(project, pdf_path, catalog_repo=cat_repo)
    export_project_to_png(project, png_path, catalog_repo=cat_repo)
    export_project_to_excel(project, xlsx_path, catalog_repo=cat_repo)
    export_project_to_dxf(project, dxf_path, catalog_repo=cat_repo)

    assert pdf_path.stat().st_size > 1000
    assert png_path.stat().st_size > 1000
    assert xlsx_path.stat().st_size > 1000
    assert dxf_path.stat().st_size > 500


def test_gui_offscreen_instantiation(tmp_path: Path, monkeypatch) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setenv("APPDATA", str(tmp_path))

    try:
        from PySide6.QtWidgets import QApplication
    except ImportError as exc:
        pytest.skip(f"Qt GUI libraries unavailable in headless container: {exc}")

    from hvac_cad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    assert win.windowTitle().startswith("HVAC CAD MVP")
    win.close()
    app.processEvents()
