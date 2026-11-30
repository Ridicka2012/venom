"""Dock panel for room list and SP 60.13330 / SP 54.13330 air exchange calculation."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hvac_cad.calc import (
    ROOM_TYPE_PRESETS,
    apply_room_type_preset,
    calculate_building_air_balance,
    calculate_room_air_exchange,
    infer_room_type_from_name,
)
from hvac_cad.domain.enums import AirCalcMethod, RoomType
from hvac_cad.domain.project_models import Room

_METHOD_LABELS: dict[AirCalcMethod, str] = {
    AirCalcMethod.MAX_OF_RATE_AND_PEOPLE: "По СП (авто)",
    AirCalcMethod.BY_EXCHANGE_RATE: "По кратности",
    AirCalcMethod.BY_OCCUPANTS: "По людям",
    AirCalcMethod.MANUAL: "Вручную",
}


class RoomsDock(QDockWidget):
    """Editable table of building rooms with room-type presets, volume, and SP 60.13330 balance."""

    rooms_changed = Signal()

    COL_NUMBER = 0
    COL_NAME = 1
    COL_TYPE = 2
    COL_AREA = 3
    COL_HEIGHT = 4
    COL_VOLUME = 5
    COL_PEOPLE = 6
    COL_NORM_PERSON = 7
    COL_SUP_RATE = 8
    COL_EXH_RATE = 9
    COL_METHOD = 10
    COL_SUPPLY = 11
    COL_EXHAUST = 12

    def __init__(self, parent=None) -> None:
        super().__init__("Помещения и воздухообмен (СП 60.13330)", parent)
        self._rooms: list[Room] = []
        self._on_save_room = None
        self._on_delete_room = None
        self._loading = False

        container = QWidget()
        layout = QVBoxLayout(container)

        btn_row = QHBoxLayout()
        self._new_room_type_combo = QComboBox()
        self._new_room_type_combo.setToolTip("Тип добавляемого помещения с нормативами СП")
        for rtype, preset in ROOM_TYPE_PRESETS.items():
            self._new_room_type_combo.addItem(preset.label, rtype.value)
        default_idx = self._new_room_type_combo.findData(RoomType.LIVING_ROOM.value)
        if default_idx >= 0:
            self._new_room_type_combo.setCurrentIndex(default_idx)

        self._btn_add = QPushButton("+ Помещение")
        self._btn_del = QPushButton("Удалить")
        self._btn_calc = QPushButton("Пересчитать СП 60.13330")
        self._btn_add.clicked.connect(self._add_room)
        self._btn_del.clicked.connect(self._delete_selected_room)
        self._btn_calc.clicked.connect(self.recalculate_all)
        btn_row.addWidget(self._new_room_type_combo)
        btn_row.addWidget(self._btn_add)
        btn_row.addWidget(self._btn_del)
        btn_row.addWidget(self._btn_calc)
        layout.addLayout(btn_row)

        self._table = QTableWidget(0, 13)
        self._table.setHorizontalHeaderLabels([
            "№",
            "Наименование",
            "Тип помещения",
            "S, м²",
            "H, м",
            "V, м³",
            "Люди",
            "Норма/чел",
            "Кратн. П",
            "Кратн. В",
            "Метод",
            "Приток, м³/ч",
            "Вытяжка, м³/ч",
        ])
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(self.COL_NAME, QHeaderView.ResizeMode.Stretch)
        self._table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._table)

        self._summary_label = QLabel("Итого: Приток 0 м³/ч | Вытяжка 0 м³/ч | Дисбаланс 0 м³/ч")
        self._summary_label.setStyleSheet("font-weight: bold; padding: 4px;")
        layout.addWidget(self._summary_label)

        self.setWidget(container)

    def bind_callbacks(self, on_save_room, on_delete_room) -> None:
        self._on_save_room = on_save_room
        self._on_delete_room = on_delete_room

    def set_rooms(self, rooms: list[Room]) -> None:
        self._rooms = rooms
        self._refresh_table()

    def _refresh_table(self) -> None:
        self._loading = True
        self._table.setRowCount(len(self._rooms))
        for row_idx, room in enumerate(self._rooms):
            res = calculate_room_air_exchange(room, update_room=False)
            tooltip = res.formula_note
            is_manual = room.calc_method == AirCalcMethod.MANUAL

            sup_val = room.manual_supply_m3h if is_manual else room.calc_supply_m3h
            exh_val = room.manual_exhaust_m3h if is_manual else room.calc_exhaust_m3h

            text_cells: dict[int, tuple[str, bool]] = {
                self.COL_NUMBER: (room.number, True),
                self.COL_NAME: (room.name, True),
                self.COL_AREA: (f"{room.area_m2:.1f}", True),
                self.COL_HEIGHT: (f"{room.height_m:.2f}", True),
                self.COL_VOLUME: (f"{room.volume_m3:.1f}", False),
                self.COL_PEOPLE: (str(room.occupants_count), True),
                self.COL_NORM_PERSON: (f"{room.norm_flow_per_person_m3h:.0f}", True),
                self.COL_SUP_RATE: (f"{room.supply_rate_1h:.1f}", True),
                self.COL_EXH_RATE: (f"{room.exhaust_rate_1h:.1f}", True),
                self.COL_SUPPLY: (f"{sup_val:.0f}", is_manual),
                self.COL_EXHAUST: (f"{exh_val:.0f}", is_manual),
            }
            for col_idx, (val, editable) in text_cells.items():
                item = QTableWidgetItem(val)
                if not editable:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if col_idx in (self.COL_VOLUME, self.COL_SUPPLY, self.COL_EXHAUST):
                    item.setToolTip(tooltip)
                self._table.setItem(row_idx, col_idx, item)

            type_combo = QComboBox()
            for rtype, preset in ROOM_TYPE_PRESETS.items():
                type_combo.addItem(preset.label, rtype.value)
            t_idx = type_combo.findData(room.room_type.value)
            if t_idx >= 0:
                type_combo.setCurrentIndex(t_idx)
            type_combo.setToolTip(tooltip)
            type_combo.currentIndexChanged.connect(
                lambda _idx, r=row_idx, cb=type_combo: self._on_room_type_changed(r, cb.currentData())
            )
            self._table.setCellWidget(row_idx, self.COL_TYPE, type_combo)

            method_combo = QComboBox()
            for method_enum, label in _METHOD_LABELS.items():
                method_combo.addItem(label, method_enum.value)
            m_idx = method_combo.findData(room.calc_method.value)
            if m_idx >= 0:
                method_combo.setCurrentIndex(m_idx)
            method_combo.setToolTip(tooltip)
            method_combo.currentIndexChanged.connect(
                lambda _idx, r=row_idx, cb=method_combo: self._on_method_changed(r, cb.currentData())
            )
            self._table.setCellWidget(row_idx, self.COL_METHOD, method_combo)

        self._loading = False
        self._update_summary_label()

    def _add_room(self) -> None:
        num = str(101 + len(self._rooms))
        raw_type = self._new_room_type_combo.currentData()
        try:
            selected_type = RoomType(str(raw_type))
        except ValueError:
            selected_type = RoomType.LIVING_ROOM
        preset = ROOM_TYPE_PRESETS[selected_type]
        room = Room(
            number=num,
            name=f"{preset.default_name} {num}",
            room_type=selected_type,
            area_m2=20.0,
            height_m=3.0,
            calc_method=AirCalcMethod.MAX_OF_RATE_AND_PEOPLE,
        )
        apply_room_type_preset(room, selected_type, update_name_if_generic=False)
        calculate_room_air_exchange(room, update_room=True)
        if self._on_save_room:
            self._on_save_room(room)
        self._rooms.append(room)
        self.recalculate_all()

    def _on_room_type_changed(self, row: int, raw_type: object) -> None:
        if self._loading or raw_type is None or not (0 <= row < len(self._rooms)):
            return
        try:
            new_type = RoomType(str(raw_type))
        except ValueError:
            return
        room = self._rooms[row]
        apply_room_type_preset(room, new_type, update_name_if_generic=True)
        self.recalculate_all()

    def _on_method_changed(self, row: int, raw_method: object) -> None:
        if self._loading or raw_method is None or not (0 <= row < len(self._rooms)):
            return
        try:
            new_method = AirCalcMethod(str(raw_method))
        except ValueError:
            return
        room = self._rooms[row]
        if (
            new_method == AirCalcMethod.MANUAL
            and room.manual_supply_m3h == 0.0
            and room.manual_exhaust_m3h == 0.0
        ):
            room.manual_supply_m3h = room.calc_supply_m3h
            room.manual_exhaust_m3h = room.calc_exhaust_m3h
        room.calc_method = new_method
        self.recalculate_all()

    def _delete_selected_room(self) -> None:
        row = self._table.currentRow()
        if 0 <= row < len(self._rooms):
            room = self._rooms.pop(row)
            if self._on_delete_room and room.id is not None:
                self._on_delete_room(room.id)
            self._refresh_table()
            self.rooms_changed.emit()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row = item.row()
        col = item.column()
        if not (0 <= row < len(self._rooms)):
            return
        room = self._rooms[row]
        txt = item.text().strip().replace(",", ".")
        try:
            if col == self.COL_NUMBER:
                room.number = item.text().strip()
            elif col == self.COL_NAME:
                room.name = item.text().strip()
                if room.room_type == RoomType.CUSTOM:
                    inferred = infer_room_type_from_name(room.name)
                    if inferred is not None:
                        apply_room_type_preset(room, inferred, update_name_if_generic=False)
            elif col == self.COL_AREA:
                room.area_m2 = max(0.5, float(txt))
            elif col == self.COL_HEIGHT:
                room.height_m = max(1.0, float(txt))
            elif col == self.COL_PEOPLE:
                room.occupants_count = max(0, int(float(txt)))
            elif col == self.COL_NORM_PERSON:
                room.norm_flow_per_person_m3h = max(0.0, float(txt))
            elif col == self.COL_SUP_RATE:
                room.supply_rate_1h = max(0.0, float(txt))
            elif col == self.COL_EXH_RATE:
                room.exhaust_rate_1h = max(0.0, float(txt))
            elif col == self.COL_SUPPLY and room.calc_method == AirCalcMethod.MANUAL:
                room.manual_supply_m3h = max(0.0, float(txt))
            elif col == self.COL_EXHAUST and room.calc_method == AirCalcMethod.MANUAL:
                room.manual_exhaust_m3h = max(0.0, float(txt))
        except ValueError:
            self._refresh_table()
            return

        self.recalculate_all()

    def recalculate_all(self) -> None:
        if not self._rooms:
            self._refresh_table()
            return
        summary = calculate_building_air_balance(self._rooms, update_rooms=True)
        if self._on_save_room:
            for room in self._rooms:
                self._on_save_room(room)
        self._refresh_table()
        self._summary_label.setText(
            f"Итого: Приток {summary.total_supply_m3h:.0f} м³/ч | "
            f"Вытяжка {summary.total_exhaust_m3h:.0f} м³/ч | "
            f"Дисбаланс {summary.imbalance_m3h:+.0f} м³/ч"
        )
        self.rooms_changed.emit()

    def _update_summary_label(self) -> None:
        tot_s = sum(r.calc_supply_m3h for r in self._rooms)
        tot_e = sum(r.calc_exhaust_m3h for r in self._rooms)
        self._summary_label.setText(
            f"Итого: Приток {tot_s:.0f} м³/ч | "
            f"Вытяжка {tot_e:.0f} м³/ч | "
            f"Дисбаланс {tot_s - tot_e:+.0f} м³/ч"
        )
