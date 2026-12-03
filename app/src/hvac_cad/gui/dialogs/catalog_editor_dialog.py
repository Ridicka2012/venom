"""Dialog for editing SQLite catalog.db (manufacturers, ducts, terminals, fans, silencers)."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from hvac_cad.config import STANDARD_ROUND_DIAMETERS_MM
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.catalog_models import (
    DuctCatalogItem,
    FanCatalogItem,
    Manufacturer,
    SilencerCatalogItem,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import FanType, TerminalKind


class CatalogEditorDialog(QDialog):
    """CRUD editor for the equipment & ducts SQLite catalog."""

    def __init__(self, catalog_repo: CatalogRepository, parent=None) -> None:
        super().__init__(parent)
        self.repo = catalog_repo
        self.setWindowTitle("Редактор базы данных (catalog.db)")
        self.resize(860, 560)
        layout = QVBoxLayout(self)
        self._tabs = QTabWidget()
        layout.addWidget(self._tabs)
        self._build_manufacturers_tab()
        self._build_ducts_tab()
        self._build_terminals_tab()
        self._build_fans_tab()
        self._build_silencers_tab()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.accept)
        buttons.accepted.connect(self.accept)
        layout.addWidget(buttons)
        self.refresh_all()

    def refresh_all(self) -> None:
        self._load_manufacturers()
        self._load_ducts()
        self._load_terminals()
        self._load_fans()
        self._load_silencers()

    # --- Manufacturers tab ---
    def _build_manufacturers_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self._m_table = QTableWidget(0, 4)
        self._m_table.setHorizontalHeaderLabels(["ID", "Название", "Страна", "Сайт"])
        self._m_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._m_table)
        form = QHBoxLayout()
        self._m_name = QLineEdit()
        self._m_name.setPlaceholderText("Название производителя")
        self._m_country = QLineEdit()
        self._m_country.setPlaceholderText("Страна")
        btn_add = QPushButton("Добавить")
        btn_del = QPushButton("Удалить выбранного")
        btn_add.clicked.connect(self._add_manufacturer)
        btn_del.clicked.connect(self._del_manufacturer)
        form.addWidget(self._m_name)
        form.addWidget(self._m_country)
        form.addWidget(btn_add)
        form.addWidget(btn_del)
        lay.addLayout(form)
        self._tabs.addTab(tab, "Производители")

    def _load_manufacturers(self) -> None:
        items = self.repo.list_manufacturers()
        self._m_table.setRowCount(len(items))
        for r, m in enumerate(items):
            self._m_table.setItem(r, 0, QTableWidgetItem(str(m.id)))
            self._m_table.setItem(r, 1, QTableWidgetItem(m.name))
            self._m_table.setItem(r, 2, QTableWidgetItem(m.country))
            self._m_table.setItem(r, 3, QTableWidgetItem(m.website))

    def _add_manufacturer(self) -> None:
        name = self._m_name.text().strip()
        if not name:
            return
        try:
            self.repo.add_manufacturer(Manufacturer(name=name, country=self._m_country.text().strip()))
        except Exception as exc:
            QMessageBox.warning(self, "Ошибка", str(exc))
            return
        self._m_name.clear()
        self._m_country.clear()
        self.refresh_all()

    def _del_manufacturer(self) -> None:
        row = self._m_table.currentRow()
        if row >= 0:
            mid = int(self._m_table.item(row, 0).text())
            self.repo.delete_manufacturer(mid)
            self.refresh_all()

    # --- Ducts tab ---
    def _build_ducts_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self._d_table = QTableWidget(0, 6)
        self._d_table.setHorizontalHeaderLabels(["ID", "Ø, мм", "Стенка, мм", "k, мм", "Материал", "Стандарт"])
        self._d_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._d_table)
        form = QHBoxLayout()
        self._d_diam = QSpinBox()
        self._d_diam.setRange(50, 2000)
        self._d_diam.setValue(160)
        self._d_diam.setPrefix("Ø")
        self._d_wall = QDoubleSpinBox()
        self._d_wall.setRange(0.2, 5.0)
        self._d_wall.setValue(0.5)
        self._d_wall.setSuffix(" мм")
        self._d_rough = QDoubleSpinBox()
        self._d_rough.setRange(0.0, 5.0)
        self._d_rough.setValue(0.1)
        self._d_rough.setDecimals(2)
        btn_add = QPushButton("Добавить воздуховод")
        btn_del = QPushButton("Удалить")
        btn_add.clicked.connect(self._add_duct)
        btn_del.clicked.connect(self._del_duct)
        form.addWidget(self._d_diam)
        form.addWidget(self._d_wall)
        form.addWidget(self._d_rough)
        form.addWidget(btn_add)
        form.addWidget(btn_del)
        lay.addLayout(form)
        self._tabs.addTab(tab, "Воздуховоды")

    def _load_ducts(self) -> None:
        items = self.repo.list_ducts()
        self._d_table.setRowCount(len(items))
        for r, d in enumerate(items):
            self._d_table.setItem(r, 0, QTableWidgetItem(str(d.id)))
            self._d_table.setItem(r, 1, QTableWidgetItem(str(d.diameter_mm)))
            self._d_table.setItem(r, 2, QTableWidgetItem(f"{d.wall_thickness_mm:.2f}"))
            self._d_table.setItem(r, 3, QTableWidgetItem(f"{d.roughness_mm:.2f}"))
            self._d_table.setItem(r, 4, QTableWidgetItem(d.material))
            self._d_table.setItem(r, 5, QTableWidgetItem(d.standard))

    def _add_duct(self) -> None:
        self.repo.add_duct(
            DuctCatalogItem(
                diameter_mm=self._d_diam.value(),
                wall_thickness_mm=self._d_wall.value(),
                roughness_mm=self._d_rough.value(),
            )
        )
        self._load_ducts()

    def _del_duct(self) -> None:
        row = self._d_table.currentRow()
        if row >= 0:
            did = int(self._d_table.item(row, 0).text())
            self.repo.delete_duct(did)
            self._load_ducts()

    # --- Terminals tab ---
    def _build_terminals_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self._t_table = QTableWidget(0, 7)
        self._t_table.setHorizontalHeaderLabels([
            "ID", "Тип", "Модель", "Ø, мм", "L min..max, м³/ч", "КМС ζ", "Производитель",
        ])
        self._t_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._t_table)
        form = QFormLayout()
        row_inputs = QHBoxLayout()
        self._t_kind = QComboBox()
        self._t_kind.addItem("Диффузор", TerminalKind.DIFFUSER)
        self._t_kind.addItem("Решётка", TerminalKind.GRILLE)
        self._t_kind.addItem("Клапан", TerminalKind.VALVE)
        self._t_model = QLineEdit()
        self._t_model.setPlaceholderText("Модель (напр. АПН-160)")
        self._t_diam = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._t_diam.addItem(f"Ø{d}", d)
        self._t_max_flow = QDoubleSpinBox()
        self._t_max_flow.setRange(20, 10000)
        self._t_max_flow.setValue(300)
        self._t_max_flow.setSuffix(" м³/ч")
        self._t_zeta = QDoubleSpinBox()
        self._t_zeta.setRange(0.1, 30.0)
        self._t_zeta.setValue(2.4)
        btn_add = QPushButton("Добавить")
        btn_del = QPushButton("Удалить")
        btn_add.clicked.connect(self._add_terminal)
        btn_del.clicked.connect(self._del_terminal)
        row_inputs.addWidget(self._t_kind)
        row_inputs.addWidget(self._t_model)
        row_inputs.addWidget(self._t_diam)
        row_inputs.addWidget(self._t_max_flow)
        row_inputs.addWidget(self._t_zeta)
        row_inputs.addWidget(btn_add)
        row_inputs.addWidget(btn_del)
        form.addRow(row_inputs)
        lay.addLayout(form)
        self._tabs.addTab(tab, "Решётки и диффузоры")

    def _load_terminals(self) -> None:
        items = self.repo.list_terminals()
        self._t_table.setRowCount(len(items))
        for r, t in enumerate(items):
            self._t_table.setItem(r, 0, QTableWidgetItem(str(t.id)))
            self._t_table.setItem(r, 1, QTableWidgetItem(t.kind.value))
            self._t_table.setItem(r, 2, QTableWidgetItem(t.model_name))
            self._t_table.setItem(r, 3, QTableWidgetItem(str(t.connection_diameter_mm)))
            self._t_table.setItem(r, 4, QTableWidgetItem(f"{t.min_flow_m3h:.0f}–{t.max_flow_m3h:.0f}"))
            self._t_table.setItem(r, 5, QTableWidgetItem(f"{t.default_zeta:.2f}"))
            self._t_table.setItem(r, 6, QTableWidgetItem(t.manufacturer_name))

    def _add_terminal(self) -> None:
        model = self._t_model.text().strip()
        if not model:
            return
        self.repo.add_terminal(
            TerminalCatalogItem(
                kind=self._t_kind.currentData(),
                model_name=model,
                connection_diameter_mm=int(self._t_diam.currentData()),
                min_flow_m3h=50.0,
                max_flow_m3h=self._t_max_flow.value(),
                face_area_m2=0.015,
                default_zeta=self._t_zeta.value(),
            )
        )
        self._t_model.clear()
        self._load_terminals()

    def _del_terminal(self) -> None:
        row = self._t_table.currentRow()
        if row >= 0:
            tid = int(self._t_table.item(row, 0).text())
            self.repo.delete_terminal(tid)
            self._load_terminals()

    # --- Fans tab ---
    def _build_fans_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self._f_table = QTableWidget(0, 7)
        self._f_table.setHorizontalHeaderLabels([
            "ID", "Модель", "Ø, мм", "L, м³/ч", "P max, Па", "N, Вт", "Производитель",
        ])
        self._f_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._f_table)
        row_inputs = QHBoxLayout()
        self._f_model = QLineEdit()
        self._f_model.setPlaceholderText("Модель вентилятора")
        self._f_diam = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._f_diam.addItem(f"Ø{d}", d)
        self._f_max_flow = QDoubleSpinBox()
        self._f_max_flow.setRange(50, 20000)
        self._f_max_flow.setValue(600)
        self._f_max_flow.setSuffix(" м³/ч")
        self._f_max_pres = QDoubleSpinBox()
        self._f_max_pres.setRange(20, 3000)
        self._f_max_pres.setValue(350)
        self._f_max_pres.setSuffix(" Па")
        btn_add = QPushButton("Добавить")
        btn_del = QPushButton("Удалить")
        btn_add.clicked.connect(self._add_fan)
        btn_del.clicked.connect(self._del_fan)
        row_inputs.addWidget(self._f_model)
        row_inputs.addWidget(self._f_diam)
        row_inputs.addWidget(self._f_max_flow)
        row_inputs.addWidget(self._f_max_pres)
        row_inputs.addWidget(btn_add)
        row_inputs.addWidget(btn_del)
        lay.addLayout(row_inputs)
        self._tabs.addTab(tab, "Вентиляторы")

    def _load_fans(self) -> None:
        items = self.repo.list_fans()
        self._f_table.setRowCount(len(items))
        for r, f in enumerate(items):
            self._f_table.setItem(r, 0, QTableWidgetItem(str(f.id)))
            self._f_table.setItem(r, 1, QTableWidgetItem(f.model_name))
            self._f_table.setItem(r, 2, QTableWidgetItem(str(f.connection_diameter_mm)))
            self._f_table.setItem(r, 3, QTableWidgetItem(f"{f.min_flow_m3h:.0f}–{f.max_flow_m3h:.0f}"))
            self._f_table.setItem(r, 4, QTableWidgetItem(f"{f.max_pressure_pa:.0f}"))
            self._f_table.setItem(r, 5, QTableWidgetItem(f"{f.power_w:.0f}"))
            self._f_table.setItem(r, 6, QTableWidgetItem(f.manufacturer_name))

    def _add_fan(self) -> None:
        model = self._f_model.text().strip()
        if not model:
            return
        max_f = self._f_max_flow.value()
        max_p = self._f_max_pres.value()
        self.repo.add_fan(
            FanCatalogItem(
                model_name=model,
                fan_type=FanType.DUCT_ROUND,
                connection_diameter_mm=int(self._f_diam.currentData()),
                min_flow_m3h=round(max_f * 0.2, 0),
                max_flow_m3h=max_f,
                nominal_flow_m3h=round(max_f * 0.7, 0),
                min_pressure_pa=40.0,
                max_pressure_pa=max_p,
                nominal_pressure_pa=round(max_p * 0.6, 0),
                power_w=90.0,
            )
        )
        self._f_model.clear()
        self._load_fans()

    def _del_fan(self) -> None:
        row = self._f_table.currentRow()
        if row >= 0:
            fid = int(self._f_table.item(row, 0).text())
            self.repo.delete_fan(fid)
            self._load_fans()

    # --- Silencers tab ---
    def _build_silencers_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        self._s_table = QTableWidget(0, 7)
        self._s_table.setHorizontalHeaderLabels([
            "ID", "Модель", "Ø, мм", "Длина, мм", "КМС ζ", "Затухание, дБ", "Производитель",
        ])
        self._s_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self._s_table)
        row_inputs = QHBoxLayout()
        self._s_model = QLineEdit()
        self._s_model.setPlaceholderText("Модель (напр. ШТК-160/900)")
        self._s_diam = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._s_diam.addItem(f"Ø{d}", d)
        self._s_length = QSpinBox()
        self._s_length.setRange(200, 3000)
        self._s_length.setSingleStep(100)
        self._s_length.setValue(900)
        self._s_length.setSuffix(" мм")
        self._s_length.setToolTip("Строительная длина глушителя")
        self._s_zeta = QDoubleSpinBox()
        self._s_zeta.setRange(0.0, 30.0)
        self._s_zeta.setDecimals(2)
        self._s_zeta.setValue(0.45)
        self._s_zeta.setPrefix("ζ ")
        self._s_zeta.setToolTip("Коэффициент местного сопротивления")
        self._s_att = QDoubleSpinBox()
        self._s_att.setRange(0.0, 60.0)
        self._s_att.setDecimals(1)
        self._s_att.setValue(9.0)
        self._s_att.setSuffix(" дБ")
        self._s_att.setToolTip("Ориентировочное затухание шума")
        btn_add = QPushButton("Добавить")
        btn_del = QPushButton("Удалить")
        btn_add.clicked.connect(self._add_silencer)
        btn_del.clicked.connect(self._del_silencer)
        row_inputs.addWidget(self._s_model)
        row_inputs.addWidget(self._s_diam)
        row_inputs.addWidget(self._s_length)
        row_inputs.addWidget(self._s_zeta)
        row_inputs.addWidget(self._s_att)
        row_inputs.addWidget(btn_add)
        row_inputs.addWidget(btn_del)
        lay.addLayout(row_inputs)
        self._tabs.addTab(tab, "Глушители")

    def _load_silencers(self) -> None:
        items = self.repo.list_silencers()
        self._s_table.setRowCount(len(items))
        for r, s in enumerate(items):
            self._s_table.setItem(r, 0, QTableWidgetItem(str(s.id)))
            self._s_table.setItem(r, 1, QTableWidgetItem(s.model_name))
            self._s_table.setItem(r, 2, QTableWidgetItem(str(s.connection_diameter_mm)))
            self._s_table.setItem(r, 3, QTableWidgetItem(str(s.length_mm)))
            self._s_table.setItem(r, 4, QTableWidgetItem(f"{s.default_zeta:.2f}"))
            self._s_table.setItem(r, 5, QTableWidgetItem(f"{s.attenuation_db:.1f}"))
            self._s_table.setItem(r, 6, QTableWidgetItem(s.manufacturer_name))

    def _add_silencer(self) -> None:
        model = self._s_model.text().strip()
        if not model:
            return
        self.repo.add_silencer(
            SilencerCatalogItem(
                model_name=model,
                connection_diameter_mm=int(self._s_diam.currentData()),
                length_mm=int(self._s_length.value()),
                default_zeta=self._s_zeta.value(),
                attenuation_db=self._s_att.value(),
            )
        )
        self._s_model.clear()
        self._load_silencers()

    def _del_silencer(self) -> None:
        row = self._s_table.currentRow()
        if row >= 0:
            sid = int(self._s_table.item(row, 0).text())
            self.repo.delete_silencer(sid)
            self._load_silencers()
