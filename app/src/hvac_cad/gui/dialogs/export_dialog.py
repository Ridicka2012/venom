"""Export dialog for GOST title block metadata and PDF/PNG/Excel/DXF output."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
)

from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.db.project_repo import ProjectRepository
from hvac_cad.domain.enums import SheetFormat
from hvac_cad.export import (
    export_project_to_dxf,
    export_project_to_excel,
    export_project_to_pdf,
    export_project_to_png,
)


def _sheet_format_value(fmt) -> str:
    """Строковое значение формата листа (принимает и SheetFormat, и строку)."""
    return str(getattr(fmt, "value", fmt))


class ExportDialog(QDialog):
    """Configures GOST stamp fields and exports project to PDF, PNG, XLSX, and optional DXF."""

    def __init__(
        self,
        project_repo: ProjectRepository,
        catalog_repo: CatalogRepository,
        parent=None,
        show_callouts: bool = True,
        hide_all_labels: bool = False,
    ) -> None:
        super().__init__(parent)
        self.project_repo = project_repo
        self.catalog_repo = catalog_repo
        self.setWindowTitle("Экспорт проектной документации (ГОСТ / СП 60.13330)")
        self.setMinimumWidth(540)

        meta = self.project_repo.get_meta()
        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._code_edit = QLineEdit(meta.project_code)
        self._name_edit = QLineEdit(meta.project_name)
        self._addr_edit = QLineEdit(meta.object_address)
        self._org_edit = QLineEdit(meta.organization)
        self._designer_edit = QLineEdit(meta.designer)
        self._checker_edit = QLineEdit(meta.checker)

        # В список кладём строку, а не SheetFormat: Qt всё равно превращает её в str.
        self._format_combo = QComboBox()
        for fmt in (SheetFormat.A3, SheetFormat.A2, SheetFormat.A1):
            self._format_combo.addItem(f"{fmt.value} (альбомная)", fmt.value)
        idx = self._format_combo.findData(_sheet_format_value(meta.sheet_format))
        if idx >= 0:
            self._format_combo.setCurrentIndex(idx)

        self._overflow_chk = QCheckBox(
            "Выносить таблицы на Лист 2 (А3), чтобы план этажа был в крупном масштабе"
        )
        self._overflow_chk.setChecked(meta.allow_table_overflow_sheet)

        self._label_mode_combo = QComboBox()
        self._label_mode_combo.addItem(
            "Выносные сноски ГОСТ + подписи воздуховодов (полный чертёж)",
            "full",
        )
        self._label_mode_combo.addItem(
            "Только подписи сечений и расходов на воздуховодах",
            "ducts_only",
        )
        self._label_mode_combo.addItem(
            "Без надписей и сносок (чистая схема трасс, как при H)",
            "none",
        )
        if hide_all_labels:
            init_mode = "none"
        elif show_callouts:
            init_mode = "full"
        else:
            init_mode = "ducts_only"
        mode_idx = self._label_mode_combo.findData(init_mode)
        if mode_idx >= 0:
            self._label_mode_combo.setCurrentIndex(mode_idx)

        form.addRow("Шифр проекта:", self._code_edit)
        form.addRow("Наименование проекта:", self._name_edit)
        form.addRow("Адрес объекта:", self._addr_edit)
        form.addRow("Организация:", self._org_edit)
        form.addRow("Разработал:", self._designer_edit)
        form.addRow("Проверил:", self._checker_edit)
        form.addRow("Формат листа ГОСТ:", self._format_combo)
        form.addRow("", self._overflow_chk)
        form.addRow("Надписи на плане:", self._label_mode_combo)

        # Output directory & base name
        dir_row = QHBoxLayout()
        self._dir_edit = QLineEdit(str(Path.home()))
        btn_browse = QPushButton("Обзор...")
        btn_browse.clicked.connect(self._browse_dir)
        dir_row.addWidget(self._dir_edit, 1)
        dir_row.addWidget(btn_browse)
        form.addRow("Папка экспорта:", dir_row)

        self._base_name_edit = QLineEdit(meta.project_code or "vent_project")
        form.addRow("Имя файлов (без расш.):", self._base_name_edit)

        self._chk_pdf = QCheckBox("PDF-чертёж (векторный лист ГОСТ + штамп + таблицы)")
        self._chk_pdf.setChecked(True)
        self._chk_png = QCheckBox("PNG высокого разрешения (для просмотра без AutoCAD)")
        self._chk_png.setChecked(True)
        self._dpi_spin = QSpinBox()
        self._dpi_spin.setRange(150, 600)
        self._dpi_spin.setSingleStep(50)
        self._dpi_spin.setValue(300)
        self._dpi_spin.setSuffix(" DPI")
        self._chk_xlsx = QCheckBox("Excel спецификация и аэродинамика (.xlsx)")
        self._chk_xlsx.setChecked(True)
        self._chk_dxf = QCheckBox("Опционально: DXF чертёж со слоями для AutoCAD/nanoCAD (.dxf)")
        self._chk_dxf.setChecked(False)

        form.addRow("Форматы:", self._chk_pdf)
        png_row = QHBoxLayout()
        png_row.addWidget(self._chk_png)
        png_row.addWidget(self._dpi_spin)
        form.addRow("", png_row)
        form.addRow("", self._chk_xlsx)
        form.addRow("", self._chk_dxf)
        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Сформировать файлы")
        buttons.accepted.connect(self._run_export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Выберите папку для экспорта", self._dir_edit.text())
        if chosen:
            self._dir_edit.setText(chosen)

    def _selected_sheet_format(self) -> SheetFormat:
        raw = self._format_combo.currentData()
        if isinstance(raw, SheetFormat):
            return raw
        return SheetFormat(_sheet_format_value(raw))

    def _run_export(self) -> None:
        meta = self.project_repo.get_meta()
        meta.project_code = self._code_edit.text().strip() or "01-2026-ОВ"
        meta.project_name = self._name_edit.text().strip() or "Проект вентиляции"
        meta.object_address = self._addr_edit.text().strip()
        meta.organization = self._org_edit.text().strip()
        meta.designer = self._designer_edit.text().strip()
        meta.checker = self._checker_edit.text().strip()
        meta.sheet_format = self._selected_sheet_format()
        meta.allow_table_overflow_sheet = self._overflow_chk.isChecked()
        self.project_repo.save_meta(meta)

        project = self.project_repo.load_project()
        out_dir = Path(self._dir_edit.text().strip())
        base = self._base_name_edit.text().strip() or "vent_project"
        created: list[str] = []
        label_mode = str(self._label_mode_combo.currentData() or "full")
        callouts_on = label_mode == "full"
        duct_labels_on = label_mode in ("full", "ducts_only")
        try:
            if self._chk_pdf.isChecked():
                p = export_project_to_pdf(
                    project,
                    out_dir / f"{base}.pdf",
                    self.catalog_repo,
                    show_callouts=callouts_on,
                    show_duct_labels=duct_labels_on,
                )
                created.append(str(p))
            if self._chk_png.isChecked():
                p = export_project_to_png(
                    project,
                    out_dir / f"{base}.png",
                    self.catalog_repo,
                    dpi=self._dpi_spin.value(),
                    show_callouts=callouts_on,
                    show_duct_labels=duct_labels_on,
                )
                created.append(str(p))
            if self._chk_xlsx.isChecked():
                p = export_project_to_excel(project, out_dir / f"{base}.xlsx", self.catalog_repo)
                created.append(str(p))
            if self._chk_dxf.isChecked():
                p = export_project_to_dxf(
                    project,
                    out_dir / f"{base}.dxf",
                    self.catalog_repo,
                    show_callouts=callouts_on,
                )
                created.append(str(p))
        except Exception as exc:
            QMessageBox.critical(self, "Ошибка экспорта", str(exc))
            return

        if created:
            QMessageBox.information(
                self,
                "Экспорт завершён",
                "Созданы файлы:\n" + "\n".join(created),
            )
            self.accept()
        else:
            QMessageBox.warning(self, "Внимание", "Выберите хотя бы один формат экспорта.")
