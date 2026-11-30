"""Dock panel for room list and SP 60.13330.2020 air exchange calculation."""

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

from hvac_cad.calc import calculate_building_air_balance
from hvac_cad.domain.enums import AirCalcMethod
from hvac_cad.domain.project_models import Room

_METHOD_LABELS = {
    AirCalcMethod.MAX_OF_RATE_AND_PEOPLE: "Макс(кратн, люди)",
    AirCalcMethod.BY_EXCHANGE_RATE: "По кратности",
    AirCalcMethod.BY_OCCUPANTS: "По людям",
    AirCalcMethod.MANUAL: "Вручную",
}
_LABEL_TO_METHOD = {v: k for k, v in _METHOD_LABELS.items()}


class RoomsDock(QDockWidget):
    """Editable table of building rooms with SP 60.13330 air balance summary."""

    rooms_changed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__("Помещения и воздухообмен (СП 60.13330)", parent)
        self._rooms: list[Room] = []
        self._on_save_room = None
        self._on_delete_room = None
        self._loading = False

        container = QWidget()
        layout = QVBoxLayout(container)

        btn_row = QHBoxLayout()
        self._btn_add = QPushButton("+ Помещение")
        self._btn_del = QPushButton("Удалить")
        self._btn_calc = QPushButton("Пересчитать СП 60.13330")
        self._btn_add.clicked.connect(self._add_room)
        self._btn_del.clicked.connect(self._delete_selected_room)
        self._btn_calc.clicked.connect(self.recalculate_all)
        btn_row.addWidget(self._btn_add)
        btn_row.addWidget(self._btn_del)
        btn_row.addWidget(self._btn_calc)
        layout.addLayout(btn_row)

        self._table = QTableWidget(0, 10)
        self._table.setHorizontalHeaderLabels([
            "№", "Наименование", "S, м²", "H, м", "Люди", "Норма/чел",
            "Кратн. П", "Кратн. В", "Приток, м³/ч", "Вытяжка, м³/ч",
        ])
        self._table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.itemChanged.connect(self._on_item_changed)
        layout.addWidget(self._table)

        self._summary_label = QLabel("Итого: Приток 0 м³/ч | Вытяжка 0 м³/ч | Баланс 0 м³/ч")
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
            vals = [
                room.number,
                room.name,
                f"{room.area_m2:.1f}",
                f"{room.height_m:.2f}",
                str(room.occupants_count),
                f"{room.norm_flow_per_person_m3h:.0f}",
                f"{room.supply_rate_1h:.1f}",
                f"{room.exhaust_rate_1h:.1f}",
                f"{room.calc_supply_m3h:.0f}",
                f"{room.calc_exhaust_m3h:.0f}",
            ]
            for col_idx, val in enumerate(vals):
                item = QTableWidgetItem(val)
                if col_idx >= 8:
                    item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self._table.setItem(row_idx, col_idx, item)
        self._loading = False
        self._update_summary_label()

    def _add_room(self) -> None:
        num = str(101 + len(self._rooms))
        room = Room(
            number=num,
            name=f"Помещение {num}",
            area_m2=20.0,
            height_m=3.0,
            occupants_count=2,
            norm_flow_per_person_m3h=60.0,
            supply_rate_1h=1.5,
            exhaust_rate_1h=1.5,
            calc_method=AirCalcMethod.MAX_OF_RATE_AND_PEOPLE,
        )
        if self._on_save_room:
            self._on_save_room(room)
        self._rooms.append(room)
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
            if col == 0:
                room.number = item.text().strip()
            elif col == 1:
                room.name = item.text().strip()
            elif col == 2:
                room.area_m2 = max(0.5, float(txt))
            elif col == 3:
                room.height_m = max(1.0, float(txt))
            elif col == 4:
                room.occupants_count = max(0, int(float(txt)))
            elif col == 5:
                room.norm_flow_per_person_m3h = max(0.0, float(txt))
            elif col == 6:
                room.supply_rate_1h = max(0.0, float(txt))
            elif col == 7:
                room.exhaust_rate_1h = max(0.0, float(txt))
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
