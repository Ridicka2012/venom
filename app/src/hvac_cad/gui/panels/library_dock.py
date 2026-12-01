"""Equipment library dock with Drag-and-Drop onto the CAD plan."""

from __future__ import annotations

import json

from PySide6.QtCore import QByteArray, QMimeData, Qt, Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.enums import SystemType, TerminalKind
from hvac_cad.gui.scene.plan_scene import HVAC_MIME_TYPE


class _DraggableCatalogTree(QTreeWidget):
    """Tree widget encoding catalog item metadata into custom MIME payload."""

    def mimeTypes(self) -> list[str]:
        return [HVAC_MIME_TYPE]

    def mimeData(self, items: list[QTreeWidgetItem]) -> QMimeData:
        mime = QMimeData()
        if items:
            payload = items[0].data(0, Qt.ItemDataRole.UserRole)
            if payload:
                mime.setData(HVAC_MIME_TYPE, QByteArray(json.dumps(payload).encode("utf-8")))
        return mime


class LibraryDock(QDockWidget):
    """Left-side equipment library supporting Drag-and-Drop to PlanScene."""

    target_system_changed = Signal(object)  # SystemType
    open_catalog_editor_requested = Signal()

    def __init__(self, catalog_repo: CatalogRepository, parent=None) -> None:
        super().__init__("Библиотека элементов", parent)
        self.catalog_repo = catalog_repo

        root = QWidget()
        layout = QVBoxLayout(root)

        sys_row = QHBoxLayout()
        sys_row.addWidget(QLabel("Система:"))
        self._sys_combo = QComboBox()
        self._sys_combo.addItem("П1 — Приток (синий)", SystemType.SUPPLY)
        self._sys_combo.addItem("В1 — Вытяжка (красный)", SystemType.EXHAUST)
        self._sys_combo.currentIndexChanged.connect(
            lambda: self.target_system_changed.emit(self._sys_combo.currentData())
        )
        sys_row.addWidget(self._sys_combo, 1)
        layout.addLayout(sys_row)

        hint = QLabel(
            "Перетащите элемент на план, на воздуховод или на свободный конец трубы.\n"
            "• Отводы 15°/30°/45°/60°/90°: можно рисовать трассу сразу под углом, кратным 15°, "
            "или перетащить отвод из «Фасонных частей» на конец либо участок трубы.\n"
            "• Дроссель-клапан, шумоглушитель, тройник, крестовину и переход перетащите прямо на участок трубы.\n"
            "• Зонт вытяжной (600×900 мм) перетащите на свободное место плана или на конец вытяжного воздуховода.\n"
            "• Установки (ПВУ, приточная) и коллектор перетащите на свободное место плана."
        )
        hint.setWordWrap(True)
        hint.setStyleSheet("color: #555; font-size: 11px;")
        layout.addWidget(hint)

        self._tree = _DraggableCatalogTree()
        self._tree.setHeaderHidden(True)
        self._tree.setDragEnabled(True)
        self._tree.setDragDropMode(QTreeWidget.DragDropMode.DragOnly)
        layout.addWidget(self._tree)

        btn_edit = QPushButton("Редактировать справочник БД...")
        btn_edit.clicked.connect(self.open_catalog_editor_requested.emit)
        layout.addWidget(btn_edit)

        self.setWidget(root)
        self.reload()

    def reload(self) -> None:
        self._tree.clear()

        cat_diff = QTreeWidgetItem(["Диффузоры и анемостаты"])
        cat_supply_grille = QTreeWidgetItem(["Приточные решётки"])
        cat_exhaust_grille = QTreeWidgetItem(["Вытяжные решётки"])
        cat_valve = QTreeWidgetItem(["Регулирующие клапаны"])
        cat_fan = QTreeWidgetItem(["Вентиляторы"])
        cat_sil = QTreeWidgetItem(["Шумоглушители"])
        cat_fit = QTreeWidgetItem(["Фасонные части"])
        cat_units = QTreeWidgetItem(["Установки"])

        # Дроссель-клапан круглый (врезка в воздуховод любого диаметра)
        damper_item = QTreeWidgetItem(["Дроссель-клапан круглый РВК (на воздуховод)"])
        damper_item.setToolTip(
            0,
            "Перетащите на прямой участок воздуховода: диаметр подберётся по трубе, "
            "угол поворота заслонки (0–90°) задаётся в панели «Свойства элемента».",
        )
        damper_item.setData(
            0,
            Qt.ItemDataRole.UserRole,
            {"category": "damper", "catalog_id": 0},
        )
        cat_valve.addChild(damper_item)

        for term in self.catalog_repo.list_terminals():
            text = (
                f"{term.model_name} (Ø{term.connection_diameter_mm}, "
                f"{term.min_flow_m3h:.0f}–{term.max_flow_m3h:.0f} м³/ч)"
            )
            item = QTreeWidgetItem([text])
            item.setData(
                0,
                Qt.ItemDataRole.UserRole,
                {"category": "terminal", "catalog_id": term.id},
            )
            if term.kind == TerminalKind.DIFFUSER:
                cat_diff.addChild(item)
            elif term.kind == TerminalKind.GRILLE:
                low_name = term.model_name.lower()
                if "вытяж" in low_name or "амр" in low_name:
                    cat_exhaust_grille.addChild(item)
                else:
                    cat_supply_grille.addChild(item)
            else:
                cat_valve.addChild(item)

        for fan in self.catalog_repo.list_fans():
            text = (
                f"{fan.model_name} (Ø{fan.connection_diameter_mm}, "
                f"до {fan.max_flow_m3h:.0f} м³/ч, {fan.max_pressure_pa:.0f} Па)"
            )
            item = QTreeWidgetItem([text])
            item.setData(
                0,
                Qt.ItemDataRole.UserRole,
                {"category": "fan", "catalog_id": fan.id},
            )
            cat_fan.addChild(item)

        for sil in self.catalog_repo.list_silencers():
            text = (
                f"{sil.model_name} (Ø{sil.connection_diameter_mm}, "
                f"L={sil.length_mm:.0f} мм, ζ={sil.default_zeta:.2f})"
            )
            item = QTreeWidgetItem([text])
            item.setData(
                0,
                Qt.ItemDataRole.UserRole,
                {"category": "silencer", "catalog_id": sil.id},
            )
            cat_sil.addChild(item)

        # Фасонные части: каталог не нужен (catalog_id = 0), диаметры берутся с трубы под курсором
        fittings = (
            (
                "Отвод 15° (КО-У-15)",
                "Перетащите на конец трубы или на прямой участок: трасса повернёт на 15° в сторону курсора.",
                {"category": "elbow", "angle": 15, "catalog_id": 0},
            ),
            (
                "Отвод 30° (КО-У-30)",
                "Перетащите на конец трубы или на прямой участок: трасса повернёт на 30° в сторону курсора.",
                {"category": "elbow", "angle": 30, "catalog_id": 0},
            ),
            (
                "Отвод 45° (КО-У-45)",
                "Перетащите на конец трубы или на прямой участок: трасса повернёт на 45° в сторону курсора.",
                {"category": "elbow", "angle": 45, "catalog_id": 0},
            ),
            (
                "Отвод 60° (КО-У-60)",
                "Перетащите на конец трубы или на прямой участок: трасса повернёт на 60° в сторону курсора.",
                {"category": "elbow", "angle": 60, "catalog_id": 0},
            ),
            (
                "Отвод 90° (КО-У-90)",
                "Перетащите на конец трубы или на прямой участок: трасса повернёт на 90° в сторону курсора.",
                {"category": "elbow", "angle": 90, "catalog_id": 0},
            ),
            (
                "Тройник (боковой патрубок 300 мм, 90°)",
                "Перетащите на трубу: труба разрежется, патрубок пойдёт в сторону курсора.",
                {"category": "tee", "catalog_id": 0},
            ),
            (
                "Крестовина (два боковых патрубка по 300 мм, 90°)",
                "Перетащите на трубу: труба разрежется, два патрубка пойдут в обе стороны от трубы.",
                {"category": "cross", "catalog_id": 0},
            ),
            (
                "Переход (на следующий меньший диаметр)",
                "Перетащите на трубу: диаметр после перехода по ходу воздуха станет "
                "следующим меньшим; потом его можно изменить в «Свойствах».",
                {"category": "reducer", "catalog_id": 0},
            ),
        )
        for title, tip, payload in fittings:
            item = QTreeWidgetItem([title])
            item.setToolTip(0, tip)
            item.setData(0, Qt.ItemDataRole.UserRole, payload)
            cat_fit.addChild(item)

        # Установки и местные отсосы: каталог им не нужен (catalog_id = 0)
        units = (
            ("Зонт вытяжной (600×900 мм)", {"category": "umbrella", "catalog_id": 0}),
            ("Вытяжной коллектор (300×700 мм)", {"category": "collector", "catalog_id": 0}),
            ("ПВУ (с рекуперацией)", {"category": "erv", "catalog_id": 0, "heater": False}),
            ("ПВУ с нагревателем", {"category": "erv", "catalog_id": 0, "heater": True}),
            ("Приточная установка", {"category": "supply_unit", "catalog_id": 0, "heater": False}),
            ("Приточная установка с нагревателем", {"category": "supply_unit", "catalog_id": 0, "heater": True}),
        )
        for title, payload in units:
            item = QTreeWidgetItem([title])
            item.setData(0, Qt.ItemDataRole.UserRole, payload)
            cat_units.addChild(item)

        for parent_item in (
            cat_diff,
            cat_supply_grille,
            cat_exhaust_grille,
            cat_valve,
            cat_fan,
            cat_sil,
            cat_fit,
            cat_units,
        ):
            self._tree.addTopLevelItem(parent_item)
            parent_item.setExpanded(parent_item is not cat_sil)
