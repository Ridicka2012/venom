"""Tests for Item #7 (room actual vs. normative airflow & distribution) and supply grilles."""

from __future__ import annotations

import ctypes.util
import os
from pathlib import Path

import openpyxl
import pytest
from hvac_cad.calc import (
    apply_room_type_preset,
    calculate_project_room_coverage,
    calculate_room_air_exchange,
    distribute_room_norm_flows_to_nodes,
)
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.domain.enums import (
    NodeType,
    RoomType,
    SystemType,
    TerminalKind,
    UnitPort,
)
from hvac_cad.domain.project_models import DuctSegment, NetworkNode, Room, VentSystem
from hvac_cad.export import (
    export_project_to_dxf,
    export_project_to_excel,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.export.callouts import build_callout_specs
from hvac_cad.export.specification import build_equipment_specification

HAS_LIBGL = ctypes.util.find_library("GL") is not None or os.name == "nt"


def test_supply_and_exhaust_grilles_seeded_and_exported(tmp_path: Path) -> None:
    cat_conn = open_connection(tmp_path / "cat.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)

    grilles = cat_repo.list_terminals(kind=TerminalKind.GRILLE)
    names = [g.model_name for g in grilles]
    supply_grilles = [n for n in names if "приточ" in n.lower()]
    exhaust_grilles = [n for n in names if "вытяж" in n.lower()]
    assert len(supply_grilles) >= 12
    assert any("АМН-К 160" in n for n in supply_grilles)
    assert any("АДН-К 200" in n for n in supply_grilles)
    assert any("АРН-К 250" in n for n in supply_grilles)
    assert len(exhaust_grilles) >= 5

    # Имитируем старый каталог без приточных решёток -> проверяем авто-дозаполнение
    cat_conn.execute("DELETE FROM terminal_catalog WHERE model_name LIKE '%приточ%'")
    assert seed_catalog_if_empty(cat_conn) is True
    grilles_after = cat_repo.list_terminals(kind=TerminalKind.GRILLE)
    assert sum(1 for g in grilles_after if "приточ" in g.model_name.lower()) >= 12

    # Проверяем экспорт приточной и вытяжной решётки в PDF, PNG, DXF и спецификацию
    sup_g = next(g for g in grilles_after if "Решётка приточная АМН-К 160" in g.model_name)
    exh_g = next(g for g in grilles_after if "вытяж" in g.model_name.lower())

    proj_conn = open_connection(tmp_path / "grilles.hvac.sqlite")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    sys_p1 = VentSystem(code="П1", name="Приток", system_type=SystemType.SUPPLY)
    sys_v1 = VentSystem(code="В1", name="Вытяжка", system_type=SystemType.EXHAUST, color_hex="#CC2222")
    repo.save_system(sys_p1)
    repo.save_system(sys_v1)

    n_fan = NetworkNode(system_id=sys_p1.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=0.0, flow_m3h=200.0)  # type: ignore[arg-type]
    n_rp = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=3000.0,
        y_mm=0.0,
        terminal_catalog_id=sup_g.id,
        flow_m3h=180.0,
        label="РП1",
    )
    n_fan_v = NetworkNode(system_id=sys_v1.id, node_type=NodeType.FAN, x_mm=0.0, y_mm=2000.0, flow_m3h=180.0)  # type: ignore[arg-type]
    n_rv = NetworkNode(
        system_id=sys_v1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=3000.0,
        y_mm=2000.0,
        terminal_catalog_id=exh_g.id,
        flow_m3h=160.0,
        label="РВ1",
    )
    for n in (n_fan, n_rp, n_fan_v, n_rv):
        repo.save_node(n)
    repo.save_segment(
        DuctSegment(system_id=sys_p1.id, start_node_id=n_fan.id, end_node_id=n_rp.id, diameter_mm=160, length_mm=3000.0)  # type: ignore[arg-type]
    )
    repo.save_segment(
        DuctSegment(system_id=sys_v1.id, start_node_id=n_fan_v.id, end_node_id=n_rv.id, diameter_mm=160, length_mm=3000.0)  # type: ignore[arg-type]
    )

    proj = repo.load_project()
    spec_rows = build_equipment_specification(proj, cat_repo)
    assert any("АМН-К 160" in r.model or "АМН-К 160" in r.name for r in spec_rows)
    callouts = build_callout_specs(proj, cat_repo)
    assert any("Решётка приточная АМН-К 160" in c.text for c in callouts)

    pdf_p = export_project_to_pdf(proj, tmp_path / "sheet.pdf", cat_repo)
    png_p = export_project_to_png(proj, tmp_path / "sheet.png", cat_repo)
    dxf_p = export_project_to_dxf(proj, tmp_path / "sheet.dxf", cat_repo)
    assert pdf_p.stat().st_size > 1000
    assert png_p.stat().st_size > 5000
    assert dxf_p.stat().st_size > 1000
    proj_conn.close()
    cat_conn.close()


def test_item7_room_coverage_statuses_outdoor_exclusion_and_auto_distribute(tmp_path: Path) -> None:
    proj_conn = open_connection(tmp_path / "item7.hvac.sqlite")
    init_project_schema(proj_conn)
    repo = ProjectRepository(proj_conn)

    sys_p1 = VentSystem(code="П1", name="Приток П1", system_type=SystemType.SUPPLY)
    sys_v1 = VentSystem(code="В1", name="Вытяжка В1", system_type=SystemType.EXHAUST, color_hex="#CC2222")
    repo.save_system(sys_p1)
    repo.save_system(sys_v1)

    r_bed = apply_room_type_preset(Room(number="101", name="Спальня", area_m2=16.0, height_m=2.8), RoomType.BEDROOM)
    r_kit = apply_room_type_preset(Room(number="102", name="Кухня", area_m2=10.0, height_m=2.7), RoomType.KITCHEN_GAS)
    r_bath = apply_room_type_preset(Room(number="103", name="Ванная", area_m2=4.0, height_m=2.7), RoomType.BATHROOM)
    for r in (r_bed, r_kit, r_bath):
        calculate_room_air_exchange(r, update_room=True)
        repo.save_room(r)

    # ПВУ с уличными патрубками INTAKE / DISCHARGE (не должны попадать в непривязанные комнатные точки!)
    erv = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.ERV,
        x_mm=0.0,
        y_mm=0.0,
        width_mm=1000.0,
        height_mm=600.0,
        exhaust_system_id=sys_v1.id,
        flow_m3h=300.0,
    )
    n_intake = NetworkNode(system_id=sys_p1.id, node_type=NodeType.OPEN_END, x_mm=-1500.0, y_mm=-150.0)  # type: ignore[arg-type]
    n_disch = NetworkNode(system_id=sys_v1.id, node_type=NodeType.OPEN_END, x_mm=-1500.0, y_mm=150.0)  # type: ignore[arg-type]
    n_junc = NetworkNode(system_id=sys_p1.id, node_type=NodeType.JUNCTION, x_mm=2000.0, y_mm=-150.0)  # type: ignore[arg-type]
    # 2 приточные решётки в Спальне 101 с заниженным расходом 40 + 40 = 80 < 120 (дефицит!)
    n_rp1 = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=4000.0,
        y_mm=-800.0,
        room_id=r_bed.id,
        flow_m3h=40.0,
        label="РП1",
    )
    n_rp2 = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=4000.0,
        y_mm=500.0,
        room_id=r_bed.id,
        flow_m3h=40.0,
        label="РП2",
    )
    # Ошибочная приточная точка в Ванной 103 (норма П=0 -> избыток / приток в выт. зону)
    n_wrong_sup = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=2000.0,
        y_mm=-1500.0,
        room_id=r_bath.id,
        flow_m3h=50.0,
        label="РП3",
    )
    # Вытяжной зонт пока НЕ привязан к Кухне 102
    n_hood = NetworkNode(
        system_id=sys_v1.id,  # type: ignore[arg-type]
        node_type=NodeType.UMBRELLA,
        x_mm=3500.0,
        y_mm=1500.0,
        width_mm=900.0,
        height_mm=600.0,
        room_id=None,
        flow_m3h=80.0,
        label="Зонт",
    )
    # Вытяжная решётка в Ванной 103
    n_rv_bath = NetworkNode(
        system_id=sys_v1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=2000.0,
        y_mm=1500.0,
        room_id=r_bath.id,
        flow_m3h=25.0,
        label="РВ1",
    )
    for n in (erv, n_intake, n_disch, n_junc, n_rp1, n_rp2, n_wrong_sup, n_hood, n_rv_bath):
        repo.save_node(n)

    repo.save_segment(
        DuctSegment(
            system_id=sys_p1.id,  # type: ignore[arg-type]
            start_node_id=n_intake.id,  # type: ignore[arg-type]
            end_node_id=erv.id,  # type: ignore[arg-type]
            diameter_mm=160,
            length_mm=1500.0,
            end_port=UnitPort.INTAKE,
        )
    )
    repo.save_segment(
        DuctSegment(
            system_id=sys_v1.id,  # type: ignore[arg-type]
            start_node_id=erv.id,  # type: ignore[arg-type]
            end_node_id=n_disch.id,  # type: ignore[arg-type]
            diameter_mm=160,
            length_mm=1500.0,
            start_port=UnitPort.DISCHARGE,
        )
    )
    repo.save_segment(
        DuctSegment(
            system_id=sys_p1.id,  # type: ignore[arg-type]
            start_node_id=erv.id,  # type: ignore[arg-type]
            end_node_id=n_junc.id,  # type: ignore[arg-type]
            diameter_mm=160,
            length_mm=2000.0,
            start_port=UnitPort.SUPPLY,
        )
    )
    for end_n in (n_rp1, n_rp2, n_wrong_sup):
        repo.save_segment(
            DuctSegment(
                system_id=sys_p1.id,  # type: ignore[arg-type]
                start_node_id=n_junc.id,  # type: ignore[arg-type]
                end_node_id=end_n.id,  # type: ignore[arg-type]
                diameter_mm=125,
                length_mm=1800.0,
            )
        )
    for exh_n in (n_hood, n_rv_bath):
        repo.save_segment(
            DuctSegment(
                system_id=sys_v1.id,  # type: ignore[arg-type]
                start_node_id=exh_n.id,  # type: ignore[arg-type]
                end_node_id=erv.id,  # type: ignore[arg-type]
                diameter_mm=125,
                length_mm=2500.0,
                end_port=UnitPort.EXHAUST,
            )
        )

    proj = repo.load_project()
    cov1 = calculate_project_room_coverage(proj)
    # Уличные n_intake / n_disch НЕ попали в unassigned, а непривязанный Зонт — попал!
    assert cov1.unassigned_node_ids == [n_hood.id]
    by_num = {b.room_number: b for b in cov1.room_balances}
    assert by_num["101"].status == "deficit"
    assert by_num["101"].actual_supply_m3h == pytest.approx(80.0)
    assert by_num["102"].status == "unassigned"
    assert by_num["103"].status == "excess"

    # Исправляем привязку: удаляем ошибочный приток из ванной, привязываем Зонт к Кухне 102
    repo.delete_node(n_wrong_sup.id)  # type: ignore[arg-type]
    n_hood.room_id = r_kit.id
    repo.save_node(n_hood)

    proj2 = repo.load_project()
    modified = distribute_room_norm_flows_to_nodes(proj2)
    for n in modified:
        repo.save_node(n)

    proj3 = repo.load_project()
    cov3 = calculate_project_room_coverage(proj3)
    assert cov3.unassigned_node_ids == []
    assert cov3.warnings == []
    for bal in cov3.room_balances:
        assert bal.status == "ok"
        assert bal.status_text == "Норма выполнена"
    by_num3 = {b.room_number: b for b in cov3.room_balances}
    # 120 м³/ч спальни разделились ровно по 60 + 60 м³/ч на РП1 и РП2, а Кухня получила 100 м³/ч!
    assert by_num3["101"].actual_supply_m3h == pytest.approx(120.0)
    assert by_num3["102"].actual_exhaust_m3h == pytest.approx(100.0)
    assert by_num3["103"].actual_exhaust_m3h == pytest.approx(25.0)

    xlsx_path = export_project_to_excel(proj3, tmp_path / "item7.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb["Воздухообмен"]
    assert ws.cell(row=2, column=10).value == "Приток норма, м³/ч"
    assert ws.cell(row=2, column=11).value == "Приток факт, м³/ч"
    assert ws.cell(row=2, column=14).value == "Статус сети"
    assert ws.cell(row=3, column=11).value == 120.0
    assert ws.cell(row=3, column=14).value == "Норма выполнена"
    proj_conn.close()


@pytest.mark.skipif(not HAS_LIBGL, reason="libGL unavailable in container")
def test_gui_item7_room_assignment_library_grilles_and_distribute(tmp_path: Path) -> None:
    from hvac_cad.gui.main_window import MainWindow
    from hvac_cad.gui.panels.rooms_dock import RoomsDock
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    assert app is not None

    cat_conn = open_connection(tmp_path / "gui_cat.db")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)

    win = MainWindow(cat_conn)
    # 1. Проверяем разделы «Приточные решётки» и «Вытяжные решётки» в библиотеке
    top_titles = [
        win.library_dock._tree.topLevelItem(i).text(0)
        for i in range(win.library_dock._tree.topLevelItemCount())
    ]
    assert "Приточные решётки" in top_titles
    assert "Вытяжные решётки" in top_titles
    sup_cat = win.library_dock._tree.topLevelItem(top_titles.index("Приточные решётки"))
    assert sup_cat.childCount() >= 12

    # 2. Добавляем Спальню (норма П=120, В=0)
    idx_bed = win.rooms_dock._new_room_type_combo.findData(RoomType.BEDROOM.value)
    win.rooms_dock._new_room_type_combo.setCurrentIndex(idx_bed)
    win.rooms_dock._add_room()
    room = win.rooms_dock._rooms[0]
    assert room.id is not None

    # 3. Размещаем 2 приточные решётки в системе П1 и привязываем их через PropertiesDock
    assert win.project_repo is not None
    sys_p1 = next(s for s in win.project_repo.list_systems() if s.system_type == SystemType.SUPPLY)
    sup_grille = next(
        g for g in win.catalog_repo.list_terminals(kind=TerminalKind.GRILLE)
        if "приточ" in g.model_name.lower()
    )
    n1 = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=1000.0,
        y_mm=1000.0,
        terminal_catalog_id=sup_grille.id,
        flow_m3h=30.0,
        label="РП1",
    )
    n2 = NetworkNode(
        system_id=sys_p1.id,  # type: ignore[arg-type]
        node_type=NodeType.TERMINAL,
        x_mm=2500.0,
        y_mm=1000.0,
        terminal_catalog_id=sup_grille.id,
        flow_m3h=30.0,
        label="РП2",
    )
    win.project_repo.save_node(n1)
    win.project_repo.save_node(n2)
    win._reload_everything(fit=False)

    for nid in (n1.id, n2.id):
        assert nid is not None
        gitem = win.scene._node_items[nid]
        win.props_dock.set_selected_item(gitem)
        assert not win.props_dock._node_room_combo.isHidden()
        r_idx = win.props_dock._node_room_combo.findData(int(room.id))
        assert r_idx >= 0
        win.props_dock._node_room_combo.setCurrentIndex(r_idx)
        win.props_dock._apply_changes()

    # До распределения: 30 + 30 = 60 < 120 -> дефицит
    assert win.rooms_dock._table.item(0, RoomsDock.COL_SUPPLY_FACT).text() == "60"
    assert "Дефицит" in win.rooms_dock._table.item(0, RoomsDock.COL_STATUS).text()

    # Нажимаем «Распределить на точки сети» -> 60 + 60 = 120 -> Норма выполнена!
    updated_cnt = win.rooms_dock.distribute_flows_to_network()
    assert updated_cnt == 2
    assert win.rooms_dock._table.item(0, RoomsDock.COL_SUPPLY_FACT).text() == "120"
    assert win.rooms_dock._table.item(0, RoomsDock.COL_STATUS).text() == "Норма выполнена"
    win.close()
