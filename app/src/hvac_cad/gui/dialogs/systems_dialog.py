"""Dialog for managing multiple ventilation systems (П1, П2, В1, В2, В3…) and design temperatures."""
from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QColorDialog,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from hvac_cad.config import EXHAUST_SYSTEM_PALETTE, SUPPLY_SYSTEM_PALETTE
from hvac_cad.db.project_repo import ProjectRepository
from hvac_cad.domain.enums import SystemType
from hvac_cad.domain.project_models import VentSystem


class SystemsDialog(QDialog):
    """Manage project ventilation systems (П1, П2, В1, В2, В3…) and winter thermal parameters."""

    def __init__(self, project_repo: ProjectRepository, parent=None) -> None:
        super().__init__(parent)
        self.project_repo = project_repo
        self.setWindowTitle("Системы вентиляции (П1, П2, В1, В2…) и параметры наружного воздуха")
        self.resize(760, 520)

        self._systems: list[VentSystem] = self.project_repo.list_systems()
        self._deleted_ids: list[int] = []
        meta = self.project_repo.get_meta()

        layout = QVBoxLayout(self)

        # Quick add toolbar
        quick_row = QHBoxLayout()
        btn_add_sup = QPushButton("+ Приточная система (П…)")
        btn_add_sup.clicked.connect(lambda: self._add_preset_system(SystemType.SUPPLY, "Приточная система"))
        btn_add_exh = QPushButton("+ Вытяжная общеобменная (В…)")
        btn_add_exh.clicked.connect(lambda: self._add_preset_system(SystemType.EXHAUST, "Вытяжная система"))
        btn_add_wc = QPushButton("+ Вытяжка санузлов")
        btn_add_wc.clicked.connect(lambda: self._add_preset_system(SystemType.EXHAUST, "Вытяжка санузлов"))
        btn_add_hood = QPushButton("+ Вытяжка зонта кухни")
        btn_add_hood.clicked.connect(lambda: self._add_preset_system(SystemType.EXHAUST, "Местный отсос кухни"))
        btn_del = QPushButton("Удалить выбранную")
        btn_del.clicked.connect(self._delete_selected_row)
        for b in (btn_add_sup, btn_add_exh, btn_add_wc, btn_add_hood, btn_del):
            quick_row.addWidget(b)
        layout.addLayout(quick_row)

        self._table = QTableWidget(0, 4)
        self._table.setHorizontalHeaderLabels(["Код (П1, В2…)", "Наименование системы", "Тип", "Цвет на плане"])
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self._table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        layout.addWidget(self._table, 1)

        # Thermal parameters group (SP 60.13330 / SP 131.13330)
        clim_grp = QGroupBox("Расчётные температуры воздуха для подбора калориферов и рекуператоров (СП 60.13330)")
        clim_form = QFormLayout(clim_grp)
        self._t_out_spin = QDoubleSpinBox()
        self._t_out_spin.setRange(-60.0, 15.0)
        self._t_out_spin.setDecimals(1)
        self._t_out_spin.setSuffix(" °C")
        self._t_out_spin.setValue(float(meta.outdoor_winter_temp_c))

        self._t_in_spin = QDoubleSpinBox()
        self._t_in_spin.setRange(5.0, 35.0)
        self._t_in_spin.setDecimals(1)
        self._t_in_spin.setSuffix(" °C")
        self._t_in_spin.setValue(float(meta.indoor_temp_c))

        self._t_sup_spin = QDoubleSpinBox()
        self._t_sup_spin.setRange(10.0, 40.0)
        self._t_sup_spin.setDecimals(1)
        self._t_sup_spin.setSuffix(" °C")
        self._t_sup_spin.setValue(float(meta.supply_target_temp_c))

        clim_form.addRow("Наружный воздух зимой (параметр Б) tн:", self._t_out_spin)
        clim_form.addRow("Удаляемый воздух помещений tв:", self._t_in_spin)
        clim_form.addRow("Требуемая температура притока tприт:", self._t_sup_spin)
        layout.addWidget(clim_grp)

        note = QLabel(
            "Примечание по СП 60.13330.2020 п. 7.2 / СП 54.13330: вытяжку из санузлов и местных отсосов "
            "кухонных плит рекомендуется выделять в отдельные системы (В2, В3) без объединения с жилыми комнатами."
        )
        note.setWordWrap(True)
        note.setStyleSheet("color: #475569; font-size: 11px;")
        layout.addWidget(note)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        btns.accepted.connect(self._on_accept)
        btns.rejected.connect(self.reject)
        layout.addWidget(btns)

        self._populate_table()

    def _populate_table(self) -> None:
        self._table.setRowCount(0)
        for s in self._systems:
            self._append_row(s)

    def _append_row(self, sys_obj: VentSystem) -> None:
        r = self._table.rowCount()
        self._table.insertRow(r)

        code_edit = QLineEdit(sys_obj.code)
        code_edit.setProperty("sys_id", sys_obj.id)
        self._table.setCellWidget(r, 0, code_edit)

        name_edit = QLineEdit(sys_obj.name)
        self._table.setCellWidget(r, 1, name_edit)

        type_combo = QComboBox()
        type_combo.addItem("Приточная", SystemType.SUPPLY.value)
        type_combo.addItem("Вытяжная", SystemType.EXHAUST.value)
        idx = type_combo.findData(sys_obj.system_type.value)
        type_combo.setCurrentIndex(max(0, idx))
        if sys_obj.id is not None:
            # Не меняем тип уже созданной системы с элементами на плане
            has_elems = bool(self.project_repo.list_nodes(sys_obj.id) or self.project_repo.list_segments(sys_obj.id))
            type_combo.setEnabled(not has_elems)
        self._table.setCellWidget(r, 2, type_combo)

        col_btn = QPushButton(sys_obj.color_hex)
        self._style_color_btn(col_btn, sys_obj.color_hex)
        col_btn.clicked.connect(lambda _chk=False, b=col_btn: self._pick_color(b))
        self._table.setCellWidget(r, 3, col_btn)

    @staticmethod
    def _style_color_btn(btn: QPushButton, hex_col: str) -> None:
        btn.setText(hex_col.upper())
        btn.setProperty("color_hex", hex_col.upper())
        c = QColor(hex_col)
        fg = "#FFFFFF" if (c.red() * 0.299 + c.green() * 0.587 + c.blue() * 0.114) < 155 else "#0F172A"
        btn.setStyleSheet(f"background-color: {hex_col}; color: {fg}; font-weight: bold; padding: 3px 8px;")

    def _pick_color(self, btn: QPushButton) -> None:
        cur = str(btn.property("color_hex") or "#0066CC")
        chosen = QColorDialog.getColor(QColor(cur), self, "Цвет системы на плане")
        if chosen.isValid():
            self._style_color_btn(btn, chosen.name())

    def _next_code_and_color(self, stype: SystemType) -> tuple[str, str]:
        prefix = "П" if stype == SystemType.SUPPLY else "В"
        existing_codes = set()
        same_type_count = 0
        for r in range(self._table.rowCount()):
            ce = self._table.cellWidget(r, 0)
            tc = self._table.cellWidget(r, 2)
            if isinstance(ce, QLineEdit):
                existing_codes.add(ce.text().strip().upper())
            if isinstance(tc, QComboBox) and tc.currentData() == stype.value:
                same_type_count += 1
        num = 1
        while f"{prefix}{num}" in existing_codes:
            num += 1
        palette = SUPPLY_SYSTEM_PALETTE if stype == SystemType.SUPPLY else EXHAUST_SYSTEM_PALETTE
        color = palette[same_type_count % len(palette)]
        return f"{prefix}{num}", color

    def _add_preset_system(self, stype: SystemType, base_name: str) -> None:
        code, color = self._next_code_and_color(stype)
        new_sys = VentSystem(
            id=None,
            code=code,
            name=f"{base_name} {code}",
            system_type=stype,
            color_hex=color,
        )
        self._systems.append(new_sys)
        self._append_row(new_sys)

    def _delete_selected_row(self) -> None:
        row = self._table.currentRow()
        if row < 0:
            return
        tc = self._table.cellWidget(row, 2)
        stype_val = tc.currentData() if isinstance(tc, QComboBox) else SystemType.SUPPLY.value
        same_count = sum(
            1
            for r in range(self._table.rowCount())
            if isinstance(self._table.cellWidget(r, 2), QComboBox)
            and self._table.cellWidget(r, 2).currentData() == stype_val  # type: ignore[union-attr]
        )
        if same_count <= 1:
            QMessageBox.information(
                self,
                "Удаление системы",
                "В проекте должна оставаться хотя бы одна приточная и одна вытяжная система.",
            )
            return
        ce = self._table.cellWidget(row, 0)
        sys_id = ce.property("sys_id") if ce is not None else None
        if sys_id is not None:
            nodes = self.project_repo.list_nodes(int(sys_id))
            segs = self.project_repo.list_segments(int(sys_id))
            if nodes or segs:
                ans = QMessageBox.question(
                    self,
                    "Удаление системы",
                    f"В системе есть элементы на плане (узлов: {len(nodes)}, участков: {len(segs)}).\n"
                    "Удалить систему вместе со всеми её воздуховодами и оборудованием?",
                )
                if ans != QMessageBox.StandardButton.Yes:
                    return
            self._deleted_ids.append(int(sys_id))
        self._table.removeRow(row)

    def _on_accept(self) -> None:
        rows_data: list[tuple[int | None, str, str, SystemType, str]] = []
        seen_codes: set[str] = set()
        for r in range(self._table.rowCount()):
            ce = self._table.cellWidget(r, 0)
            ne = self._table.cellWidget(r, 1)
            tc = self._table.cellWidget(r, 2)
            cb = self._table.cellWidget(r, 3)
            if not (isinstance(ce, QLineEdit) and isinstance(ne, QLineEdit) and isinstance(tc, QComboBox) and cb):
                continue
            code = ce.text().strip()
            if not code:
                QMessageBox.warning(self, "Системы ОВ", f"Укажите код системы в строке {r + 1}.")
                return
            if code.upper() in seen_codes:
                QMessageBox.warning(self, "Системы ОВ", f"Код системы «{code}» дублируется.")
                return
            seen_codes.add(code.upper())
            name = ne.text().strip() or code
            stype = SystemType(str(tc.currentData()))
            color_hex = str(cb.property("color_hex") or "#0066CC")
            raw_id = ce.property("sys_id")
            sys_id = int(raw_id) if raw_id is not None else None
            rows_data.append((sys_id, code, name, stype, color_hex))

        # Apply deletions (cascade segments and nodes belonging solely to deleted system)
        for del_id in self._deleted_ids:
            for seg in self.project_repo.list_segments(del_id):
                if seg.id is not None:
                    self.project_repo.delete_segment(seg.id)
            for node in self.project_repo.list_nodes(del_id):
                if node.id is not None and node.system_id == del_id:
                    self.project_repo.delete_node(node.id)
            self.project_repo._conn.execute("DELETE FROM vent_systems WHERE id = ?", (del_id,))
        self.project_repo._conn.commit()

        existing_by_id = {s.id: s for s in self.project_repo.list_systems() if s.id is not None}
        for sys_id, code, name, stype, color_hex in rows_data:
            if sys_id is not None and sys_id in existing_by_id:
                s_obj = existing_by_id[sys_id]
                s_obj.code = code
                s_obj.name = name
                s_obj.system_type = stype
                s_obj.color_hex = color_hex
            else:
                s_obj = VentSystem(id=None, code=code, name=name, system_type=stype, color_hex=color_hex)
            self.project_repo.save_system(s_obj)

        meta = self.project_repo.get_meta()
        meta.outdoor_winter_temp_c = float(self._t_out_spin.value())
        meta.indoor_temp_c = float(self._t_in_spin.value())
        meta.supply_target_temp_c = float(self._t_sup_spin.value())
        self.project_repo.save_meta(meta)

        self.accept()
