"""Main desktop application window (library Drag-and-Drop, smart routing, aero calc, undo/redo)."""
from __future__ import annotations

import sqlite3
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QToolBar,
)

from hvac_cad.config import (
    DEFAULT_CATALOG_DB_PATH,
    EXHAUST_COLOR_HEX,
    ICONS_DIR,
    PROJECT_FILE_EXTENSION,
    STANDARD_ROUND_DIAMETERS_MM,
    SUPPLY_COLOR_HEX,
)
from hvac_cad.db import (
    CatalogRepository,
    ProjectRepository,
    init_catalog_schema,
    init_project_schema,
    open_connection,
    seed_catalog_if_empty,
)
from hvac_cad.db.schema_project import ProjectSchemaVersionError
from hvac_cad.domain.enums import DuctRenderMode, SystemType
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    Room,
    UnderlayPlan,
    VentSystem,
)
from hvac_cad.gui.dialogs.calibration_dialog import CalibrationDialog
from hvac_cad.gui.dialogs.catalog_editor_dialog import CatalogEditorDialog
from hvac_cad.gui.dialogs.export_dialog import ExportDialog
from hvac_cad.gui.panels.calc_dock import CalcDock
from hvac_cad.gui.panels.library_dock import LibraryDock
from hvac_cad.gui.panels.properties_dock import PropertiesDock
from hvac_cad.gui.panels.rooms_dock import RoomsDock
from hvac_cad.gui.scene.items import DuctGraphicsItem, NodeGraphicsItem
from hvac_cad.gui.scene.plan_scene import PlanScene, ToolMode
from hvac_cad.gui.scene.plan_view import PlanView

HISTORY_LIMIT = 100


def _normalize_db_image(raw: bytes) -> bytes:
    """Убирает из образа базы служебные счётчики SQLite, которые меняются при любой записи.

    Это нужно, чтобы запись тех же самых данных не считалась новым шагом истории.
    """
    if len(raw) < 100:
        return raw
    return raw[:24] + raw[28:92] + raw[96:]


class MainWindow(QMainWindow):
    """Primary HVAC CAD MVP window."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("HVAC CAD MVP — Проектирование вентиляции")
        icon_file = ICONS_DIR / "hvac_cad.png"
        if icon_file.is_file():
            self.setWindowIcon(QIcon(str(icon_file)))
        self.resize(1480, 900)

        # История «Назад / Вперёд»
        self._undo_stack: list[bytes] = []
        self._redo_stack: list[bytes] = []
        self._current_state: bytes | None = None
        self._history_pending = False
        self._history_busy = False

        # Initialize catalog DB
        self._catalog_conn = open_connection(DEFAULT_CATALOG_DB_PATH)
        init_catalog_schema(self._catalog_conn)
        seed_catalog_if_empty(self._catalog_conn)
        self.catalog_repo = CatalogRepository(self._catalog_conn)

        self._project_path: Path | None = None
        self._project_conn: sqlite3.Connection | None = None
        self.project_repo: ProjectRepository | None = None

        # Central CAD scene & view
        self.scene = PlanScene(self)
        self.scene.set_catalog_repo(self.catalog_repo)
        self.view = PlanView(self.scene, self)
        self.setCentralWidget(self.view)

        # Dock panels
        self.library_dock = LibraryDock(self.catalog_repo, self)
        self.rooms_dock = RoomsDock(self)
        self.props_dock = PropertiesDock(self)
        self.calc_dock = CalcDock(self.catalog_repo, self)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, self.library_dock)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.props_dock)
        self.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, self.rooms_dock)
        self.addDockWidget(Qt.DockWidgetArea.BottomDockWidgetArea, self.calc_dock)

        # Status bar
        self._coords_label = QLabel("X: 0 мм  Y: 0 мм")
        self._scale_label = QLabel("Масштаб: 10.0000 мм/px")
        self._hint_label = QLabel("Готово")
        self.statusBar().addWidget(self._hint_label, 1)
        self.statusBar().addPermanentWidget(self._scale_label)
        self.statusBar().addPermanentWidget(self._coords_label)

        self._setup_menus_and_toolbar()
        self._connect_signals()
        self.new_project()

    # ------------------------------------------------------------------ меню и панель
    def _setup_menus_and_toolbar(self) -> None:
        file_menu = self.menuBar().addMenu("&Файл")
        act_new = file_menu.addAction("Новый проект", self.new_project)
        act_open = file_menu.addAction("Открыть проект...", self.open_project_dialog)
        act_save_as = file_menu.addAction("Сохранить проект как...", self.save_project_as_dialog)
        file_menu.addSeparator()
        act_underlay = file_menu.addAction("Загрузить подложку (JPG/PNG)...", self.load_underlay_dialog)
        act_export = file_menu.addAction("Экспорт (PDF / PNG / Excel / DXF)...", self.open_export_dialog)
        file_menu.addSeparator()
        file_menu.addAction("Выход", self.close)

        # «Назад» и «Вперёд»
        self._act_undo = QAction("Назад", self)
        self._act_undo.setShortcut(QKeySequence("Ctrl+Z"))
        self._act_undo.setToolTip("Назад (Ctrl+Z)")
        self._act_undo.setEnabled(False)
        self._act_undo.triggered.connect(self.undo)
        self._act_redo = QAction("Вперёд", self)
        self._act_redo.setShortcuts([QKeySequence("Ctrl+Y"), QKeySequence("Ctrl+Shift+Z")])
        self._act_redo.setToolTip("Вперёд (Ctrl+Y)")
        self._act_redo.setEnabled(False)
        self._act_redo.triggered.connect(self.redo)
        edit_menu = self.menuBar().addMenu("&Правка")
        edit_menu.addAction(self._act_undo)
        edit_menu.addAction(self._act_redo)

        catalog_menu = self.menuBar().addMenu("&Справочники")
        act_catalog = catalog_menu.addAction("Редактор базы оборудования...", self.open_catalog_editor)

        tb = QToolBar("Инструменты проектирования", self)
        tb.setMovable(False)
        self.addToolBar(Qt.ToolBarArea.TopToolBarArea, tb)
        tb.addAction(act_new)
        tb.addAction(act_open)
        tb.addAction(act_save_as)
        tb.addSeparator()
        tb.addAction(self._act_undo)
        tb.addAction(self._act_redo)
        tb.addSeparator()
        tb.addAction(act_underlay)
        tb.addAction(act_catalog)
        tb.addAction(act_export)

        tool_group = QActionGroup(self)
        tool_group.setExclusive(True)
        self._act_select = QAction("Выбор", self, checkable=True)
        self._act_select.setChecked(True)
        self._act_select.triggered.connect(lambda: self.scene.set_tool_mode(ToolMode.SELECT))
        self._act_calib = QAction("Калибровка", self, checkable=True)
        self._act_calib.triggered.connect(lambda: self.scene.set_tool_mode(ToolMode.CALIBRATE))
        self._act_supply = QAction("Приток (П1)", self, checkable=True)
        self._act_supply.triggered.connect(lambda: self.scene.set_tool_mode(ToolMode.DRAW_SUPPLY))
        self._act_exhaust = QAction("Вытяжка (В1)", self, checkable=True)
        self._act_exhaust.triggered.connect(lambda: self.scene.set_tool_mode(ToolMode.DRAW_EXHAUST))
        for act in (self._act_select, self._act_calib, self._act_supply, self._act_exhaust):
            tool_group.addAction(act)
            tb.addAction(act)

        tb.addSeparator()
        tb.addWidget(QLabel(" Диаметр: "))
        self._diam_combo = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._diam_combo.addItem(f"Ø{d}", d)
        self._diam_combo.setCurrentIndex(STANDARD_ROUND_DIAMETERS_MM.index(160))
        self._diam_combo.currentIndexChanged.connect(
            lambda: setattr(self.scene, "active_diameter_mm", int(self._diam_combo.currentData()))
        )
        tb.addWidget(self._diam_combo)

        tb.addSeparator()
        self._render_mode_btn = QAction("2-линейный", self, checkable=True)
        self._render_mode_btn.setChecked(True)
        self._render_mode_btn.toggled.connect(self._toggle_render_mode)
        tb.addAction(self._render_mode_btn)

        self._grid_chk = QCheckBox("Сетка")
        self._grid_chk.setChecked(True)
        self._grid_chk.toggled.connect(self._toggle_grid)
        tb.addWidget(self._grid_chk)

        self._callouts_chk = QCheckBox("Сноски")
        self._callouts_chk.setChecked(True)
        self._callouts_chk.setToolTip("Показать или скрыть выносные сноски ГОСТ на всех элементах сети")
        self._callouts_chk.toggled.connect(self.scene.set_show_callouts)
        tb.addWidget(self._callouts_chk)

        tb.addSeparator()
        tb.addAction("Показать всё", self._fit_view)

    def _connect_signals(self) -> None:
        self.scene.cursor_moved_mm.connect(
            lambda x, y: self._coords_label.setText(f"X: {x:.0f} мм  Y: {y:.0f} мм")
        )
        self.view.zoom_changed.connect(lambda _s: self.scene._refresh_callouts())
        self.scene.status_hint.connect(self._hint_label.setText)
        self.scene.calibration_picked.connect(self._handle_calibration_picked)
        self.scene.selectionChanged.connect(self._handle_selection_changed)

        self.scene.on_create_node = self._persist_node
        self.scene.on_update_node = self._persist_node
        self.scene.on_delete_node = self._delete_node
        self.scene.on_create_segment = self._persist_segment
        self.scene.on_delete_segment = self._delete_segment
        self.scene.on_update_system = self._persist_system

        self.library_dock.target_system_changed.connect(
            lambda sys_type: setattr(self.scene, "active_drop_system", sys_type)
        )
        self.library_dock.open_catalog_editor_requested.connect(self.open_catalog_editor)
        self.calc_dock.network_recalculated.connect(self._on_network_recalculated)
        self.rooms_dock.rooms_changed.connect(self.props_dock.refresh_rooms_choices)
        self.rooms_dock.flows_distributed.connect(self._on_flows_distributed)
        self.scene.network_changed.connect(self.rooms_dock.refresh_network_coverage)
        self.props_dock.item_updated.connect(self.rooms_dock.refresh_network_coverage)

    # ------------------------------------------------------------------ сохранение в базу (со следом в истории)
    def _persist_node(self, node: NetworkNode) -> None:
        if self.project_repo is not None:
            self.project_repo.save_node(node)
            self._schedule_history_point()

    def _persist_segment(self, seg: DuctSegment) -> None:
        if self.project_repo is not None:
            self.project_repo.save_segment(seg)
            self._schedule_history_point()

    def _delete_segment(self, seg_id: int) -> None:
        if self.project_repo is not None:
            self.project_repo.delete_segment(seg_id)
            self._schedule_history_point()

    def _delete_node(self, node_id: int) -> None:
        if self.project_repo is not None:
            self.project_repo.delete_node(node_id)
            self._schedule_history_point()

    def _persist_system(self, sys_obj: VentSystem) -> None:
        if self.project_repo is not None:
            self.project_repo.save_system(sys_obj)
            self._schedule_history_point()

    # Обёртки для панелей (панели сами пишут в базу, а нам нужно отметить шаг истории)
    def _panel_save_room(self, room: Room) -> None:
        if self.project_repo is not None:
            self.project_repo.save_room(room)
            self._schedule_history_point()

    def _panel_delete_room(self, room_id: int) -> None:
        if self.project_repo is not None:
            self.project_repo.delete_room(room_id)
            self._schedule_history_point()

    def _panel_save_segment(self, seg: DuctSegment) -> None:
        self._persist_segment(seg)

    def _panel_save_node(self, node: NetworkNode) -> None:
        self._persist_node(node)

    def _on_network_recalculated(self) -> None:
        self._reload_scene_network_only()
        self.rooms_dock.refresh_network_coverage()
        self._schedule_history_point()

    def _on_flows_distributed(self) -> None:
        self._reload_scene_network_only()
        self.rooms_dock.refresh_network_coverage()
        self._hint_label.setText(
            "Нормативные расходы помещений распределены на привязанные точки сети."
        )
        self._schedule_history_point()

    # ------------------------------------------------------------------ история «Назад / Вперёд»
    def _state_bytes(self) -> bytes | None:
        """Полный снимок базы проекта (образ SQLite)."""
        if self._project_conn is None:
            return None
        try:
            return bytes(self._project_conn.serialize())
        except Exception:
            return None

    def _reset_history(self) -> None:
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._history_pending = False
        self._current_state = self._state_bytes()
        self._update_history_actions()

    def _schedule_history_point(self) -> None:
        """Все изменения, сделанные за одно действие пользователя, склеиваются в один шаг."""
        if self._history_busy or self._history_pending:
            return
        self._history_pending = True
        QTimer.singleShot(0, self._record_history_point)

    def _record_history_point(self) -> None:
        self._history_pending = False
        if self._history_busy:
            return
        new_state = self._state_bytes()
        if new_state is None:
            return
        if self._current_state is None:
            self._current_state = new_state
            return
        if _normalize_db_image(new_state) == _normalize_db_image(self._current_state):
            return
        self._undo_stack.append(self._current_state)
        if len(self._undo_stack) > HISTORY_LIMIT:
            del self._undo_stack[0]
        self._redo_stack.clear()
        self._current_state = new_state
        self._update_history_actions()

    def _update_history_actions(self) -> None:
        self._act_undo.setEnabled(bool(self._undo_stack))
        self._act_redo.setEnabled(bool(self._redo_stack))

    def undo(self) -> None:
        self._record_history_point()  # зафиксировать недописанные изменения
        if not self._undo_stack or self._current_state is None:
            return
        target = self._undo_stack.pop()
        self._redo_stack.append(self._current_state)
        if self._apply_state(target):
            self._hint_label.setText("Отменено последнее действие.")
        self._update_history_actions()

    def redo(self) -> None:
        self._record_history_point()
        if not self._redo_stack or self._current_state is None:
            return
        target = self._redo_stack.pop()
        self._undo_stack.append(self._current_state)
        if self._apply_state(target):
            self._hint_label.setText("Действие возвращено.")
        self._update_history_actions()

    def _apply_state(self, image: bytes) -> bool:
        """Восстановить базу проекта из снимка в то же соединение и перерисовать окно."""
        if self._project_conn is None or self.project_repo is None:
            return False
        self._history_busy = True
        try:
            # Прекратить рисование и убрать выделение: на сцене всё будет пересоздано
            self._act_select.setChecked(True)
            self.scene.set_tool_mode(ToolMode.SELECT)
            self.scene.clearSelection()
            self.props_dock.set_selected_item(None)

            # Реквизиты листа и режим отображения откату не подлежат
            meta = self.project_repo.get_meta()
            tmp = sqlite3.connect(":memory:")
            try:
                tmp.deserialize(image)
                tmp.backup(self._project_conn)
            finally:
                tmp.close()

            self.project_repo = ProjectRepository(self._project_conn)
            self.project_repo.save_meta(meta)
            self._reload_everything(fit=False)
            self._current_state = self._state_bytes()
            return True
        except Exception as exc:
            QMessageBox.warning(self, "Назад / Вперёд", f"Не удалось восстановить состояние:\n{exc}")
            return False
        finally:
            self._history_busy = False

    # ------------------------------------------------------------------ диалоги
    def open_catalog_editor(self) -> None:
        dlg = CatalogEditorDialog(self.catalog_repo, self)
        dlg.exec()
        self.library_dock.reload()

    def open_export_dialog(self) -> None:
        if self.project_repo is None:
            return
        dlg = ExportDialog(
            self.project_repo,
            self.catalog_repo,
            self,
            show_callouts=self._callouts_chk.isChecked(),
        )
        dlg.exec()

    # ------------------------------------------------------------------ проекты
    def new_project(self) -> None:
        if self._project_conn is not None:
            self._project_conn.close()
        self._project_path = None
        self._project_conn = open_connection(":memory:")
        init_project_schema(self._project_conn)
        self.project_repo = ProjectRepository(self._project_conn)
        self.project_repo.save_system(
            VentSystem(
                code="П1",
                name="Приточная система П1",
                system_type=SystemType.SUPPLY,
                color_hex=SUPPLY_COLOR_HEX,
            )
        )
        self.project_repo.save_system(
            VentSystem(
                code="В1",
                name="Вытяжная система В1",
                system_type=SystemType.EXHAUST,
                color_hex=EXHAUST_COLOR_HEX,
            )
        )
        self._act_select.setChecked(True)
        self.scene.set_tool_mode(ToolMode.SELECT)
        self._load_current_project_into_ui()
        self._reset_history()
        self.setWindowTitle("HVAC CAD MVP — Новый проект*")

    def open_project_dialog(self) -> None:
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Открыть проект вентиляции",
            "",
            f"Проекты вентиляции (*{PROJECT_FILE_EXTENSION});;SQLite (*.sqlite)",
        )
        if not path_str:
            return

        path = Path(path_str)
        new_conn: sqlite3.Connection | None = None
        try:
            # Сначала полностью проверяем новый файл. Текущий проект пока не закрываем.
            new_conn = open_connection(path)
            init_project_schema(new_conn)
            new_repo = ProjectRepository(new_conn)
        except ProjectSchemaVersionError as exc:
            if new_conn is not None:
                new_conn.close()
            found = getattr(exc, "found_version", "неизвестна")
            expected = getattr(exc, "expected_version", "неизвестна")
            QMessageBox.warning(
                self,
                "Несовместимая версия проекта",
                f"Не удалось открыть файл:\n{path.name}\n\n"
                f"Версия схемы файла: {found}.\n"
                f"Требуется версия: {expected}.\n\n"
                "Проект был создан в другой версии программы. "
                "Для работы с новыми элементами создайте новый проект "
                "и сохраните его заново.\n\n"
                "Текущий проект оставлен открытым без изменений.",
            )
            return
        except Exception as exc:
            if new_conn is not None:
                new_conn.close()
            QMessageBox.warning(
                self,
                "Ошибка открытия проекта",
                f"Не удалось открыть файл:\n{path}\n\n{exc}\n\n"
                "Текущий проект оставлен открытым без изменений.",
            )
            return

        # Новый файл проверен успешно — только теперь переключаемся на него.
        if self._project_conn is not None:
            self._project_conn.close()
        self._project_path = path
        self._project_conn = new_conn
        self.project_repo = new_repo
        self._act_select.setChecked(True)
        self.scene.set_tool_mode(ToolMode.SELECT)
        self._load_current_project_into_ui()
        self._reset_history()
        self.setWindowTitle(f"HVAC CAD MVP — {self._project_path.name}")

    def save_project_as_dialog(self) -> None:
        if self._project_conn is None:
            return
        self._record_history_point()
        path_str, _ = QFileDialog.getSaveFileName(
            self,
            "Сохранить проект как",
            f"project{PROJECT_FILE_EXTENSION}",
            f"Проекты вентиляции (*{PROJECT_FILE_EXTENSION})",
        )
        if not path_str:
            return
        if not path_str.endswith(PROJECT_FILE_EXTENSION):
            path_str += PROJECT_FILE_EXTENSION
        target = Path(path_str)
        target_conn = open_connection(target)
        self._project_conn.backup(target_conn)
        self._project_conn.close()
        self._project_conn = target_conn
        self._project_path = target
        self.project_repo = ProjectRepository(self._project_conn)
        self._bind_panels_to_repo()

        # История сохраняется, но «текущее состояние» берём из новой базы
        self._current_state = self._state_bytes()
        self.setWindowTitle(f"HVAC CAD MVP — {target.name}")
        self._hint_label.setText(f"Проект сохранён: {target}")

    def _bind_panels_to_repo(self) -> None:
        """Привязывает панели к текущему project_repo (нужно после каждой смены проекта)."""
        if self.project_repo is None:
            return
        self.rooms_dock.bind_callbacks(
            self._panel_save_room,
            self._panel_delete_room,
            get_project_data=self.project_repo.load_project,
            on_save_node=self._persist_node,
        )
        self.props_dock.bind_callbacks(
            self._panel_save_segment,
            self._panel_save_node,
            get_rooms=self.project_repo.list_rooms,
        )
        self.calc_dock.set_project_repo(self.project_repo)

    def _load_current_project_into_ui(self) -> None:
        self._reload_everything(fit=True)

    def _reload_everything(self, fit: bool) -> None:
        """Полностью перерисовать окно по данным из базы проекта."""
        if self.project_repo is None:
            return
        data = self.project_repo.load_project()
        self.scene.set_systems(data.systems)
        self.scene.set_render_mode(data.meta.duct_render_mode)
        self._render_mode_btn.blockSignals(True)
        self._render_mode_btn.setChecked(data.meta.duct_render_mode == DuctRenderMode.DOUBLE_LINE)
        self._render_mode_btn.blockSignals(False)
        if data.underlays:
            plan = data.underlays[0]
            self.scene.load_underlay(plan)
            self._scale_label.setText(f"Масштаб: {plan.mm_per_px:.4f} мм/px")
        else:
            self.scene.clear_underlay()
            self._scale_label.setText("Масштаб: 10.0000 мм/px")
        self.scene.load_network(data.nodes, data.segments)
        self._bind_panels_to_repo()
        self.rooms_dock.set_rooms(data.rooms)
        if fit:
            self._fit_view()

    def _reload_scene_network_only(self) -> None:
        if self.project_repo is None:
            return
        self.scene.clearSelection()
        self.props_dock.set_selected_item(None)
        data = self.project_repo.load_project()
        self.scene.set_systems(data.systems)
        self.scene.load_network(data.nodes, data.segments)

    # ------------------------------------------------------------------ подложка
    def load_underlay_dialog(self) -> None:
        if self.project_repo is None:
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self,
            "Выбрать план-подложку",
            "",
            "Изображения (*.png *.jpg *.jpeg *.bmp)",
        )
        if not path_str:
            return
        underlays = self.project_repo.list_underlays()
        plan = underlays[0] if underlays else UnderlayPlan()
        plan.image_path = path_str
        if not self.scene.load_underlay(plan):
            QMessageBox.warning(self, "Ошибка", "Не удалось загрузить изображение подложки.")
            return
        self.project_repo.save_underlay(plan)
        self._schedule_history_point()
        self._scale_label.setText(f"Масштаб: {plan.mm_per_px:.4f} мм/px")
        self._fit_view()
        self._hint_label.setText("Подложка загружена. Выполните калибровку масштаба.")

    def _handle_calibration_picked(
        self,
        p1_px: tuple[float, float],
        p2_px: tuple[float, float],
    ) -> None:
        if self.project_repo is None:
            return
        dlg = CalibrationDialog(p1_px, p2_px, self)
        if dlg.exec() == CalibrationDialog.DialogCode.Accepted:
            try:
                mm_per_px = dlg.mm_per_px
            except ValueError as exc:
                QMessageBox.warning(self, "Ошибка калибровки", str(exc))
                return
            underlays = self.project_repo.list_underlays()
            plan = underlays[0] if underlays else UnderlayPlan()
            plan.calib_p1_x_px, plan.calib_p1_y_px = p1_px
            plan.calib_p2_x_px, plan.calib_p2_y_px = p2_px
            plan.calib_real_dist_mm = dlg.real_distance_mm
            plan.mm_per_px = mm_per_px
            self.project_repo.save_underlay(plan)
            self._schedule_history_point()
            self.scene.apply_underlay_scale(mm_per_px)
            self._scale_label.setText(f"Масштаб: {mm_per_px:.4f} мм/px")
            self._hint_label.setText(f"Масштаб откалиброван: {mm_per_px:.4f} мм/px")
        self._act_select.setChecked(True)
        self.scene.set_tool_mode(ToolMode.SELECT)

    # ------------------------------------------------------------------ прочее
    def _handle_selection_changed(self) -> None:
        selected = self.scene.selectedItems()
        if not selected:
            self.props_dock.set_selected_item(None)
            return
        item = selected[0]
        if isinstance(item, (DuctGraphicsItem, NodeGraphicsItem)):
            self.props_dock.set_selected_item(item)
        else:
            self.props_dock.set_selected_item(None)

    def _toggle_render_mode(self, double_line: bool) -> None:
        mode = DuctRenderMode.DOUBLE_LINE if double_line else DuctRenderMode.SINGLE_LINE
        self.scene.set_render_mode(mode)
        if self.project_repo is not None:
            meta = self.project_repo.get_meta()
            meta.duct_render_mode = mode
            self.project_repo.save_meta(meta)

    def _toggle_grid(self, visible: bool) -> None:
        self.view.show_grid = visible
        self.scene.snap_grid_enabled = visible
        self.view.viewport().update()

    def _fit_view(self) -> None:
        rect = self.scene.itemsBoundingRect()
        if rect.isValid() and not rect.isEmpty():
            self.view.fitInView(
                rect.adjusted(-1000, -1000, 1000, 1000),
                Qt.AspectRatioMode.KeepAspectRatio,
            )
        else:
            self.view.fitInView(
                -2000,
                -2000,
                18000,
                12000,
                Qt.AspectRatioMode.KeepAspectRatio,
            )

    def closeEvent(self, event) -> None:
        if self._project_conn is not None:
            self._project_conn.close()
        if self._catalog_conn is not None:
            self._catalog_conn.close()
        super().closeEvent(event)
