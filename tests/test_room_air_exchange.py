"""Tests for room-type, occupant, and volume-aware air exchange per SP 60.13330 / SP 54.13330."""

from __future__ import annotations

import ctypes.util
import os
from pathlib import Path

import openpyxl
import pytest
from hvac_cad.calc import (
    apply_room_type_preset,
    calculate_building_air_balance,
    calculate_room_air_exchange,
    infer_room_type_from_name,
)
from hvac_cad.db import ProjectRepository, init_project_schema, open_connection
from hvac_cad.domain.enums import AirCalcMethod, RoomType
from hvac_cad.domain.project_models import Room
from hvac_cad.export import export_project_to_excel

HAS_LIBGL = ctypes.util.find_library("GL") is not None or os.name == "nt"


def test_bedroom_and_living_room_norms() -> None:
    # 1. Спальня 16 м² × 2.8 м (V = 44.8 м³), 2 чел. -> приток 120 м³/ч, вытяжка 0 (переток)
    bed = Room(number="101", name="Спальня", area_m2=16.0, height_m=2.8)
    apply_room_type_preset(bed, RoomType.BEDROOM)
    res_bed = calculate_room_air_exchange(bed)
    assert res_bed.volume_m3 == pytest.approx(44.8)
    assert res_bed.required_supply_m3h == pytest.approx(120.0)
    assert res_bed.required_exhaust_m3h == pytest.approx(0.0)

    # 2. Жилая комната с естественным проветриванием (30 м³/ч·чел), 1 чел., S = 18 м² (< 20 м²/чел)
    # По СП 54.13330 табл. 9.1 срабатывает норма 3 м³/(ч·м²) = 54 м³/ч!
    bed_window = Room(
        number="102",
        name="Детская",
        room_type=RoomType.BEDROOM,
        area_m2=18.0,
        height_m=2.7,
        occupants_count=1,
        norm_flow_per_person_m3h=30.0,
        supply_rate_1h=0.5,
        exhaust_rate_1h=0.0,
    )
    res_win = calculate_room_air_exchange(bed_window)
    assert res_win.supply_by_area_m3h == pytest.approx(54.0)
    assert res_win.required_supply_m3h == pytest.approx(54.0)
    assert res_win.required_exhaust_m3h == pytest.approx(0.0)

    # 3. Большая гостиная (50 м² × 3.2 м = 160 м³), 2 чел. -> решает объём помещения V*1.0 = 160 м³/ч
    living = Room(number="103", name="Гостиная", area_m2=50.0, height_m=3.2)
    apply_room_type_preset(living, RoomType.LIVING_ROOM)
    living.occupants_count = 2
    res_liv = calculate_room_air_exchange(living)
    assert res_liv.required_supply_m3h == pytest.approx(160.0)
    assert res_liv.required_exhaust_m3h == pytest.approx(0.0)


def test_kitchen_and_bathroom_norms() -> None:
    # 1. Кухня с электроплитой (10 м² × 2.7 м = 27 м³), даже если указать 2 чел. на кухне:
    # механический приток в грязную зону = 0 (переток), вытяжка не менее 60 м³/ч
    kit_el = Room(number="104", name="Кухня", area_m2=10.0, height_m=2.7)
    apply_room_type_preset(kit_el, RoomType.KITCHEN_ELECTRIC)
    kit_el.occupants_count = 2
    kit_el.norm_flow_per_person_m3h = 20.0
    res_el = calculate_room_air_exchange(kit_el)
    assert res_el.required_supply_m3h == pytest.approx(0.0)
    assert res_el.required_exhaust_m3h == pytest.approx(60.0)

    # 2. Большая кухня-столовая (30 м² × 3.0 м = 90 м³): вытяжка по объёму 1.5 * 90 = 135 м³/ч > 60
    kit_big = Room(number="105", name="Кухня-столовая", area_m2=30.0, height_m=3.0)
    apply_room_type_preset(kit_big, RoomType.KITCHEN_ELECTRIC)
    res_big = calculate_room_air_exchange(kit_big)
    assert res_big.required_exhaust_m3h == pytest.approx(135.0)

    # 3. Кухня с газовой плитой (10 м² × 2.7 м = 27 м³) -> вытяжка >= 100 м³/ч
    kit_gas = Room(number="106", name="Кухня с газ. плитой", area_m2=10.0, height_m=2.7)
    apply_room_type_preset(kit_gas, RoomType.KITCHEN_GAS)
    res_gas = calculate_room_air_exchange(kit_gas)
    assert res_gas.required_supply_m3h == pytest.approx(0.0)
    assert res_gas.required_exhaust_m3h == pytest.approx(100.0)

    # 4. Ванная раздельная (4 м² × 2.7 м = 10.8 м³) -> 25 м³/ч; совм. санузел (6 м²) -> 50 м³/ч
    bath = Room(number="107", name="Ванная", area_m2=4.0, height_m=2.7)
    apply_room_type_preset(bath, RoomType.BATHROOM)
    assert calculate_room_air_exchange(bath).required_exhaust_m3h == pytest.approx(25.0)

    wc = Room(number="108", name="Санузел", area_m2=6.0, height_m=2.7)
    apply_room_type_preset(wc, RoomType.COMBINED_BATHROOM)
    assert calculate_room_air_exchange(wc).required_exhaust_m3h == pytest.approx(50.0)


def test_industrial_and_office_volume_and_people() -> None:
    # 1. Цех с малым удельным объёмом V/N < 20 м³/чел (20 м² × 3 м = 60 м³, 5 чел -> V/N = 12 м³/чел)
    # Даже если задать норму 20 м³/ч·чел и кратность 2.0 (120 м³/ч), СП 60.13330 требует >= 30 м³/ч·чел -> 150 м³/ч!
    shop_dense = Room(
        number="201",
        name="Сборочный участок",
        room_type=RoomType.PRODUCTION,
        area_m2=20.0,
        height_m=3.0,
        occupants_count=5,
        norm_flow_per_person_m3h=20.0,
        supply_rate_1h=2.0,
        exhaust_rate_1h=2.0,
    )
    res_dense = calculate_room_air_exchange(shop_dense)
    assert res_dense.flow_by_people_m3h == pytest.approx(150.0)
    assert res_dense.required_supply_m3h == pytest.approx(150.0)
    assert res_dense.required_exhaust_m3h == pytest.approx(150.0)

    # 2. Большой производственный цех (200 м² × 5 м = 1000 м³, 4 чел) -> решает кратность по объёму (3000 м³/ч)
    shop_large = Room(number="202", name="Цех", area_m2=200.0, height_m=5.0)
    apply_room_type_preset(shop_large, RoomType.PRODUCTION)
    res_large = calculate_room_air_exchange(shop_large)
    assert res_large.volume_m3 == pytest.approx(1000.0)
    assert res_large.required_supply_m3h == pytest.approx(3000.0)
    assert res_large.required_exhaust_m3h == pytest.approx(3000.0)

    # 3. Горячий цех / мастерская с вредностями -> отрицательный дисбаланс (В > П)
    hot_shop = Room(number="203", name="Горячий цех", area_m2=50.0, height_m=4.0)
    apply_room_type_preset(hot_shop, RoomType.PRODUCTION_HOT)
    res_hot = calculate_room_air_exchange(hot_shop)
    assert res_hot.required_supply_m3h == pytest.approx(1200.0)
    assert res_hot.required_exhaust_m3h == pytest.approx(1600.0)


def test_name_inference_db_migration_and_excel(tmp_path: Path) -> None:
    assert infer_room_type_from_name("Кухня с газовой плитой") == RoomType.KITCHEN_GAS
    assert infer_room_type_from_name("Кухня-ниша") == RoomType.KITCHEN_ELECTRIC
    assert infer_room_type_from_name("Спальня родителей") == RoomType.BEDROOM
    assert infer_room_type_from_name("Совмещённый санузел") == RoomType.COMBINED_BATHROOM
    assert infer_room_type_from_name("Производственный цех №2") == RoomType.PRODUCTION

    db_path = tmp_path / "rooms_upgrade.hvac.sqlite"
    conn = open_connection(db_path)
    init_project_schema(conn)
    # Имитируем старую базу без колонки room_type и проверяем авто-миграцию
    conn.execute("ALTER TABLE rooms DROP COLUMN room_type")
    init_project_schema(conn)

    repo = ProjectRepository(conn)
    r_bed = apply_room_type_preset(
        Room(number="1", name="Спальня", area_m2=16.0, height_m=2.8),
        RoomType.BEDROOM,
    )
    r_kit = apply_room_type_preset(
        Room(number="2", name="Кухня", area_m2=12.0, height_m=2.8),
        RoomType.KITCHEN_ELECTRIC,
    )
    r_wc = apply_room_type_preset(
        Room(number="3", name="Санузел", area_m2=5.0, height_m=2.8),
        RoomType.COMBINED_BATHROOM,
    )
    for r in (r_bed, r_kit, r_wc):
        calculate_room_air_exchange(r, update_room=True)
        repo.save_room(r)

    loaded = repo.load_project()
    assert [r.room_type for r in loaded.rooms] == [
        RoomType.BEDROOM,
        RoomType.KITCHEN_ELECTRIC,
        RoomType.COMBINED_BATHROOM,
    ]
    summary = calculate_building_air_balance(loaded.rooms)
    # Спальня даёт 120 м³/ч притока, а кухня (60) + санузел (50) = 110 м³/ч вытяжки
    assert summary.total_supply_m3h == pytest.approx(120.0)
    assert summary.total_exhaust_m3h == pytest.approx(110.0)

    xlsx_path = export_project_to_excel(loaded, tmp_path / "balance.xlsx")
    wb = openpyxl.load_workbook(xlsx_path)
    ws = wb["Воздухообмен"]
    assert ws.cell(row=2, column=3).value == "Тип помещения"
    assert ws.cell(row=3, column=3).value == "Спальня / детская"
    assert ws.cell(row=4, column=3).value == "Кухня (электроплита)"
    conn.close()


@pytest.mark.skipif(not HAS_LIBGL, reason="libGL unavailable in container")
def test_rooms_dock_type_switching_and_manual_mode() -> None:
    from hvac_cad.gui.panels.rooms_dock import RoomsDock
    from PySide6.QtWidgets import QApplication, QComboBox

    app = QApplication.instance() or QApplication([])
    assert app is not None
    dock = RoomsDock()
    idx_kit = dock._new_room_type_combo.findData(RoomType.KITCHEN_GAS.value)
    dock._new_room_type_combo.setCurrentIndex(idx_kit)
    dock._add_room()

    assert len(dock._rooms) == 1
    assert dock._rooms[0].room_type == RoomType.KITCHEN_GAS
    assert dock._rooms[0].calc_supply_m3h == pytest.approx(0.0)
    assert dock._rooms[0].calc_exhaust_m3h == pytest.approx(100.0)
    assert dock._table.item(0, RoomsDock.COL_VOLUME).text() == "60.0"

    # Переключаем тип помещения в таблице на Производственное / цех
    type_cb = dock._table.cellWidget(0, RoomsDock.COL_TYPE)
    assert isinstance(type_cb, QComboBox)
    type_cb.setCurrentIndex(type_cb.findData(RoomType.PRODUCTION.value))
    assert dock._rooms[0].room_type == RoomType.PRODUCTION
    assert dock._rooms[0].calc_supply_m3h == pytest.approx(240.0)  # max(3*60=180, 4*60=240)
    assert dock._rooms[0].calc_exhaust_m3h == pytest.approx(240.0)

    # Переключаем метод на Ручной ввод
    method_cb = dock._table.cellWidget(0, RoomsDock.COL_METHOD)
    assert isinstance(method_cb, QComboBox)
    method_cb.setCurrentIndex(method_cb.findData(AirCalcMethod.MANUAL.value))
    assert dock._rooms[0].calc_method == AirCalcMethod.MANUAL
    dock._table.item(0, RoomsDock.COL_SUPPLY).setText("350")
    assert dock._rooms[0].calc_supply_m3h == pytest.approx(350.0)
