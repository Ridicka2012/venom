"""Aerodynamic calculation, auto-sizing, damper balancing, thermal calc & fan selection dock."""
from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from hvac_cad.calc import (
    auto_balance_network_dampers,
    auto_size_network_ducts,
    build_systems_schedule,
    calculate_network_aerodynamics,
    calculate_project_room_coverage,
    select_fans_for_network,
)
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.db.project_repo import ProjectRepository
from hvac_cad.domain.calc_models import FanSelectionCandidate, NetworkAeroResult


class CalcDock(QDockWidget):
    """Dock panel displaying SP 60.13330 aerodynamics, auto-sizing, balancing, GOST systems schedule & fans."""

    network_recalculated = Signal()

    def __init__(self, catalog_repo: CatalogRepository, parent=None) -> None:
        super().__init__("Аэродинамика, увязка и характеристика систем (СП 60.13330 / ГОСТ 21.602)", parent)
        self.catalog_repo = catalog_repo
        self.project_repo: ProjectRepository | None = None
        self._last_candidates: list[FanSelectionCandidate] = []

        root = QWidget()
        layout = QVBoxLayout(root)

        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Система:"))
        self._sys_combo = QComboBox()
        top_row.addWidget(self._sys_combo)

        self._btn_calc = QPushButton("Рассчитать аэродинамику")
        self._btn_calc.clicked.connect(self.recalculate_current_system)
        top_row.addWidget(self._btn_calc)

        top_row.addWidget(QLabel("v маг / ветка:"))
        self._v_main_spin = QDoubleSpinBox()
        self._v_main_spin.setRange(1.5, 10.0)
        self._v_main_spin.setDecimals(1)
        self._v_main_spin.setSingleStep(0.5)
        self._v_main_spin.setValue(4.5)
        self._v_main_spin.setSuffix(" м/с")
        self._v_main_spin.setToolTip("Целевая скорость воздуха в магистрали (СП 60.13330: 4–5 м/с)")
        top_row.addWidget(self._v_main_spin)

        self._v_branch_spin = QDoubleSpinBox()
        self._v_branch_spin.setRange(1.0, 7.0)
        self._v_branch_spin.setDecimals(1)
        self._v_branch_spin.setSingleStep(0.5)
        self._v_branch_spin.setValue(3.0)
        self._v_branch_spin.setSuffix(" м/с")
        self._v_branch_spin.setToolTip("Целевая скорость воздуха в ответвлениях к решёткам (2,5–3,5 м/с)")
        top_row.addWidget(self._v_branch_spin)

        self._btn_autosize = QPushButton("Автоподбор сечений")
        self._btn_autosize.setToolTip(
            "Автоматически подобрать диаметры ØD (или сечения A×B) всех участков выбранной системы "
            "по допустимой скорости воздуха и расставить переходы"
        )
        self._btn_autosize.clicked.connect(self.autosize_current_system)
        top_row.addWidget(self._btn_autosize)

        self._btn_autobalance = QPushButton("Автоувязка дросселями")
        self._btn_autobalance.setToolTip(
            "Установить дроссель-клапаны на ветвях с избытком давления и автоматически рассчитать "
            "углы поворота заслонок (0°–82°) для невязки ветвей ≤ 5%"
        )
        self._btn_autobalance.clicked.connect(self.autobalance_current_system)
        top_row.addWidget(self._btn_autobalance)

        top_row.addStretch()
        layout.addLayout(top_row)

        self._summary_lbl = QLabel("Расчёт ещё не выполнялся.")
        self._summary_lbl.setStyleSheet("font-weight: bold;")
        layout.addWidget(self._summary_lbl)

        self._tabs = QTabWidget()

        # Tab 1: Segments table
        self._seg_table = QTableWidget(0, 10)
        self._seg_table.setHorizontalHeaderLabels([
            "Участок", "Сечение", "L, м", "Расход, м³/ч", "v, м/с",
            "λ", "R, Па/м", "ΔPтр, Па", "Σζ", "ΔPполн, Па",
        ])
        self._seg_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._tabs.addTab(self._seg_table, "Участки")

        # Tab 2: Branches & balancing
        self._branch_table = QTableWidget(0, 4)
        self._branch_table.setHorizontalHeaderLabels([
            "Ветвь (конечный узел)", "ΔP ветви, Па", "Главное кольцо", "Невязка, %",
        ])
        self._branch_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self._tabs.addTab(self._branch_table, "Ветви и увязка")

        # Tab 3: GOST 21.602-2016 Systems Schedule & Thermal Calc
        sched_tab = QWidget()
        sched_lay = QVBoxLayout(sched_tab)
        therm_bar = QHBoxLayout()
        therm_bar.addWidget(QLabel("Зима tн:"))
        self._t_out_spin = QDoubleSpinBox()
        self._t_out_spin.setRange(-60.0, 15.0)
        self._t_out_spin.setDecimals(1)
        self._t_out_spin.setSuffix(" °C")
        self._t_out_spin.setValue(-26.0)
        therm_bar.addWidget(self._t_out_spin)

        therm_bar.addWidget(QLabel("Помещение tв:"))
        self._t_in_spin = QDoubleSpinBox()
        self._t_in_spin.setRange(5.0, 35.0)
        self._t_in_spin.setDecimals(1)
        self._t_in_spin.setSuffix(" °C")
        self._t_in_spin.setValue(20.0)
        therm_bar.addWidget(self._t_in_spin)

        therm_bar.addWidget(QLabel("Приток tприт:"))
        self._t_sup_spin = QDoubleSpinBox()
        self._t_sup_spin.setRange(10.0, 40.0)
        self._t_sup_spin.setDecimals(1)
        self._t_sup_spin.setSuffix(" °C")
        self._t_sup_spin.setValue(20.0)
        therm_bar.addWidget(self._t_sup_spin)

        self._btn_refresh_sched = QPushButton("Обновить сводку систем и мощность калориферов (кВт)")
        self._btn_refresh_sched.clicked.connect(self.refresh_systems_schedule_table)
        therm_bar.addWidget(self._btn_refresh_sched)
        therm_bar.addStretch()
        sched_lay.addLayout(therm_bar)

        self._sched_table = QTableWidget(0, 9)
        self._sched_table.setHorizontalHeaderLabels([
            "Система", "Наименование", "Помещения", "Оборудование",
            "L, м³/ч", "ΔP, Па", "Nэл вент., кВт", "Рекуператор", "Калорифер Qт, кВт",
        ])
        self._sched_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        sched_lay.addWidget(self._sched_table)
        self._tabs.addTab(sched_tab, "Характеристика систем (ГОСТ 21.602)")

        # Tab 4: Fan selection
        fan_tab = QWidget()
        fan_lay = QVBoxLayout(fan_tab)
        self._fan_table = QTableWidget(0, 8)
        self._fan_table.setHorizontalHeaderLabels([
            "Модель", "Производитель", "Ø, мм", "L треб, м³/ч", "ΔP треб, Па",
            "Запас L/P, %", "N, Вт", "Шум, дБА",
        ])
        self._fan_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self._fan_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        fan_lay.addWidget(self._fan_table)
        self._btn_assign_fan = QPushButton("Назначить выбранный вентилятор на систему")
        self._btn_assign_fan.clicked.connect(self._assign_selected_fan)
        fan_lay.addWidget(self._btn_assign_fan)
        self._tabs.addTab(fan_tab, "Подбор вентилятора")

        # Tab 5: Warnings
        self._warn_list = QListWidget()
        self._tabs.addTab(self._warn_list, "Замечания СП")

        layout.addWidget(self._tabs)
        self.setWidget(root)

    def set_project_repo(self, repo: ProjectRepository) -> None:
        self.project_repo = repo
        meta = repo.get_meta()
        self._t_out_spin.setValue(float(meta.outdoor_winter_temp_c))
        self._t_in_spin.setValue(float(meta.indoor_temp_c))
        self._t_sup_spin.setValue(float(meta.supply_target_temp_c))
        self.refresh_systems_list()
        self.refresh_systems_schedule_table(emit_signal=False)

    def refresh_systems_list(self) -> None:
        cur = self._sys_combo.currentData()
        self._sys_combo.clear()
        if self.project_repo is None:
            return
        for s in self.project_repo.list_systems():
            self._sys_combo.addItem(f"{s.code} — {s.name}", s.id)
        if cur is not None:
            idx = self._sys_combo.findData(cur)
            if idx >= 0:
                self._sys_combo.setCurrentIndex(idx)

    def select_system_id(self, sys_id: int | None) -> None:
        if sys_id is None:
            return
        idx = self._sys_combo.findData(int(sys_id))
        if idx >= 0:
            self._sys_combo.setCurrentIndex(idx)

    def _catalog_maps(self) -> tuple[dict, dict, dict]:
        terms = {t.id: t for t in self.catalog_repo.list_terminals() if t.id is not None}
        fittings = {f.id: f for f in self.catalog_repo.list_fittings() if f.id is not None}
        silencers = {s.id: s for s in self.catalog_repo.list_silencers() if s.id is not None}
        return terms, fittings, silencers

    def recalculate_current_system(self) -> NetworkAeroResult | None:
        if self.project_repo is None:
            return None
        sys_id = self._sys_combo.currentData()
        if sys_id is None:
            return None
        systems = {s.id: s for s in self.project_repo.list_systems() if s.id is not None}
        sys_obj = systems.get(sys_id)
        if sys_obj is None:
            return None
        nodes = self.project_repo.list_nodes(sys_id)
        segments = self.project_repo.list_segments(sys_id)
        terms, fittings, silencers = self._catalog_maps()
        aero = calculate_network_aerodynamics(
            system=sys_obj,
            nodes=nodes,
            segments=segments,
            terminals_by_id=terms,
            fittings_by_id=fittings,
            auto_distribute_flows=True,
            silencers_by_id=silencers,
        )
        for seg in segments:
            self.project_repo.save_segment(seg)
        cov = calculate_project_room_coverage(self.project_repo.load_project(), update_rooms=False)
        self._render_aero_result(aero, extra_warnings=cov.warnings)
        all_fans = self.catalog_repo.list_fans()
        radial_root = next((n for n in nodes if n.node_type.value == "radial_fan"), None)
        if radial_root is not None:
            fans_pool = [f for f in all_fans if f.fan_type.value == "radial"] or all_fans
            pref_diam = int(radial_root.inlet_diameter_mm)
        else:
            fans_pool = all_fans
            pref_diam = segments[0].diameter_mm if segments else None
        candidates = select_fans_for_network(
            fans=fans_pool,
            network_flow_m3h=aero.total_flow_m3h,
            network_pressure_pa=aero.main_ring_loss_pa,
            flow_reserve_pct=sys_obj.fan_reserve_flow_pct,
            pressure_reserve_pct=sys_obj.fan_reserve_pressure_pct,
            preferred_diameter_mm=pref_diam,
        )
        self._last_candidates = candidates
        self._render_fan_candidates(candidates)
        self.refresh_systems_schedule_table(emit_signal=False)
        self.network_recalculated.emit()
        return aero

    def autosize_current_system(self) -> NetworkAeroResult | None:
        if self.project_repo is None:
            return None
        sys_id = self._sys_combo.currentData()
        if sys_id is None:
            return None
        systems = {s.id: s for s in self.project_repo.list_systems() if s.id is not None}
        sys_obj = systems.get(sys_id)
        if sys_obj is None:
            return None
        nodes = self.project_repo.list_nodes(sys_id)
        segments = self.project_repo.list_segments(sys_id)
        if not segments:
            return None
        terms, fittings, silencers = self._catalog_maps()
        summary = auto_size_network_ducts(
            system=sys_obj,
            nodes=nodes,
            segments=segments,
            max_trunk_velocity_ms=float(self._v_main_spin.value()),
            max_branch_velocity_ms=float(self._v_branch_spin.value()),
            terminals_by_id=terms,
            fittings_by_id=fittings,
            silencers_by_id=silencers,
        )
        for n in nodes:
            self.project_repo.save_node(n)
        for seg in segments:
            self.project_repo.save_segment(seg)
        cov = calculate_project_room_coverage(self.project_repo.load_project(), update_rooms=False)
        self._render_aero_result(summary.aero, extra_warnings=cov.warnings)
        self._summary_lbl.setText(
            self._summary_lbl.text()
            + f"  |  Автоподбор: изменено участков {summary.changed_segments}, переходов +{summary.promoted_reducers}"
        )
        self.refresh_systems_schedule_table(emit_signal=False)
        self.network_recalculated.emit()
        return summary.aero

    def autobalance_current_system(self) -> NetworkAeroResult | None:
        if self.project_repo is None:
            return None
        sys_id = self._sys_combo.currentData()
        if sys_id is None:
            return None
        systems = {s.id: s for s in self.project_repo.list_systems() if s.id is not None}
        sys_obj = systems.get(sys_id)
        if sys_obj is None:
            return None
        nodes = self.project_repo.list_nodes(sys_id)
        segments = self.project_repo.list_segments(sys_id)
        if not segments:
            return None
        terms, fittings, silencers = self._catalog_maps()
        aero, damper_rows = auto_balance_network_dampers(
            system=sys_obj,
            nodes=nodes,
            segments=segments,
            target_imbalance_pct=5.0,
            auto_insert_missing=True,
            terminals_by_id=terms,
            fittings_by_id=fittings,
            silencers_by_id=silencers,
            on_save_node=self.project_repo.save_node,
            on_save_segment=self.project_repo.save_segment,
        )
        for n in nodes:
            self.project_repo.save_node(n)
        for seg in segments:
            self.project_repo.save_segment(seg)
        cov = calculate_project_room_coverage(self.project_repo.load_project(), update_rooms=False)
        extra_notes = [
            f"Дроссель {r.damper_label} (ветвь {r.terminal_label}): α = {r.angle_deg:.0f}°, "
            f"ΔPдр = {r.target_drop_pa:.0f} Па, остаточная невязка {r.imbalance_after_pct:.1f}%"
            for r in damper_rows
            if r.damper_node_id is not None
        ]
        self._render_aero_result(aero, extra_warnings=extra_notes + cov.warnings)
        self._tabs.setCurrentWidget(self._branch_table)
        self.refresh_systems_schedule_table(emit_signal=False)
        self.network_recalculated.emit()
        return aero

    def refresh_systems_schedule_table(self, emit_signal: bool = True) -> None:
        if self.project_repo is None:
            return
        meta = self.project_repo.get_meta()
        meta.outdoor_winter_temp_c = float(self._t_out_spin.value())
        meta.indoor_temp_c = float(self._t_in_spin.value())
        meta.supply_target_temp_c = float(self._t_sup_spin.value())
        self.project_repo.save_meta(meta)

        proj = self.project_repo.load_project()
        rows = build_systems_schedule(proj, catalog_repo=self.catalog_repo, update_unit_heater_kw=True)
        for n in proj.nodes:
            if n.heater_enabled:
                self.project_repo.save_node(n)

        self._sched_table.setRowCount(len(rows))
        for r, sr in enumerate(rows):
            vals = [
                sr.system_code,
                sr.system_name,
                sr.served_rooms,
                sr.unit_or_fan_name,
                f"{sr.flow_m3h:.0f}",
                f"{sr.pressure_pa:.0f}",
                f"{sr.fan_power_kw:.2f}" if sr.fan_power_kw > 0 else "—",
                sr.recovery_info,
                f"{sr.heater_power_kw:.2f} ({sr.heater_info})" if sr.heater_power_kw > 0 else "—",
            ]
            for c, val in enumerate(vals):
                self._sched_table.setItem(r, c, QTableWidgetItem(val))
        if emit_signal:
            self.network_recalculated.emit()

    def _render_aero_result(
        self,
        aero: NetworkAeroResult,
        extra_warnings: list[str] | None = None,
    ) -> None:
        self._summary_lbl.setText(
            f"Система {aero.system_code}: L = {aero.total_flow_m3h:.0f} м³/ч | "
            f"ΔP гл. кольца = {aero.main_ring_loss_pa:.1f} Па | "
            f"v max = {aero.max_velocity_ms:.2f} м/с"
        )
        self._seg_table.setRowCount(len(aero.segments))
        for r, s in enumerate(aero.segments):
            vals = [
                f"#{s.segment_id} ({s.start_node_id}→{s.end_node_id})",
                s.section_text or f"Ø{s.diameter_mm}",
                f"{s.length_m:.2f}",
                f"{s.flow_m3h:.0f}",
                f"{s.velocity_ms:.2f}",
                f"{s.friction_factor_lambda:.4f}",
                f"{s.linear_loss_pa_per_m:.2f}",
                f"{s.linear_loss_pa:.1f}",
                f"{s.local_zeta_sum:.2f}",
                f"{s.total_loss_pa:.1f}",
            ]
            for c, val in enumerate(vals):
                self._seg_table.setItem(r, c, QTableWidgetItem(val))
        self._branch_table.setRowCount(len(aero.branches))
        for r, b in enumerate(aero.branches):
            vals = [
                b.terminal_label,
                f"{b.total_loss_pa:.1f}",
                "Да (главное)" if b.is_main_ring else "Нет",
                f"{b.imbalance_pct:.1f}%",
            ]
            for c, val in enumerate(vals):
                self._branch_table.setItem(r, c, QTableWidgetItem(val))
        self._warn_list.clear()
        all_warnings = list(aero.warnings)
        if extra_warnings:
            all_warnings.extend(extra_warnings)
        if all_warnings:
            self._warn_list.addItems(all_warnings)
        else:
            self._warn_list.addItem("Замечаний по СП 60.13330.2020 не выявлено.")

    def _render_fan_candidates(self, candidates: list[FanSelectionCandidate]) -> None:
        self._fan_table.setRowCount(len(candidates))
        for r, cand in enumerate(candidates):
            f = cand.fan
            vals = [
                f.model_name,
                f.manufacturer_name,
                str(f.connection_diameter_mm),
                f"{cand.required_flow_m3h:.0f}",
                f"{cand.required_pressure_pa:.0f}",
                f"{cand.flow_reserve_pct:.0f}% / {cand.pressure_reserve_pct:.0f}%",
                f"{f.power_w:.0f}",
                f"{f.noise_dba:.0f}",
            ]
            for c, val in enumerate(vals):
                self._fan_table.setItem(r, c, QTableWidgetItem(val))

    def _assign_selected_fan(self) -> None:
        if self.project_repo is None:
            return
        row = self._fan_table.currentRow()
        if not (0 <= row < len(self._last_candidates)):
            return
        cand = self._last_candidates[row]
        sys_id = self._sys_combo.currentData()
        systems = {s.id: s for s in self.project_repo.list_systems() if s.id is not None}
        sys_obj = systems.get(sys_id)
        if sys_obj is None:
            return
        sys_obj.fan_catalog_id = cand.fan.id
        self.project_repo.save_system(sys_obj)
        for n in self.project_repo.list_nodes(sys_id):
            if n.node_type.value == "fan":
                n.fan_catalog_id = cand.fan.id
                n.label = f"{sys_obj.code} ({cand.fan.model_name})"
                self.project_repo.save_node(n)
            elif n.node_type.value == "radial_fan":
                n.fan_catalog_id = cand.fan.id
                if cand.fan.nominal_flow_m3h > 0 and n.flow_m3h <= 0:
                    n.flow_m3h = float(cand.fan.nominal_flow_m3h)
                n.label = f"{sys_obj.code} ({cand.fan.model_name.split('(')[0].strip()})"
                self.project_repo.save_node(n)
        self.network_recalculated.emit()
