"""Inspector dock panel for selected duct segment or network node."""
from __future__ import annotations
import math
from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDockWidget,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from hvac_cad.calc.local_resistance import calc_damper_zeta, calc_elbow_zeta
from hvac_cad.calc.network_automation import calculate_unit_thermal_balance
from hvac_cad.config import (
    CATALOG_MANUFACTURER,
    DEFAULT_ELBOW_RADIUS_RATIO,
    STANDARD_ELBOW_ANGLES_DEG,
    STANDARD_RECT_SIZES_MM,
    STANDARD_ROUND_DIAMETERS_MM,
)
from hvac_cad.domain.arktos_data import (
    cross_dimensions_mm,
    elbow_length_mm,
    tee_dimensions_mm,
)
from hvac_cad.domain.duct_kinds import is_flexible_segment, roughness_for
from hvac_cad.domain.enums import (
    DischargeCapType,
    DuctShape,
    FanType,
    HeaterType,
    NodeType,
    ReducerFlatSide,
    ReducerType,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DEFAULT_COLLECTOR_ZETA,
    DEFAULT_HEATER_LOSS_PA,
    DEFAULT_RECOVERY_EFF_PCT,
    DEFAULT_UMBRELLA_ZETA,
    DEFAULT_UNIT_LOSS_PA,
    DISCHARGE_CAP_TITLES,
    DuctSegment,
    NetworkNode,
    default_radial_flange_for_diameter,
)
from hvac_cad.gui.scene.box_geometry import BOX_TITLES
from hvac_cad.gui.scene.items import DuctGraphicsItem, NodeGraphicsItem
from hvac_cad.gui.scene.reducer_geometry import flat_side_vector, reducer_code
_PRESS_TITLES = {
    "up": "Вверх",
    "down": "Вниз",
    "left": "Влево",
    "right": "Вправо",
}
_PRESS_ORDER = {"up": 0, "down": 1, "left": 0, "right": 1}
def _box_title(node: NetworkNode) -> str:
    """Название бокса для заголовка панели."""
    title = BOX_TITLES.get(node.node_type)
    if title is None:
        title = BOX_TITLES.get(getattr(node.node_type, "value", node.node_type))
    return str(title) if title else "Установка"
def _safe_cross_dims(d_main: int, d_b1: int, d_b2: int = 0) -> tuple[int, int, bool]:
    """Безопасный поиск размеров крестовины по каталогу с откатом к формуле."""
    try:
        return cross_dimensions_mm(d_main, d_b1, d_b2)
    except TypeError:
        try:
            return cross_dimensions_mm(d_main, max(d_b1, d_b2))
        except Exception:
            pass
    except Exception:
        pass
    b_max = max(d_b1, d_b2, 100)
    l_calc = max(b_max + 50, 150)
    h_calc = int(round(d_main / 2.0 + 30.0))
    return int(l_calc), int(h_calc), False
def _screen_side(axis: tuple[float, float], flat_raw) -> str:
    """Куда на экране прижата прямая стенка: up/down (труба горизонтальная) или left/right."""
    raw = str(getattr(flat_raw, "value", flat_raw))
    try:
        vec = flat_side_vector(axis, raw)
        vx, vy = float(vec[0]), float(vec[1])
    except Exception:
        nx, ny = -axis[1], axis[0]
        if raw == "left":
            vx, vy = -nx, -ny
        else:
            vx, vy = nx, ny
    if abs(axis[1]) > abs(axis[0]):
        return "left" if vx < 0 else "right"
    return "up" if vy < 0 else "down"
def _draw_arrow(painter: QPainter, tip: QPointF, direction: QPointF, size: float = 5.0) -> None:
    """Рисует стрелку размерной линии у точки tip."""
    hyp = math.hypot(direction.x(), direction.y())
    if hyp < 1e-6:
        return
    ux = direction.x() / hyp
    uy = direction.y() / hyp
    perp_x = -uy
    perp_y = ux
    base_x = tip.x() - ux * size
    base_y = tip.y() - uy * size
    p1 = QPointF(base_x + perp_x * (size * 0.35), base_y + perp_y * (size * 0.35))
    p2 = QPointF(base_x - perp_x * (size * 0.35), base_y - perp_y * (size * 0.35))
    old_brush = painter.brush()
    painter.setBrush(QBrush(painter.pen().color()))
    painter.drawPolygon(QPolygonF([tip, p1, p2]))
    painter.setBrush(old_brush)
class FittingPreviewWidget(QWidget):
    """Мини-чертёж фасонной части (переход, тройник, крестовина) с размерами."""
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._mode: str | None = None  # "reducer", "tee", "cross"
        self._params: dict = {}
        self.setFixedHeight(145)
        self.setMinimumWidth(210)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    def set_reducer(
        self,
        d1: int,
        d2: int,
        length_mm: float,
        is_side: bool = False,
        press: str = "up",
        axis: tuple[float, float] = (1.0, 0.0),
    ) -> None:
        """press: куда прижат переход на экране (up/down/left/right);
        axis: единичный вектор от большого диаметра к малому на плане."""
        self._mode = "reducer"
        self._params = {
            "d1": int(d1),
            "d2": int(d2),
            "L": float(length_mm),
            "is_side": bool(is_side),
            "press": str(press),
            "axis": (float(axis[0]), float(axis[1])),
        }
        self.update()
    def set_tee(self, d_main: int, d_branch: int, length_mm: float, height_mm: float) -> None:
        self._mode = "tee"
        self._params = {
            "d_main": int(d_main),
            "d_branch": int(d_branch),
            "L": float(length_mm),
            "H": float(height_mm),
        }
        self.update()
    def set_cross(
        self,
        d_main: int,
        d_b1: int,
        d_b2: int,
        length_mm: float,
        height_mm: float,
    ) -> None:
        self._mode = "cross"
        self._params = {
            "d_main": int(d_main),
            "d_b1": int(d_b1),
            "d_b2": int(d_b2),
            "L": float(length_mm),
            "H": float(height_mm),
        }
        self.update()
    def set_elbow(self, angle_deg: int, diameter_mm: int, length_mm: float) -> None:
        self._mode = "elbow"
        self._params = {
            "angle": int(angle_deg),
            "diam": int(diameter_mm),
            "L": float(length_mm),
        }
        self.update()
    def set_damper(self, diameter_mm: int, angle_deg: float, zeta: float) -> None:
        self._mode = "damper"
        self._params = {
            "diam": int(diameter_mm),
            "angle": float(angle_deg),
            "zeta": float(zeta),
        }
        self.update()
    def clear(self) -> None:
        self._mode = None
        self._params.clear()
        self.update()
    def paintEvent(self, event) -> None:  # noqa: N802
        if not self._mode:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        w = float(self.width())
        h = float(self.height())
        # Фоновая карточка
        painter.setPen(QPen(QColor("#CBD5E1"), 1.0))
        painter.setBrush(QBrush(QColor("#F8FAFC")))
        painter.drawRoundedRect(QRectF(1, 1, w - 2, h - 2), 6.0, 6.0)
        # Заголовок блока
        painter.setFont(QFont("Segoe UI", 7, QFont.Weight.Bold))
        painter.setPen(QColor("#64748B"))
        painter.drawText(
            QRectF(8, 4, w - 16, 14),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            "ЭСКИЗ И РАЗМЕРЫ (мм)",
        )
        if self._mode == "reducer":
            axis = self._params.get("axis", (1.0, 0.0))
            if abs(axis[1]) > abs(axis[0]):
                self._paint_reducer_vertical(painter, w, h)
            else:
                self._paint_reducer(painter, w, h)
        elif self._mode == "tee":
            self._paint_tee(painter, w, h)
        elif self._mode == "cross":
            self._paint_cross(painter, w, h)
        elif self._mode == "elbow":
            self._paint_elbow(painter, w, h)
        elif self._mode == "damper":
            self._paint_damper(painter, w, h)
    def _paint_reducer(self, painter: QPainter, w: float, h: float) -> None:
        """Переход на горизонтальной (или наклонной) трубе."""
        d1 = max(self._params.get("d1", 160), 1)
        d2 = max(self._params.get("d2", 125), 1)
        big_d = max(d1, d2)
        small_d = min(d1, d2)
        l_val = self._params.get("L", 100.0)
        is_side = self._params.get("is_side", False)
        press = self._params.get("press", "up")
        axis = self._params.get("axis", (1.0, 0.0))
        reverse = axis[0] < 0  # воздух идёт справа налево: большой диаметр справа
        cx = w / 2.0
        cy = 68.0
        l_draw = min(w - 95.0, 105.0)
        x_l = cx - l_draw / 2.0
        x_r = cx + l_draw / 2.0
        h_max_px = 48.0
        h_min_px = max(18.0, h_max_px * (small_d / float(big_d)))
        left_d = small_d if reverse else big_d
        right_d = big_d if reverse else small_d
        h_l = h_max_px if left_d >= right_d else h_min_px
        h_r = h_min_px if left_d >= right_d else h_max_px
        if not is_side:
            y_tl = cy - h_l / 2.0
            y_bl = cy + h_l / 2.0
            y_tr = cy - h_r / 2.0
            y_br = cy + h_r / 2.0
        else:
            if press != "down":
                y_tl = cy - h_max_px / 2.0
                y_tr = cy - h_max_px / 2.0
                y_bl = y_tl + h_l
                y_br = y_tr + h_r
            else:
                y_bl = cy + h_max_px / 2.0
                y_br = cy + h_max_px / 2.0
                y_tl = y_bl - h_l
                y_tr = y_br - h_r
        # Тело перехода
        body = QPolygonF([QPointF(x_l, y_tl), QPointF(x_r, y_tr), QPointF(x_r, y_br), QPointF(x_l, y_bl)])
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawPolygon(body)
        # Осевая линия
        dash_pen = QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashDotLine)
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(x_l - 10, cy), QPointF(x_r + 10, cy))
        # Размеры
        dim_pen = QPen(QColor("#2563EB"), 1.0)
        painter.setPen(dim_pen)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        # Диаметр слева
        x_d1 = x_l - 12.0
        painter.drawLine(QPointF(x_d1, y_tl), QPointF(x_d1, y_bl))
        _draw_arrow(painter, QPointF(x_d1, y_tl), QPointF(0, -1))
        _draw_arrow(painter, QPointF(x_d1, y_bl), QPointF(0, 1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_d1 - 45, (y_tl + y_bl) / 2.0 - 10, 42, 20),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{left_d}",
        )
        # Диаметр справа
        painter.setPen(dim_pen)
        x_d2 = x_r + 12.0
        painter.drawLine(QPointF(x_d2, y_tr), QPointF(x_d2, y_br))
        _draw_arrow(painter, QPointF(x_d2, y_tr), QPointF(0, -1))
        _draw_arrow(painter, QPointF(x_d2, y_br), QPointF(0, 1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_d2 + 4, (y_tr + y_br) / 2.0 - 10, 42, 20),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{right_d}",
        )
        # Длина L (снизу)
        y_dim_l = max(y_bl, y_br) + 14.0
        painter.setPen(dim_pen)
        painter.drawLine(QPointF(x_l, y_dim_l), QPointF(x_r, y_dim_l))
        painter.drawLine(QPointF(x_l, y_bl + 2), QPointF(x_l, y_dim_l + 3))
        painter.drawLine(QPointF(x_r, y_br + 2), QPointF(x_r, y_dim_l + 3))
        _draw_arrow(painter, QPointF(x_l, y_dim_l), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(x_r, y_dim_l), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_l, y_dim_l + 1, l_draw, 16),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignTop),
            f"L = {l_val:.0f}",
        )
    def _paint_reducer_vertical(self, painter: QPainter, w: float, h: float) -> None:
        """Переход на вертикальной трубе (рисуется вертикально)."""
        d1 = max(self._params.get("d1", 160), 1)
        d2 = max(self._params.get("d2", 125), 1)
        big_d = max(d1, d2)
        small_d = min(d1, d2)
        l_val = self._params.get("L", 100.0)
        is_side = self._params.get("is_side", False)
        press = self._params.get("press", "left")
        axis = self._params.get("axis", (0.0, 1.0))
        reverse = axis[1] < 0  # воздух идёт снизу вверх: большой диаметр внизу
        cx = w / 2.0 + 10.0
        y0 = 38.0
        y1 = 104.0
        w_max_px = 44.0
        w_min_px = max(16.0, w_max_px * (small_d / float(big_d)))
        top_d = small_d if reverse else big_d
        bot_d = big_d if reverse else small_d
        w_t = w_max_px if top_d >= bot_d else w_min_px
        w_b = w_max_px if top_d >= bot_d else w_min_px
        w_t = w_max_px if top_d == big_d else w_min_px
        w_b = w_max_px if bot_d == big_d else w_min_px
        if not is_side:
            top_l = cx - w_t / 2.0
            top_r = cx + w_t / 2.0
            bot_l = cx - w_b / 2.0
            bot_r = cx + w_b / 2.0
        elif press == "right":
            top_r = cx + w_max_px / 2.0
            bot_r = top_r
            top_l = top_r - w_t
            bot_l = bot_r - w_b
        else:
            top_l = cx - w_max_px / 2.0
            bot_l = top_l
            top_r = top_l + w_t
            bot_r = bot_l + w_b
        body = QPolygonF([
            QPointF(top_l, y0),
            QPointF(top_r, y0),
            QPointF(bot_r, y1),
            QPointF(bot_l, y1),
        ])
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawPolygon(body)
        # Осевая линия
        painter.setPen(QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashDotLine))
        painter.drawLine(QPointF(cx, y0 - 8), QPointF(cx, y1 + 8))
        # Размеры
        dim_pen = QPen(QColor("#2563EB"), 1.0)
        painter.setPen(dim_pen)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        # Диаметр сверху
        y_dt = y0 - 7.0
        painter.drawLine(QPointF(top_l, y_dt), QPointF(top_r, y_dt))
        painter.drawLine(QPointF(top_l, y0 - 1), QPointF(top_l, y_dt - 3))
        painter.drawLine(QPointF(top_r, y0 - 1), QPointF(top_r, y_dt - 3))
        _draw_arrow(painter, QPointF(top_l, y_dt), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(top_r, y_dt), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(top_r + 6, y_dt - 8, 50, 16),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{top_d}",
        )
        # Диаметр снизу
        painter.setPen(dim_pen)
        y_db = y1 + 7.0
        painter.drawLine(QPointF(bot_l, y_db), QPointF(bot_r, y_db))
        painter.drawLine(QPointF(bot_l, y1 + 1), QPointF(bot_l, y_db + 3))
        painter.drawLine(QPointF(bot_r, y1 + 1), QPointF(bot_r, y_db + 3))
        _draw_arrow(painter, QPointF(bot_l, y_db), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(bot_r, y_db), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(bot_r + 6, y_db - 8, 50, 16),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{bot_d}",
        )
        # Длина L (слева)
        painter.setPen(dim_pen)
        x_dl = min(top_l, bot_l) - 14.0
        painter.drawLine(QPointF(x_dl, y0), QPointF(x_dl, y1))
        painter.drawLine(QPointF(top_l - 2, y0), QPointF(x_dl - 3, y0))
        painter.drawLine(QPointF(bot_l - 2, y1), QPointF(x_dl - 3, y1))
        _draw_arrow(painter, QPointF(x_dl, y0), QPointF(0, -1))
        _draw_arrow(painter, QPointF(x_dl, y1), QPointF(0, 1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_dl - 52, (y0 + y1) / 2.0 - 9, 48, 18),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"L = {l_val:.0f}",
        )
    def _paint_tee(self, painter: QPainter, w: float, h: float) -> None:
        d_main = max(self._params.get("d_main", 160), 1)
        d_branch = max(self._params.get("d_branch", 125), 1)
        l_val = self._params.get("L", 275.0)
        h_val = self._params.get("H", 160.0)
        cx = w / 2.0
        cy = 82.0
        l_draw = min(w - 75.0, 125.0)
        x1 = cx - l_draw / 2.0
        x2 = cx + l_draw / 2.0
        h_main_px = 28.0
        w_branch_px = max(16.0, min(36.0, h_main_px * (d_branch / float(d_main))))
        h_branch_px = 36.0
        y_top = cy - h_main_px / 2.0
        y_bot = cy + h_main_px / 2.0
        y_br_top = y_top - h_branch_px
        xb_l = cx - w_branch_px / 2.0
        xb_r = cx + w_branch_px / 2.0
        # Контур тройника
        body = QPolygonF([
            QPointF(x1, y_bot),
            QPointF(x2, y_bot),
            QPointF(x2, y_top),
            QPointF(xb_r, y_top),
            QPointF(xb_r, y_br_top),
            QPointF(xb_l, y_br_top),
            QPointF(xb_l, y_top),
            QPointF(x1, y_top),
        ])
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawPolygon(body)
        # Осевые линии
        dash_pen = QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashDotLine)
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(x1 - 8, cy), QPointF(x2 + 8, cy))
        painter.drawLine(QPointF(cx, cy), QPointF(cx, y_br_top - 6))
        # Размеры
        dim_pen = QPen(QColor("#2563EB"), 1.0)
        painter.setPen(dim_pen)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        # Ø1 (главный проход слева)
        x_d1 = x1 - 10.0
        painter.drawLine(QPointF(x_d1, y_top), QPointF(x_d1, y_bot))
        _draw_arrow(painter, QPointF(x_d1, y_top), QPointF(0, -1))
        _draw_arrow(painter, QPointF(x_d1, y_bot), QPointF(0, 1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_d1 - 42, cy - 10, 40, 20),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{d_main}",
        )
        # Ø2 (ответвление сверху)
        painter.setPen(dim_pen)
        y_d2 = y_br_top - 7.0
        painter.drawLine(QPointF(xb_l, y_d2), QPointF(xb_r, y_d2))
        _draw_arrow(painter, QPointF(xb_l, y_d2), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(xb_r, y_d2), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(xb_l - 20, y_d2 - 15, w_branch_px + 40, 14),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignBottom),
            f"Ø{d_branch}",
        )
        # H (высота ответвления справа)
        painter.setPen(dim_pen)
        x_h = xb_r + 14.0
        painter.drawLine(QPointF(x_h, cy), QPointF(x_h, y_br_top))
        painter.drawLine(QPointF(xb_r + 2, y_br_top), QPointF(x_h + 3, y_br_top))
        _draw_arrow(painter, QPointF(x_h, cy), QPointF(0, 1))
        _draw_arrow(painter, QPointF(x_h, y_br_top), QPointF(0, -1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_h + 4, (cy + y_br_top) / 2.0 - 9, 45, 18),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            f"H={h_val:.0f}",
        )
        # L (длина снизу)
        painter.setPen(dim_pen)
        y_dim_l = y_bot + 14.0
        painter.drawLine(QPointF(x1, y_dim_l), QPointF(x2, y_dim_l))
        painter.drawLine(QPointF(x1, y_bot + 2), QPointF(x1, y_dim_l + 3))
        painter.drawLine(QPointF(x2, y_bot + 2), QPointF(x2, y_dim_l + 3))
        _draw_arrow(painter, QPointF(x1, y_dim_l), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(x2, y_dim_l), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x1, y_dim_l + 1, l_draw, 16),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignTop),
            f"L = {l_val:.0f}",
        )
    def _paint_cross(self, painter: QPainter, w: float, h: float) -> None:
        d_main = max(self._params.get("d_main", 160), 1)
        d_b1 = max(self._params.get("d_b1", 125), 1)
        d_b2 = max(self._params.get("d_b2", 125), 1)
        l_val = self._params.get("L", 275.0)
        h_val = self._params.get("H", 160.0)
        cx = w / 2.0
        cy = 68.0
        l_draw = min(w - 75.0, 125.0)
        x1 = cx - l_draw / 2.0
        x2 = cx + l_draw / 2.0
        h_main_px = 24.0
        w_b1_px = max(14.0, min(32.0, h_main_px * (d_b1 / float(d_main))))
        w_b2_px = max(14.0, min(32.0, h_main_px * (d_b2 / float(d_main))))
        h_br_px = 28.0
        y_top = cy - h_main_px / 2.0
        y_bot = cy + h_main_px / 2.0
        y_b1_top = y_top - h_br_px
        y_b2_bot = y_bot + h_br_px
        xb1_l = cx - w_b1_px / 2.0
        xb1_r = cx + w_b1_px / 2.0
        xb2_l = cx - w_b2_px / 2.0
        xb2_r = cx + w_b2_px / 2.0
        # Контур крестовины
        body = QPolygonF([
            QPointF(x1, y_bot),
            QPointF(xb2_l, y_bot),
            QPointF(xb2_l, y_b2_bot),
            QPointF(xb2_r, y_b2_bot),
            QPointF(xb2_r, y_bot),
            QPointF(x2, y_bot),
            QPointF(x2, y_top),
            QPointF(xb1_r, y_top),
            QPointF(xb1_r, y_b1_top),
            QPointF(xb1_l, y_b1_top),
            QPointF(xb1_l, y_top),
            QPointF(x1, y_top),
        ])
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawPolygon(body)
        # Осевые
        dash_pen = QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashDotLine)
        painter.setPen(dash_pen)
        painter.drawLine(QPointF(x1 - 8, cy), QPointF(x2 + 8, cy))
        painter.drawLine(QPointF(cx, y_b1_top - 6), QPointF(cx, y_b2_bot + 6))
        # Размеры
        dim_pen = QPen(QColor("#2563EB"), 1.0)
        painter.setPen(dim_pen)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        # Ø1 (слева)
        x_d1 = x1 - 10.0
        painter.drawLine(QPointF(x_d1, y_top), QPointF(x_d1, y_bot))
        _draw_arrow(painter, QPointF(x_d1, y_top), QPointF(0, -1))
        _draw_arrow(painter, QPointF(x_d1, y_bot), QPointF(0, 1))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(x_d1 - 42, cy - 10, 40, 20),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
            f"Ø{d_main}",
        )
        # Ø2 (сверху)
        painter.setPen(dim_pen)
        y_d2 = y_b1_top - 6.0
        painter.drawLine(QPointF(xb1_l, y_d2), QPointF(xb1_r, y_d2))
        _draw_arrow(painter, QPointF(xb1_l, y_d2), QPointF(-1, 0))
        _draw_arrow(painter, QPointF(xb1_r, y_d2), QPointF(1, 0))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(xb1_l - 20, y_d2 - 14, w_b1_px + 40, 14),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignBottom),
            f"Ø{d_b1}",
        )
        # L и H текстом внизу
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(8, h - 18, w - 16, 16),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter),
            f"L = {l_val:.0f} мм,  H = {h_val:.0f} мм",
        )
    def _paint_elbow(self, painter: QPainter, w: float, h: float) -> None:
        angle = int(self._params.get("angle", 90))
        diam = int(self._params.get("diam", 160))
        l_val = float(self._params.get("L", diam))
        rad = math.radians(max(15, min(90, angle)))
        r_mid = 44.0
        half_d = 15.0
        cx = w / 2.0 - 18.0
        cy = 96.0
        # Центр дуги (cx, cy - r_mid), вход снизу-слева горизонтально, поворот вверх на угол rad
        arc_cx = cx
        arc_cy = cy - r_mid
        outer_pts: list[QPointF] = []
        inner_pts: list[QPointF] = []
        axis_pts: list[QPointF] = []
        steps = 20
        for i in range(steps + 1):
            t = (i / steps) * rad
            ang = math.pi / 2.0 - t
            ca, sa = math.cos(ang), math.sin(ang)
            outer_pts.append(QPointF(arc_cx + (r_mid + half_d) * ca, arc_cy + (r_mid + half_d) * sa))
            inner_pts.append(QPointF(arc_cx + (r_mid - half_d) * ca, arc_cy + (r_mid - half_d) * sa))
            axis_pts.append(QPointF(arc_cx + r_mid * ca, arc_cy + r_mid * sa))
        poly = QPolygonF(outer_pts + list(reversed(inner_pts)))
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawPolygon(poly)
        painter.setPen(QPen(QColor("#94A3B8"), 1.0, Qt.PenStyle.DashDotLine))
        painter.drawPolyline(QPolygonF(axis_pts))
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(8, h - 19, w - 16, 16),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter),
            f"КО-У-{angle}-{diam}  (Ø{diam}, α={angle}°, L={l_val:.0f} мм)",
        )
    def _paint_damper(self, painter: QPainter, w: float, h: float) -> None:
        diam = int(self._params.get("diam", 160))
        angle = float(self._params.get("angle", 0.0))
        zeta = float(self._params.get("zeta", 0.2))
        cx = w / 2.0
        cy = 68.0
        hl = 34.0
        hw = 24.0
        painter.setPen(QPen(QColor("#334155"), 1.5))
        painter.setBrush(QBrush(QColor("#E2E8F0")))
        painter.drawRect(QRectF(cx - hl, cy - hw, 2 * hl, 2 * hw))
        painter.drawLine(QPointF(cx - hl, cy - hw - 6), QPointF(cx - hl, cy + hw + 6))
        painter.drawLine(QPointF(cx + hl, cy - hw - 6), QPointF(cx + hl, cy + hw + 6))
        painter.drawLine(QPointF(cx, cy - hw), QPointF(cx, cy - hw - 14))
        painter.drawLine(QPointF(cx - 8, cy - hw - 14), QPointF(cx + 8, cy - hw - 14))
        vis_rad = math.radians(22.0 + (max(0.0, min(90.0, angle)) / 90.0) * 68.0)
        bl = hw * 0.86
        painter.setPen(QPen(QColor("#DC2626" if angle >= 75.0 else "#1E40AF"), 2.4))
        painter.drawLine(
            QPointF(cx - math.cos(vis_rad) * bl, cy - math.sin(vis_rad) * bl),
            QPointF(cx + math.cos(vis_rad) * bl, cy + math.sin(vis_rad) * bl),
        )
        painter.setPen(QPen(QColor("#334155"), 1.2))
        painter.setBrush(QBrush(QColor("#FFFFFF")))
        painter.drawEllipse(QPointF(cx, cy), 4.0, 4.0)
        painter.setFont(QFont("Segoe UI", 8, QFont.Weight.Medium))
        painter.setPen(QColor("#0F172A"))
        painter.drawText(
            QRectF(8, h - 19, w - 16, 16),
            int(Qt.AlignmentFlag.AlignCenter | Qt.AlignmentFlag.AlignVCenter),
            f"РВК-{diam}: α = {angle:.0f}°,  ζ = {zeta:.2f}",
        )
def _analyze_elbow_node(
    node: NetworkNode,
    incident_items: list[DuctGraphicsItem],
) -> tuple[int, int, int] | None:
    """Определяет параметры отвода: (угол°, Ø мм, L мм)."""
    if len(incident_items) != 2:
        return None
    d_max = max(int(it.segment.diameter_mm) for it in incident_items)
    v1 = incident_items[0].dir_from_node(node.id)
    v2 = incident_items[1].dir_from_node(node.id)
    if v1 is None or v2 is None:
        return None
    dot = max(-1.0, min(1.0, v1[0] * v2[0] + v1[1] * v2[1]))
    turn_deg = 180.0 - math.degrees(math.acos(dot))
    if turn_deg < 7.5:
        return None
    angle = min((int(a) for a in STANDARD_ELBOW_ANGLES_DEG), key=lambda a: abs(float(a) - turn_deg))
    l_val = int(round(elbow_length_mm(angle, d_max)))
    return angle, d_max, l_val
def _analyze_tee_node(
    node: NetworkNode,
    incident_items: list[DuctGraphicsItem],
) -> tuple[int, int, int, int, bool] | None:
    """Определяет проход и ответвление тройника: (d_main, d_branch, L, H, found)."""
    if len(incident_items) != 3:
        return None
    dirs = []
    for d_item in incident_items:
        seg = d_item.segment
        other = d_item.end_node if d_item.start_node.id == node.id else d_item.start_node
        dx = other.x_mm - node.x_mm
        dy = other.y_mm - node.y_mm
        hyp = math.hypot(dx, dy)
        ux = dx / hyp if hyp > 1e-6 else 1.0
        uy = dy / hyp if hyp > 1e-6 else 0.0
        dirs.append((ux, uy, int(seg.diameter_mm)))
    # Ищем пару с углом, близким к 180° (скалярное произведение ~ -1)
    best_dot = 1.0
    best_pair = (0, 1)
    for i in range(3):
        for j in range(i + 1, 3):
            dot = dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1]
            if dot < best_dot:
                best_dot = dot
                best_pair = (i, j)
    main_set = {best_pair[0], best_pair[1]}
    branch_idx = (set(range(3)) - main_set).pop()
    d_main = max(dirs[best_pair[0]][2], dirs[best_pair[1]][2])
    d_branch = dirs[branch_idx][2]
    l_val, h_val, found = tee_dimensions_mm(d_main, d_branch)
    return int(d_main), int(d_branch), int(l_val), int(h_val), bool(found)
def _analyze_cross_node(
    node: NetworkNode,
    incident_items: list[DuctGraphicsItem],
) -> tuple[int, int, int, int, int, bool] | None:
    """Определяет проход и ответвления крестовины: (d_main, d_b1, d_b2, L, H, found)."""
    if len(incident_items) < 4:
        return None
    dirs = []
    for d_item in incident_items[:4]:
        seg = d_item.segment
        other = d_item.end_node if d_item.start_node.id == node.id else d_item.start_node
        dx = other.x_mm - node.x_mm
        dy = other.y_mm - node.y_mm
        hyp = math.hypot(dx, dy)
        ux = dx / hyp if hyp > 1e-6 else 1.0
        uy = dy / hyp if hyp > 1e-6 else 0.0
        dirs.append((ux, uy, int(seg.diameter_mm)))
    best_dot = 1.0
    best_pair = (0, 1)
    for i in range(4):
        for j in range(i + 1, 4):
            dot = dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1]
            if dot < best_dot:
                best_dot = dot
                best_pair = (i, j)
    main_set = {best_pair[0], best_pair[1]}
    branch_indices = list(set(range(4)) - main_set)
    d_main = max(dirs[best_pair[0]][2], dirs[best_pair[1]][2])
    d_b1 = dirs[branch_indices[0]][2]
    d_b2 = dirs[branch_indices[1]][2] if len(branch_indices) > 1 else d_b1
    l_val, h_val, found = _safe_cross_dims(d_main, d_b1, d_b2)
    return int(d_main), int(d_b1), int(d_b2), int(l_val), int(h_val), bool(found)
class PropertiesDock(QDockWidget):
    """Property inspector for editing selected duct segment or network node."""
    item_updated = Signal()
    def __init__(self, parent=None) -> None:
        super().__init__("Свойства элемента", parent)
        self._current_item: DuctGraphicsItem | NodeGraphicsItem | None = None
        self._on_save_segment = None
        self._on_save_node = None
        self._get_rooms = None
        self._get_meta = None
        self._reducer_mode = False
        self._red_axis: tuple[float, float] = (1.0, 0.0)
        root = QWidget()
        self._layout = QVBoxLayout(root)
        self._header = QLabel("Ничего не выбрано")
        self._header.setStyleSheet("font-weight: bold;")
        self._layout.addWidget(self._header)
        self._form_widget = QWidget()
        self._form = QFormLayout(self._form_widget)
        # Duct segment fields (round ØD + rectangular A×B)
        self._shape_combo = QComboBox()
        self._shape_combo.addItem("Круглое (ØD)", DuctShape.ROUND.value)
        self._shape_combo.addItem("Прямоугольное (A×B)", DuctShape.RECT.value)
        self._shape_combo.currentIndexChanged.connect(self._on_duct_shape_ui_changed)
        self._diam_combo = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._diam_combo.addItem(f"Ø{d} мм", d)
        self._rect_preset_combo = QComboBox()
        for rw, rh in STANDARD_RECT_SIZES_MM:
            self._rect_preset_combo.addItem(f"{rw}×{rh} мм", f"{rw}x{rh}")
        self._rect_preset_combo.addItem("Свой размер A×B…", "custom")
        self._rect_preset_combo.currentIndexChanged.connect(self._on_rect_preset_changed)
        self._rect_w_spin = QDoubleSpinBox()
        self._rect_w_spin.setRange(100.0, 3000.0)
        self._rect_w_spin.setDecimals(0)
        self._rect_w_spin.setSingleStep(50.0)
        self._rect_w_spin.setSuffix(" мм")
        self._rect_h_spin = QDoubleSpinBox()
        self._rect_h_spin.setRange(50.0, 2000.0)
        self._rect_h_spin.setDecimals(0)
        self._rect_h_spin.setSingleStep(50.0)
        self._rect_h_spin.setSuffix(" мм")
        self._length_label = QLabel("-")
        self._flex_chk = QCheckBox("Гибкий воздуховод")
        self._flex_chk.setToolTip(
            "Гибкий воздуховод рисуется волнистыми линиями,\n"
            "в расчёте у него повышенная шероховатость (больше потери давления)."
        )
        self._seg_flow_spin = QDoubleSpinBox()
        self._seg_flow_spin.setRange(0.0, 50_000.0)
        self._seg_flow_spin.setSuffix(" м³/ч")
        self._zeta_extra_spin = QDoubleSpinBox()
        self._zeta_extra_spin.setRange(0.0, 100.0)
        self._zeta_extra_spin.setDecimals(2)
        # Node fields
        self._node_label_edit = QLineEdit()
        self._node_room_combo = QComboBox()
        self._node_room_combo.setToolTip(
            "Привязка воздухораспределителя, вытяжного зонта или конца ветки к помещению.\n"
            "Позволяет сверять фактический расход сети с нормой СП 60.13330 в таблице помещений."
        )
        self._node_flow_spin = QDoubleSpinBox()
        self._node_flow_spin.setRange(0.0, 500_000.0)
        self._node_flow_spin.setDecimals(0)
        self._node_flow_spin.setSingleStep(25.0)
        self._node_flow_spin.setSuffix(" м³/ч")
        self._transit_flow_label = QLabel("0 м³/ч")
        self._transit_flow_label.setStyleSheet("color: #334155;")
        self._end_elbow_chk = QCheckBox("Вертикальный отвод 90° (опуск в помещение)")
        self._end_elbow_chk.setToolTip(
            "Автоматически устанавливать вертикальный отвод 90° на конце ветки:\n"
            "• добавляется в спецификацию (КО-У-90-d),\n"
            "• отображается на плане и в выносной сноске,\n"
            "• учитывается в местных потерях давления.\n"
            "Снимите галочку, если труба заканчивается прямым выпуском или заглушкой."
        )
        # Данные глушителя (только для чтения, берутся из справочника)
        self._sil_info = QLabel("")
        self._sil_info.setWordWrap(True)
        # Переход между диаметрами
        self._red_type_combo = QComboBox()
        self._red_type_combo.addItem("Тип 1 — центральный", ReducerType.CENTRAL)
        self._red_type_combo.addItem("Тип 2 — односторонний", ReducerType.SIDE)
        self._red_type_combo.currentIndexChanged.connect(self._on_reducer_type_changed)
        self._red_side_combo = QComboBox()
        # Пункты («Вверх/Вниз» или «Влево/Вправо») заполняются при выборе перехода
        self._red_side_combo.addItem("Вверх", ReducerFlatSide.LEFT)
        self._red_side_combo.addItem("Вниз", ReducerFlatSide.RIGHT)
        self._red_side_combo.currentIndexChanged.connect(self._on_reducer_side_changed)
        self._red_side_combo.setToolTip(
            "Для одностороннего перехода: в какую сторону на плане он прижат\n"
            "(с этой стороны стенка остаётся прямой).\n"
            "Труба за переходом сдвигается так же."
        )
        self._red_info = QLabel("")
        self._red_info.setWordWrap(True)
        # Данные фасонной части (тройник, крестовина)
        self._fitting_info = QLabel("")
        self._fitting_info.setWordWrap(True)
        # Чертёж с размерами фасонной детали
        self._preview_widget = FittingPreviewWidget()
        # Отвод (выбор стандартного угла поворота)
        self._elbow_angle_combo = QComboBox()
        for ang in sorted(STANDARD_ELBOW_ANGLES_DEG):
            self._elbow_angle_combo.addItem(f"{ang}° (КО-У-{ang})", int(ang))
        # Дроссель-клапан
        self._damper_angle_spin = QDoubleSpinBox()
        self._damper_angle_spin.setRange(0.0, 90.0)
        self._damper_angle_spin.setDecimals(0)
        self._damper_angle_spin.setSingleStep(5.0)
        self._damper_angle_spin.setSuffix(" °")
        self._damper_angle_spin.setToolTip(
            "Угол поворота заслонки дроссель-клапана:\n"
            "0° — полностью открыт, 90° — закрыт."
        )
        self._damper_angle_spin.valueChanged.connect(self._on_damper_ui_changed)
        self._damper_manual_zeta_chk = QCheckBox("Задать КМС вручную")
        self._damper_manual_zeta_chk.toggled.connect(self._on_damper_ui_changed)
        self._damper_zeta_spin = QDoubleSpinBox()
        self._damper_zeta_spin.setRange(0.0, 5000.0)
        self._damper_zeta_spin.setDecimals(2)
        self._damper_zeta_spin.setSingleStep(0.5)
        self._damper_zeta_spin.valueChanged.connect(self._on_damper_ui_changed)
        # Box fields (коллектор, зонт вытяжной, ПВУ, приточная установка)
        self._box_w_spin = QDoubleSpinBox()
        self._box_w_spin.setRange(100.0, 6000.0)
        self._box_w_spin.setDecimals(0)
        self._box_w_spin.setSingleStep(50.0)
        self._box_w_spin.setSuffix(" мм")
        self._box_h_spin = QDoubleSpinBox()
        self._box_h_spin.setRange(100.0, 6000.0)
        self._box_h_spin.setDecimals(0)
        self._box_h_spin.setSingleStep(50.0)
        self._box_h_spin.setSuffix(" мм")
        self._collector_zeta_spin = QDoubleSpinBox()
        self._collector_zeta_spin.setRange(0.0, 100.0)
        self._collector_zeta_spin.setDecimals(2)
        self._collector_zeta_spin.setSingleStep(0.1)
        self._collector_zeta_spin.setToolTip(
            "Коэффициент местного сопротивления коллектора или вытяжного зонта."
        )
        self._unit_loss_spin = QDoubleSpinBox()
        self._unit_loss_spin.setRange(0.0, 5000.0)
        self._unit_loss_spin.setDecimals(0)
        self._unit_loss_spin.setSingleStep(10.0)
        self._unit_loss_spin.setSuffix(" Па")
        self._unit_loss_spin.setToolTip("Потеря давления в установке (из паспорта, вводится вручную).")
        self._recovery_spin = QDoubleSpinBox()
        self._recovery_spin.setRange(0.0, 100.0)
        self._recovery_spin.setDecimals(0)
        self._recovery_spin.setSingleStep(5.0)
        self._recovery_spin.setSuffix(" %")
        self._recovery_spin.setToolTip("КПД рекуперации. Пишется на значке, в тепловой расчёт не идёт.")
        self._heater_chk = QCheckBox("С нагревателем")
        self._heater_chk.toggled.connect(self._on_heater_toggled)
        self._heater_type_combo = QComboBox()
        self._heater_type_combo.addItem("Водяной", HeaterType.WATER)
        self._heater_type_combo.addItem("Электрический", HeaterType.ELECTRIC)
        self._heater_power_spin = QDoubleSpinBox()
        self._heater_power_spin.setRange(0.0, 5000.0)
        self._heater_power_spin.setDecimals(2)
        self._heater_power_spin.setSingleStep(0.5)
        self._heater_power_spin.setSuffix(" кВт")
        self._btn_calc_heater = QPushButton("Авторасчёт калорифера по tн (кВт)")
        self._btn_calc_heater.clicked.connect(self._auto_calc_unit_heater_kw)
        self._heater_loss_spin = QDoubleSpinBox()
        self._heater_loss_spin.setRange(0.0, 5000.0)
        self._heater_loss_spin.setDecimals(0)
        self._heater_loss_spin.setSingleStep(10.0)
        self._heater_loss_spin.setSuffix(" Па")
        self._heater_loss_spin.setToolTip(
            "Потеря давления нагревателя. При включённой галочке прибавляется\n"
            "к потере давления установки в приточной системе."
        )
        # Поля радиального вытяжного вентилятора («улитки» с выбросом вверх ↑)
        self._rf_catalog_combo = QComboBox()
        self._rf_catalog_combo.addItem("— Вручную (без привязки к каталогу) —", 0)
        self._rf_catalog_combo.currentIndexChanged.connect(self._on_radial_catalog_changed)

        self._rf_rot_combo = QComboBox()
        self._rf_rot_combo.addItem("0° (всас слева → выброс ↑ справа)", 0)
        self._rf_rot_combo.addItem("90° (всас сверху → выброс ↑ снизу)", 90)
        self._rf_rot_combo.addItem("180° (всас справа → выброс ↑ слева)", 180)
        self._rf_rot_combo.addItem("270° (всас снизу → выброс ↑ сверху)", 270)

        self._rf_in_shape_combo = QComboBox()
        self._rf_in_shape_combo.addItem("Круглый патрубок (ØD)", DuctShape.ROUND.value)
        self._rf_in_shape_combo.addItem("Плоский / прямоугольный (A × B)", DuctShape.RECT.value)
        self._rf_in_shape_combo.currentIndexChanged.connect(self._on_radial_shape_ui_changed)
        self._rf_in_diam_combo = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._rf_in_diam_combo.addItem(f"Ø{d} мм", int(d))
        self._rf_in_w_spin = QDoubleSpinBox()
        self._rf_in_w_spin.setRange(80.0, 2500.0)
        self._rf_in_w_spin.setDecimals(0)
        self._rf_in_w_spin.setSingleStep(10.0)
        self._rf_in_w_spin.setSuffix(" мм")
        self._rf_in_h_spin = QDoubleSpinBox()
        self._rf_in_h_spin.setRange(60.0, 2000.0)
        self._rf_in_h_spin.setDecimals(0)
        self._rf_in_h_spin.setSingleStep(10.0)
        self._rf_in_h_spin.setSuffix(" мм")

        self._rf_out_shape_combo = QComboBox()
        self._rf_out_shape_combo.addItem("Плоский фланец улитки (A × B)", DuctShape.RECT.value)
        self._rf_out_shape_combo.addItem("Круглый патрубок (ØD)", DuctShape.ROUND.value)
        self._rf_out_shape_combo.currentIndexChanged.connect(self._on_radial_shape_ui_changed)
        self._rf_out_diam_combo = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._rf_out_diam_combo.addItem(f"Ø{d} мм", int(d))
        self._rf_out_w_spin = QDoubleSpinBox()
        self._rf_out_w_spin.setRange(80.0, 2500.0)
        self._rf_out_w_spin.setDecimals(0)
        self._rf_out_w_spin.setSingleStep(10.0)
        self._rf_out_w_spin.setSuffix(" мм")
        self._rf_out_h_spin = QDoubleSpinBox()
        self._rf_out_h_spin.setRange(60.0, 2000.0)
        self._rf_out_h_spin.setDecimals(0)
        self._rf_out_h_spin.setSingleStep(10.0)
        self._rf_out_h_spin.setSuffix(" мм")

        self._rf_rise_spin = QDoubleSpinBox()
        self._rf_rise_spin.setRange(0.0, 50000.0)
        self._rf_rise_spin.setDecimals(0)
        self._rf_rise_spin.setSingleStep(250.0)
        self._rf_rise_spin.setSuffix(" мм")
        self._rf_rise_spin.setToolTip(
            "Высота вертикального участка выброса наверх (стояка H).\n"
            "Автоматически учитывается в аэродинамике и в спецификации воздуховодов."
        )
        self._rf_stack_diam_combo = QComboBox()
        for d in STANDARD_ROUND_DIAMETERS_MM:
            self._rf_stack_diam_combo.addItem(f"Ø{d} мм", int(d))
        self._rf_stack_diam_combo.setToolTip(
            "Диаметр круглой вертикальной трубы стояка выброса вверх.\n"
            "Переход с плоского фланца улитки (A×B → ØD) добавляется автоматически."
        )
        self._rf_cap_combo = QComboBox()
        for cap_t in (
            DischargeCapType.CAP_UMBRELLA,
            DischargeCapType.DEFLECTOR,
            DischargeCapType.ELBOW_OUT,
            DischargeCapType.TORCH,
        ):
            self._rf_cap_combo.addItem(DISCHARGE_CAP_TITLES[cap_t], cap_t.value)

        self._rf_flex_in_chk = QCheckBox("Включить в спецификацию (на всасе)")
        self._rf_flex_out_chk = QCheckBox("Включить в спецификацию (на выбросе)")
        self._form.addRow("Форма сечения:", self._shape_combo)
        self._form.addRow("Диаметр:", self._diam_combo)
        self._form.addRow("Типоразмер A×B:", self._rect_preset_combo)
        self._form.addRow("Ширина A (в плане):", self._rect_w_spin)
        self._form.addRow("Высота B:", self._rect_h_spin)
        self._form.addRow("Длина:", self._length_label)
        self._form.addRow("Тип:", self._flex_chk)
        self._form.addRow("Расход участка:", self._seg_flow_spin)
        self._form.addRow("Доп. КМС (ζ):", self._zeta_extra_spin)
        self._form.addRow("Маркировка узла:", self._node_label_edit)
        self._form.addRow("Помещение:", self._node_room_combo)
        self._form.addRow("Расход воздуха:", self._node_flow_spin)
        self._form.addRow("Транзитный расход:", self._transit_flow_label)
        self._form.addRow("Конец ветки:", self._end_elbow_chk)
        self._form.addRow("Угол отвода:", self._elbow_angle_combo)
        self._form.addRow("Угол закрытия (0°=откр.):", self._damper_angle_spin)
        self._form.addRow("КМС клапана:", self._damper_manual_zeta_chk)
        self._form.addRow("Значение КМС (ζ):", self._damper_zeta_spin)
        self._form.addRow("Тип перехода:", self._red_type_combo)
        self._form.addRow("Переход прижат:", self._red_side_combo)
        self._form.addRow("Ширина:", self._box_w_spin)
        self._form.addRow("Высота:", self._box_h_spin)
        self._form.addRow("КМС узла (ζ):", self._collector_zeta_spin)
        self._form.addRow("Потеря давления установки:", self._unit_loss_spin)
        self._form.addRow("КПД рекуперации:", self._recovery_spin)
        self._form.addRow("Нагреватель:", self._heater_chk)
        self._form.addRow("Тип нагревателя:", self._heater_type_combo)
        self._form.addRow("Мощность нагревателя:", self._heater_power_spin)
        self._form.addRow("", self._btn_calc_heater)
        self._form.addRow("Потеря давления нагревателя:", self._heater_loss_spin)
        self._form.addRow("Модель улитки:", self._rf_catalog_combo)
        self._form.addRow("Поворот на плане:", self._rf_rot_combo)
        self._form.addRow("Форма всаса:", self._rf_in_shape_combo)
        self._form.addRow("Диаметр всаса:", self._rf_in_diam_combo)
        self._form.addRow("Всас A (ширина):", self._rf_in_w_spin)
        self._form.addRow("Всас B (высота):", self._rf_in_h_spin)
        self._form.addRow("Форма выброса ↑:", self._rf_out_shape_combo)
        self._form.addRow("Диаметр выброса ↑:", self._rf_out_diam_combo)
        self._form.addRow("Фланец выброса A:", self._rf_out_w_spin)
        self._form.addRow("Фланец выброса B:", self._rf_out_h_spin)
        self._form.addRow("Подъём вверх H:", self._rf_rise_spin)
        self._form.addRow("Круглая труба стояка:", self._rf_stack_diam_combo)
        self._form.addRow("Оголовок стояка:", self._rf_cap_combo)
        self._form.addRow("Гибкая вставка (всас):", self._rf_flex_in_chk)
        self._form.addRow("Гибкая вставка (выброс):", self._rf_flex_out_chk)
        self._form.addRow(self._sil_info)
        self._form.addRow(self._red_info)
        self._form.addRow(self._fitting_info)
        self._form.addRow(self._preview_widget)
        self._layout.addWidget(self._form_widget)
        self._btn_apply = QPushButton("Применить")
        self._btn_apply.clicked.connect(self._apply_changes)
        self._layout.addWidget(self._btn_apply)
        self._layout.addStretch()
        self._form_widget.setVisible(False)
        self._btn_apply.setVisible(False)
        self._sil_info.setVisible(False)
        self._red_info.setVisible(False)
        self._fitting_info.setVisible(False)
        self._preview_widget.setVisible(False)
        self._set_box_fields_visible(False, False, False)
        self._set_radial_fan_fields_visible(False)
        self._set_reducer_fields_visible(False)
        self._set_elbow_damper_fields_visible(False, False)
        self._show_row(self._transit_flow_label, False)
        self._show_row(self._end_elbow_chk, False)
        self._show_row(self._node_room_combo, False)
        self.setWidget(root)
    def bind_callbacks(self, on_save_segment, on_save_node, get_rooms=None, get_meta=None) -> None:
        self._on_save_segment = on_save_segment
        self._on_save_node = on_save_node
        self._get_rooms = get_rooms
        self._get_meta = get_meta

    def _on_duct_shape_ui_changed(self) -> None:
        if not isinstance(self._current_item, DuctGraphicsItem):
            return
        is_rect = self._shape_combo.currentData() == DuctShape.RECT.value
        self._show_row(self._diam_combo, not is_rect)
        self._show_row(self._flex_chk, not is_rect)
        self._show_row(self._rect_preset_combo, is_rect)
        self._show_row(self._rect_w_spin, is_rect)
        self._show_row(self._rect_h_spin, is_rect)

    def _on_rect_preset_changed(self) -> None:
        val = str(self._rect_preset_combo.currentData() or "")
        if "x" in val:
            w_s, h_s = val.split("x", 1)
            self._rect_w_spin.setValue(float(w_s))
            self._rect_h_spin.setValue(float(h_s))

    def _auto_calc_unit_heater_kw(self) -> None:
        if not isinstance(self._current_item, NodeGraphicsItem):
            return
        node = self._current_item.node
        sc = self._current_item.scene()
        inc = sc.incident_ducts(node.id) if (sc and hasattr(sc, "incident_ducts")) else []
        flow = float(self._node_flow_spin.value())
        if flow <= 0.0 and inc:
            flow = max((float(it.segment.flow_m3h) for it in inc), default=0.0)
        meta = self._get_meta() if callable(self._get_meta) else None
        t_out = float(meta.outdoor_winter_temp_c) if meta is not None else -26.0
        t_in = float(meta.indoor_temp_c) if meta is not None else 20.0
        t_sup = float(meta.supply_target_temp_c) if meta is not None else 20.0
        probe = NetworkNode(
            system_id=node.system_id,
            node_type=node.node_type,
            recovery_eff_pct=float(self._recovery_spin.value()),
            heater_enabled=True,
        )
        th = calculate_unit_thermal_balance(probe, flow, t_out, t_in, t_sup)
        self._heater_chk.setChecked(True)
        self._heater_power_spin.setValue(th.required_heater_kw)
        self._fitting_info.setText(
            f"Тепловой расчёт (L={flow:.0f} м³/ч, tн={t_out:+.1f}°C → tприт={t_sup:+.1f}°C):\n"
            + (
                f"Рекуператор (η={th.recovery_eff_pct:g}%): до {th.t_after_recovery_c:+.1f}°C ({th.recovered_heat_kw:.2f} кВт)\n"
                if node.node_type == NodeType.ERV
                else ""
            )
            + f"Требуемая мощность калорифера: Qт = {th.required_heater_kw:.2f} кВт"
        )
        self._fitting_info.setVisible(True)

    def refresh_rooms_choices(self) -> None:
        """Обновить список помещений в выпадающем списке для текущего выбранного узла."""
        self._node_room_combo.blockSignals(True)
        cur_data = self._node_room_combo.currentData()
        if isinstance(self._current_item, NodeGraphicsItem):
            cur_data = self._current_item.node.room_id or 0
        self._node_room_combo.clear()
        self._node_room_combo.addItem("— Не привязано —", 0)
        rooms = self._get_rooms() if callable(self._get_rooms) else []
        for r in rooms:
            if r.id is None:
                continue
            self._node_room_combo.addItem(
                f"{r.number} — {r.name} (П:{r.calc_supply_m3h:.0f} / В:{r.calc_exhaust_m3h:.0f} м³/ч)",
                int(r.id),
            )
        idx = self._node_room_combo.findData(int(cur_data) if cur_data else 0)
        self._node_room_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._node_room_combo.blockSignals(False)
    # ------------------------------------------------------------------
    # Вспомогательное
    # ------------------------------------------------------------------
    def _show_row(self, widget: QWidget, vis: bool) -> None:
        widget.setVisible(vis)
        lbl = self._form.labelForField(widget)
        if lbl:
            lbl.setVisible(vis)
    def _on_heater_toggled(self, checked: bool) -> None:
        for w in (self._heater_type_combo, self._heater_power_spin, self._btn_calc_heater, self._heater_loss_spin):
            w.setEnabled(bool(checked))
    def _update_side_row(self) -> None:
        """Выбор стороны прижатия нужен только у одностороннего перехода."""
        is_side = self._red_type_combo.currentData() == ReducerType.SIDE
        self._show_row(self._red_side_combo, self._reducer_mode and is_side)
    def _reducer_axis(self, item: NodeGraphicsItem) -> tuple[float, float]:
        """Единичный вектор на плане от большого диаметра к малому."""
        node = item.node
        sc = item.scene()
        ducts = sc.incident_ducts(node.id) if (sc and hasattr(sc, "incident_ducts")) else []
        if len(ducts) == 2:
            a, b = ducts
            da = float(a.segment.diameter_mm)
            db = float(b.segment.diameter_mm)
            if abs(da - db) > 0.5:
                big = a if da > db else b
                try:
                    ux, uy = sc._visual_dir(big, node.id)
                    hyp = math.hypot(ux, uy)
                    if hyp > 1e-9:
                        return (-ux / hyp, -uy / hyp)
                except Exception:
                    pass
                other = big.end_node if big.start_node.id == node.id else big.start_node
                dx = float(node.x_mm) - float(other.x_mm)
                dy = float(node.y_mm) - float(other.y_mm)
                hyp = math.hypot(dx, dy)
                if hyp > 1e-9:
                    return (dx / hyp, dy / hyp)
        return (1.0, 0.0)
    def _rebuild_side_combo(self, current_side) -> None:
        """Заполняет список «Вверх/Вниз» (или «Влево/Вправо») по направлению трубы."""
        items = []
        for raw in (ReducerFlatSide.LEFT, ReducerFlatSide.RIGHT):
            screen = _screen_side(self._red_axis, raw)
            items.append((_PRESS_ORDER.get(screen, 0), _PRESS_TITLES.get(screen, screen), raw))
        items.sort(key=lambda t: t[0])
        self._red_side_combo.blockSignals(True)
        self._red_side_combo.clear()
        for _order, title, raw in items:
            self._red_side_combo.addItem(title, raw)
        idx = self._red_side_combo.findData(current_side)
        if idx < 0:
            idx = 0
        self._red_side_combo.setCurrentIndex(idx)
        self._red_side_combo.blockSignals(False)
    def _on_reducer_type_changed(self) -> None:
        self._update_side_row()
        self._refresh_reducer_preview()
    def _on_reducer_side_changed(self) -> None:
        self._refresh_reducer_preview()
    def _refresh_reducer_preview(self) -> bool:
        """Перерисовывает эскиз перехода по выбранным в панели значениям."""
        item = self._current_item
        if not isinstance(item, NodeGraphicsItem):
            return False
        if item.node.node_type != NodeType.REDUCER:
            return False
        sc = item.scene()
        g = sc.reducer_geometry(item.node) if (sc and hasattr(sc, "reducer_geometry")) else None
        if g is None:
            return False
        rtype = self._red_type_combo.currentData()
        raw = self._red_side_combo.currentData()
        if raw is None:
            raw = ReducerFlatSide.LEFT
        is_side = rtype == ReducerType.SIDE
        self._preview_widget.set_reducer(
            int(g.big_d),
            int(g.small_d),
            float(g.length_mm),
            is_side=is_side,
            press=_screen_side(self._red_axis, raw),
            axis=self._red_axis,
        )
        return True
    def _set_reducer_fields_visible(self, vis: bool) -> None:
        self._reducer_mode = vis
        self._show_row(self._red_type_combo, vis)
        self._update_side_row()
        self._red_info.setVisible(vis)

    def _set_radial_fan_fields_visible(
        self,
        vis: bool,
        has_plan_discharge: bool = False,
    ) -> None:
        self._radial_has_plan_discharge = has_plan_discharge
        for w in (
            self._rf_catalog_combo,
            self._rf_rot_combo,
            self._rf_in_shape_combo,
            self._rf_out_shape_combo,
            self._rf_rise_spin,
            self._rf_flex_in_chk,
            self._rf_flex_out_chk,
        ):
            self._show_row(w, vis)
        self._show_row(self._rf_stack_diam_combo, vis and not has_plan_discharge)
        self._show_row(self._rf_cap_combo, vis and not has_plan_discharge)
        if not vis:
            for w in (
                self._rf_in_diam_combo,
                self._rf_in_w_spin,
                self._rf_in_h_spin,
                self._rf_out_diam_combo,
                self._rf_out_w_spin,
                self._rf_out_h_spin,
            ):
                self._show_row(w, False)
        else:
            self._on_radial_shape_ui_changed()

    def _on_radial_shape_ui_changed(self) -> None:
        if not isinstance(self._current_item, NodeGraphicsItem):
            return
        if self._current_item.node.node_type != NodeType.RADIAL_FAN:
            return
        in_rect = self._rf_in_shape_combo.currentData() == DuctShape.RECT.value
        self._show_row(self._rf_in_diam_combo, not in_rect)
        self._show_row(self._rf_in_w_spin, in_rect)
        self._show_row(self._rf_in_h_spin, in_rect)

        out_rect = self._rf_out_shape_combo.currentData() == DuctShape.RECT.value
        self._show_row(self._rf_out_diam_combo, not out_rect)
        self._show_row(self._rf_out_w_spin, out_rect)
        self._show_row(self._rf_out_h_spin, out_rect)

    def _refresh_radial_catalog_choices(self, item: NodeGraphicsItem, selected_id: int | None) -> None:
        sc = item.scene()
        cat = getattr(sc, "catalog_repo", None) if sc is not None else None
        self._rf_catalog_combo.blockSignals(True)
        self._rf_catalog_combo.clear()
        self._rf_catalog_combo.addItem("— Вручную (без привязки к каталогу) —", 0)
        if cat is not None:
            for f in cat.list_fans():
                if f.fan_type == FanType.RADIAL and f.id is not None:
                    self._rf_catalog_combo.addItem(
                        f"{f.model_name} | Ø{f.connection_diameter_mm} | {f.power_w:.0f} Вт",
                        int(f.id),
                    )
        idx = self._rf_catalog_combo.findData(int(selected_id) if selected_id else 0)
        self._rf_catalog_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._rf_catalog_combo.blockSignals(False)

    def _on_radial_catalog_changed(self) -> None:
        if not isinstance(self._current_item, NodeGraphicsItem):
            return
        if self._current_item.node.node_type != NodeType.RADIAL_FAN:
            return
        sc = self._current_item.scene()
        cat = getattr(sc, "catalog_repo", None) if sc is not None else None
        fid = int(self._rf_catalog_combo.currentData() or 0)
        if cat is None or fid <= 0:
            return
        fan = cat.get_fan(fid)
        if fan is None:
            return
        d_in = max(100, int(fan.connection_diameter_mm))
        fw, fh = default_radial_flange_for_diameter(d_in)
        self._rf_in_shape_combo.setCurrentIndex(
            max(0, self._rf_in_shape_combo.findData(DuctShape.ROUND.value))
        )
        i_d = self._rf_in_diam_combo.findData(d_in)
        if i_d >= 0:
            self._rf_in_diam_combo.setCurrentIndex(i_d)
        self._rf_out_shape_combo.setCurrentIndex(
            max(0, self._rf_out_shape_combo.findData(DuctShape.RECT.value))
        )
        self._rf_out_w_spin.setValue(float(fw))
        self._rf_out_h_spin.setValue(float(fh))
        i_st = self._rf_stack_diam_combo.findData(d_in)
        if i_st >= 0:
            self._rf_stack_diam_combo.setCurrentIndex(i_st)
        if fan.nominal_flow_m3h > 0:
            self._node_flow_spin.setValue(float(fan.nominal_flow_m3h))

    def _radial_fan_summary_text(self, item: NodeGraphicsItem) -> str:
        node = item.node
        sc = item.scene()
        cat = getattr(sc, "catalog_repo", None) if sc is not None else None
        inc = sc.incident_ducts(node.id) if (sc and hasattr(sc, "incident_ducts")) else []
        dis_segs = [
            it.segment
            for it in inc
            if (it.segment.start_port if it.segment.start_node_id == node.id else it.segment.end_port)
            == UnitPort.DISCHARGE
        ]
        in_segs = [
            it.segment
            for it in inc
            if (it.segment.start_port if it.segment.start_node_id == node.id else it.segment.end_port)
            != UnitPort.DISCHARGE
        ]
        lines: list[str] = ["Тип: центробежный радиальный вентилятор («улитка», выброс вверх ↑)"]
        if node.fan_catalog_id and cat is not None:
            f = cat.get_fan(node.fan_catalog_id)
            if f is not None:
                lines.append(
                    f"Каталог: {f.model_name} (N = {f.power_w:.0f} Вт, "
                    f"L = {f.min_flow_m3h:.0f}…{f.max_flow_m3h:.0f} м³/ч, P ≤ {f.max_pressure_pa:.0f} Па)"
                )
        lines.append(f"Патрубок всаса: {node.inlet_section_label}")
        if len(in_segs) == 1 and in_segs[0].section_signature != node.inlet_section_signature:
            lines.append(f"  ↳ Переход на всасе: {in_segs[0].section_label} → {node.inlet_section_label} (авто)")
        lines.append(f"Нагнетательный патрубок вверх ↑: {node.outlet_section_label}")
        if not dis_segs:
            d_st = int(node.stack_diameter_mm)
            if node.outlet_section_signature != ("round", d_st, 0):
                lines.append(
                    f"  ↳ Переход на выбросе: {node.outlet_section_label} → круглая труба Ø{d_st} (авто)"
                )
            lines.append(
                f"Вертикальный стояк выброса: Ø{d_st} мм, H = {node.vertical_rise_mm / 1000.0:g} м, "
                f"{DISCHARGE_CAP_TITLES.get(node.discharge_cap, '')}"
            )
        else:
            s_out = dis_segs[0]
            if node.outlet_section_signature != s_out.section_signature:
                lines.append(
                    f"  ↳ Переход на выбросе: {node.outlet_section_label} → {s_out.section_label} (авто)"
                )
            lines.append(
                f"Подъём H = {node.vertical_rise_mm / 1000.0:g} м + отвод 90° в горизонтальную трассу ({s_out.section_label})"
            )
        return "\n".join(lines)

    def _set_elbow_damper_fields_visible(self, is_elbow: bool, is_damper: bool) -> None:
        self._show_row(self._elbow_angle_combo, is_elbow)
        self._show_row(self._damper_angle_spin, is_damper)
        self._show_row(self._damper_manual_zeta_chk, is_damper)
        self._show_row(self._damper_zeta_spin, is_damper and self._damper_manual_zeta_chk.isChecked())

    def _on_damper_ui_changed(self) -> None:
        item = self._current_item
        if not isinstance(item, NodeGraphicsItem) or item.node.node_type != NodeType.DAMPER:
            return
        manual = self._damper_manual_zeta_chk.isChecked()
        self._show_row(self._damper_zeta_spin, manual)
        angle = float(self._damper_angle_spin.value())
        auto_zeta = calc_damper_zeta(angle)
        if not manual:
            self._damper_zeta_spin.blockSignals(True)
            self._damper_zeta_spin.setValue(auto_zeta)
            self._damper_zeta_spin.blockSignals(False)
        zeta_eff = float(self._damper_zeta_spin.value()) if manual else auto_zeta
        sc = item.scene()
        ducts = sc.incident_ducts(item.node.id) if (sc and hasattr(sc, "incident_ducts")) else []
        diam = max((int(it.segment.diameter_mm) for it in ducts), default=160)
        self._fitting_info.setText(
            f"Обозначение: РВК-{diam}\n"
            f"Изготовитель: {CATALOG_MANUFACTURER}\n"
            f"Диаметр: Ø{diam} мм\n"
            f"Угол закрытия: {angle:.0f}° ({'закрыт' if angle >= 85 else 'открыт' if angle <= 1 else 'дросселирование'})\n"
            f"КМС клапана (ζ): {zeta_eff:.2f}"
        )
        self._fitting_info.setVisible(True)
        self._preview_widget.set_damper(diam, angle, zeta_eff)
        self._preview_widget.setVisible(True)
    def _silencer_text(self, item: NodeGraphicsItem) -> str:
        sc = item.scene()
        info = None
        if sc is not None and hasattr(sc, "silencer_item"):
            info = sc.silencer_item(item.node)
        if info is None:
            return "Данные глушителя не найдены в справочнике."
        lines = [f"Модель: {info.model_name}"]
        if info.manufacturer_name:
            lines.append(f"Производитель: {info.manufacturer_name}")
        lines.append(f"Ø присоединения: {info.connection_diameter_mm} мм")
        lines.append(f"Длина: {info.length_mm:.0f} мм")
        lines.append(f"КМС (ζ): {info.default_zeta:.2f}")
        lines.append(f"Затухание: {info.attenuation_db:.1f} дБ")
        return "\n".join(lines)
    def _reducer_text(self, item: NodeGraphicsItem) -> str:
        sc = item.scene()
        g = None
        inc = sc.incident_ducts(item.node.id) if (sc and hasattr(sc, "incident_ducts")) else []
        if sc is not None and hasattr(sc, "reducer_geometry"):
            g = sc.reducer_geometry(item.node)
        if g is None:
            return (
                "Переход не нарисован: он должен стоять на прямом участке "
                "между двумя воздуховодами разных сечений."
            )
        if len(inc) == 2 and (inc[0].segment.is_rect or inc[1].segment.is_rect):
            s_ord = sorted((it.segment for it in inc), key=lambda s: (s.area_m2, s.plan_width_mm), reverse=True)
            kind = "Переход прям./кругл." if s_ord[0].is_rect != s_ord[1].is_rect else "Переход прямоугольный"
            return (
                f"Обозначение: ПП-{s_ord[0].section_label}-{s_ord[1].section_label}\n"
                f"Тип: {kind}\n"
                f"Изготовитель: {CATALOG_MANUFACTURER}\n"
                f"Сечения: {s_ord[0].section_label} → {s_ord[1].section_label}\n"
                f"Длина L = {g.length_mm:.0f} мм"
            )
        lines = [
            f"Обозначение: {reducer_code(g)}",
            f"Изготовитель: {CATALOG_MANUFACTURER}",
            f"Ø1 = {g.big_d:.0f} мм, Ø2 = {g.small_d:.0f} мм",
            f"Длина L = {g.length_mm:.0f} мм",
        ]
        if not g.found:
            lines.append("Такой пары диаметров нет в каталоге: нестандартный переход, L принята по формуле.")
        return "\n".join(lines)
    # ------------------------------------------------------------------
    # Выбор элемента
    # ------------------------------------------------------------------
    def set_selected_item(self, item: DuctGraphicsItem | NodeGraphicsItem | None) -> None:
        self._current_item = item
        self._fitting_info.setVisible(False)
        self._preview_widget.setVisible(False)
        self._preview_widget.clear()
        if isinstance(item, DuctGraphicsItem):
            seg: DuctSegment = item.segment
            self._header.setText(f"Участок воздуховода #{seg.id or '-'} ({seg.section_label})")
            self._set_duct_fields_visible(True)
            self._set_node_fields_visible(False, show_flow=False)
            self._show_row(self._node_room_combo, False)
            self._show_row(self._transit_flow_label, False)
            self._show_row(self._end_elbow_chk, False)
            self._set_box_fields_visible(False, False, False)
            self._set_radial_fan_fields_visible(False)
            self._set_reducer_fields_visible(False)
            self._set_elbow_damper_fields_visible(False, False)
            self._sil_info.setVisible(False)
            self._shape_combo.blockSignals(True)
            s_idx = self._shape_combo.findData(seg.duct_shape.value)
            self._shape_combo.setCurrentIndex(max(0, s_idx))
            self._shape_combo.blockSignals(False)
            idx = self._diam_combo.findData(seg.diameter_mm)
            if idx >= 0:
                self._diam_combo.setCurrentIndex(idx)
            self._rect_preset_combo.blockSignals(True)
            p_idx = self._rect_preset_combo.findData(f"{seg.rect_width_mm}x{seg.rect_height_mm}")
            if p_idx >= 0:
                self._rect_preset_combo.setCurrentIndex(p_idx)
            else:
                self._rect_preset_combo.setCurrentIndex(self._rect_preset_combo.count() - 1)
            self._rect_preset_combo.blockSignals(False)
            self._rect_w_spin.setValue(float(seg.rect_width_mm))
            self._rect_h_spin.setValue(float(seg.rect_height_mm))
            self._on_duct_shape_ui_changed()
            d_eq_note = f", Dг={seg.hydraulic_diameter_mm:.0f} мм" if seg.is_rect else ""
            self._length_label.setText(f"{seg.length_mm:.0f} мм ({seg.length_mm / 1000.0:.2f} м{d_eq_note})")
            self._flex_chk.setChecked(is_flexible_segment(seg) and not seg.is_rect)
            self._seg_flow_spin.setValue(seg.flow_m3h)
            self._zeta_extra_spin.setValue(seg.zeta_extra)
            self._form_widget.setVisible(True)
            self._btn_apply.setVisible(True)
        elif isinstance(item, NodeGraphicsItem):
            node: NetworkNode = item.node
            sc = item.scene()
            incident_ducts = sc.incident_ducts(node.id) if (sc and hasattr(sc, "incident_ducts")) else []
            is_sil = node.node_type == NodeType.SILENCER
            is_red = node.node_type == NodeType.REDUCER
            is_damper = node.node_type == NodeType.DAMPER
            is_elbow_node = node.node_type == NodeType.ELBOW
            is_box = bool(node.is_box)
            is_collector = node.node_type == NodeType.COLLECTOR
            is_umbrella = node.node_type == NodeType.UMBRELLA
            is_radial_fan = node.node_type == NodeType.RADIAL_FAN
            is_unit = node.node_type in (NodeType.ERV, NodeType.SUPPLY_UNIT)
            is_erv = node.node_type == NodeType.ERV
            # Анализ фасонных узлов (отвод, тройник, крестовина)
            elbow_info = None
            tee_info = None
            cross_info = None
            if not is_sil and not is_red and not is_damper and not is_box:
                if is_elbow_node:
                    elbow_info = _analyze_elbow_node(node, incident_ducts)
                if len(incident_ducts) == 3:
                    tee_info = _analyze_tee_node(node, incident_ducts)
                elif len(incident_ducts) >= 4 or node.node_type == NodeType.CROSS:
                    cross_info = _analyze_cross_node(node, incident_ducts)
            if is_sil:
                self._header.setText(f"Шумоглушитель #{node.id or '-'}")
            elif is_damper:
                self._header.setText(f"Дроссель-клапан #{node.id or '-'}")
            elif is_red:
                self._header.setText(f"Переход между диаметрами #{node.id or '-'}")
            elif elbow_info is not None:
                self._header.setText(f"Отвод {elbow_info[0]}° (узел #{node.id or '-'})")
            elif tee_info is not None:
                self._header.setText(f"Тройник (узел #{node.id or '-'})")
            elif cross_info is not None:
                self._header.setText(f"Крестовина (узел #{node.id or '-'})")
            elif is_box:
                self._header.setText(f"{_box_title(node)} #{node.id or '-'}")
            elif node.node_type == NodeType.TERMINAL:
                t_info = sc.terminal_item(node) if (sc and hasattr(sc, "terminal_item")) else None
                if t_info is not None:
                    self._header.setText(f"{t_info.model_name} #{node.id or '-'}")
                else:
                    self._header.setText(f"Воздухораспределитель #{node.id or '-'}")
            else:
                self._header.setText(f"Узел сети ({node.node_type.value}) #{node.id or '-'}")
            self._set_duct_fields_visible(False)
            is_fan = node.node_type in (NodeType.FAN, NodeType.RADIAL_FAN)
            is_equip_capacity = is_unit or is_fan
            root_ids = sc._current_root_ids() if (sc and hasattr(sc, "_current_root_ids")) else set()
            is_outdoor_port_end = any(
                it.segment.start_port in (UnitPort.INTAKE, UnitPort.DISCHARGE)
                or it.segment.end_port in (UnitPort.INTAKE, UnitPort.DISCHARGE)
                for it in incident_ducts
            )
            is_branch_end = (
                len(incident_ducts) <= 1
                and node.node_type in (NodeType.OPEN_END, NodeType.TERMINAL)
                and node.id not in root_ids
                and not is_outdoor_port_end
            )
            is_demand_sink = (
                node.node_type in (NodeType.TERMINAL, NodeType.UMBRELLA) or is_branch_end
            ) and not is_outdoor_port_end
            show_flow = is_equip_capacity or is_demand_sink
            show_transit = (not show_flow) and len(incident_ducts) >= 1
            show_end_elbow = (
                len(incident_ducts) == 1
                and node.node_type in (NodeType.OPEN_END, NodeType.TERMINAL)
                and node.id not in root_ids
            )

            flow_lbl = self._form.labelForField(self._node_flow_spin)
            if isinstance(flow_lbl, QLabel):
                if is_equip_capacity:
                    flow_lbl.setText("Производительность:")
                    self._node_flow_spin.setToolTip(
                        "Номинальная (паспортная) производительность установки/вентилятора, м³/ч.\n"
                        "При аэродинамическом расчёте сравнивается с суммарным расходом веток."
                    )
                else:
                    flow_lbl.setText("Расход воздуха:")
                    self._node_flow_spin.setToolTip(
                        "Проектный расход воздуха через данную точку в помещение / из помещения, м³/ч."
                    )

            self._set_node_fields_visible(True, show_flow=show_flow)
            self._show_row(self._node_room_combo, is_demand_sink)
            if is_demand_sink:
                self.refresh_rooms_choices()
            self._show_row(self._transit_flow_label, show_transit)
            if show_transit:
                tr_val = max((float(it.segment.flow_m3h) for it in incident_ducts), default=0.0)
                self._transit_flow_label.setText(f"{tr_val:.0f} м³/ч (по расчёту сети)")
            self._show_row(self._end_elbow_chk, show_end_elbow)
            if show_end_elbow:
                self._end_elbow_chk.setChecked(bool(getattr(node, "end_elbow_90", True)))

            self._set_box_fields_visible(is_box, is_collector or is_umbrella, is_unit, is_erv=is_erv)
            has_plan_dis = is_radial_fan and any(
                (it.segment.start_port if it.segment.start_node_id == node.id else it.segment.end_port)
                == UnitPort.DISCHARGE
                for it in incident_ducts
            )
            self._set_radial_fan_fields_visible(is_radial_fan, has_plan_discharge=has_plan_dis)
            self._node_label_edit.setText(node.label)
            self._node_flow_spin.setValue(node.flow_m3h)
            if is_radial_fan:
                self._refresh_radial_catalog_choices(item, node.fan_catalog_id)
                q_rot = (int(round(node.rotation_deg / 90.0)) % 4) * 90
                r_idx = self._rf_rot_combo.findData(q_rot)
                self._rf_rot_combo.setCurrentIndex(max(0, r_idx))

                self._rf_in_shape_combo.blockSignals(True)
                self._rf_in_shape_combo.setCurrentIndex(
                    max(0, self._rf_in_shape_combo.findData(node.inlet_shape.value))
                )
                self._rf_in_shape_combo.blockSignals(False)
                in_d_idx = self._rf_in_diam_combo.findData(int(node.inlet_diameter_mm))
                if in_d_idx >= 0:
                    self._rf_in_diam_combo.setCurrentIndex(in_d_idx)
                self._rf_in_w_spin.setValue(float(node.inlet_width_mm))
                self._rf_in_h_spin.setValue(float(node.inlet_height_mm))

                self._rf_out_shape_combo.blockSignals(True)
                self._rf_out_shape_combo.setCurrentIndex(
                    max(0, self._rf_out_shape_combo.findData(node.outlet_shape.value))
                )
                self._rf_out_shape_combo.blockSignals(False)
                out_d_idx = self._rf_out_diam_combo.findData(int(node.outlet_diameter_mm))
                if out_d_idx >= 0:
                    self._rf_out_diam_combo.setCurrentIndex(out_d_idx)
                self._rf_out_w_spin.setValue(float(node.outlet_width_mm))
                self._rf_out_h_spin.setValue(float(node.outlet_height_mm))
                self._on_radial_shape_ui_changed()

                self._rf_rise_spin.setValue(float(node.vertical_rise_mm))
                st_idx = self._rf_stack_diam_combo.findData(int(node.stack_diameter_mm))
                if st_idx >= 0:
                    self._rf_stack_diam_combo.setCurrentIndex(st_idx)
                cap_idx = self._rf_cap_combo.findData(node.discharge_cap.value)
                self._rf_cap_combo.setCurrentIndex(max(0, cap_idx))
                self._rf_flex_in_chk.setChecked(bool(node.flex_inlet))
                self._rf_flex_out_chk.setChecked(bool(node.flex_outlet))
                self._fitting_info.setText(self._radial_fan_summary_text(item))
                self._fitting_info.setVisible(True)
            if node.node_type == NodeType.TERMINAL:
                t_info = sc.terminal_item(node) if (sc and hasattr(sc, "terminal_item")) else None
                if t_info is not None:
                    self._fitting_info.setText(
                        f"Модель: {t_info.model_name}\n"
                        f"Изготовитель: {t_info.manufacturer_name or CATALOG_MANUFACTURER}\n"
                        f"Монтаж: {t_info.mounting_type}\n"
                        f"Присоединение: Ø{t_info.connection_diameter_mm} мм\n"
                        f"Рабочий диапазон: {t_info.min_flow_m3h:.0f}–{t_info.max_flow_m3h:.0f} м³/ч\n"
                        f"КМС (ζ): {t_info.default_zeta:.2f} | Шум: {t_info.noise_dba_nom:.0f} дБА"
                    )
                    self._fitting_info.setVisible(True)
            if elbow_info is not None:
                ang_int, e_diam, e_len = elbow_info
                self._elbow_angle_combo.blockSignals(True)
                eidx = self._elbow_angle_combo.findData(ang_int)
                if eidx >= 0:
                    self._elbow_angle_combo.setCurrentIndex(eidx)
                self._elbow_angle_combo.blockSignals(False)
                ezeta = calc_elbow_zeta(float(ang_int), DEFAULT_ELBOW_RADIUS_RATIO)
                self._fitting_info.setText(
                    f"Обозначение: КО-У-{ang_int}-{e_diam}\n"
                    f"Изготовитель: {CATALOG_MANUFACTURER}\n"
                    f"Угол поворота: {ang_int}°\n"
                    f"Диаметр: Ø{e_diam} мм\n"
                    f"Длина L = {e_len} мм\n"
                    f"Расчётный КМС (ζ): {ezeta:.2f}"
                )
                self._fitting_info.setVisible(True)
                self._preview_widget.set_elbow(ang_int, e_diam, float(e_len))
                self._preview_widget.setVisible(True)
            if is_damper:
                self._damper_angle_spin.blockSignals(True)
                self._damper_manual_zeta_chk.blockSignals(True)
                self._damper_zeta_spin.blockSignals(True)
                self._damper_angle_spin.setValue(float(node.damper_angle_deg or 0.0))
                has_manual = node.zeta_override is not None
                self._damper_manual_zeta_chk.setChecked(has_manual)
                self._damper_zeta_spin.setValue(
                    float(node.zeta_override)
                    if has_manual
                    else calc_damper_zeta(float(node.damper_angle_deg or 0.0))
                )
                self._damper_angle_spin.blockSignals(False)
                self._damper_manual_zeta_chk.blockSignals(False)
                self._damper_zeta_spin.blockSignals(False)
            self._set_elbow_damper_fields_visible(elbow_info is not None, is_damper)
            if is_damper:
                self._on_damper_ui_changed()
            if is_red:
                try:
                    rtype = ReducerType(node.reducer_type)
                except (ValueError, TypeError):
                    rtype = ReducerType.CENTRAL
                try:
                    rside = ReducerFlatSide(node.reducer_flat_side)
                except (ValueError, TypeError):
                    rside = ReducerFlatSide.LEFT
                self._red_axis = self._reducer_axis(item)
                self._red_type_combo.blockSignals(True)
                tidx = self._red_type_combo.findData(rtype)
                if tidx >= 0:
                    self._red_type_combo.setCurrentIndex(tidx)
                self._red_type_combo.blockSignals(False)
                self._rebuild_side_combo(rside)
                self._red_info.setText(self._reducer_text(item))
                # Эскиз перехода
                if self._refresh_reducer_preview():
                    self._preview_widget.setVisible(True)
            self._set_reducer_fields_visible(is_red)
            if tee_info is not None:
                d_main, d_branch, l_val, h_val, found = tee_info
                lines = [
                    f"Обозначение: КТ-У-{d_main}-{d_branch}",
                    f"Изготовитель: {CATALOG_MANUFACTURER}",
                    f"Главный проход: Ø1 = {d_main} мм",
                    f"Ответвление: Ø2 = {d_branch} мм",
                    f"Размеры: L = {l_val} мм, H = {h_val} мм",
                ]
                if not found:
                    lines.append("(нестандартный типоразмер: L и H по формуле Арктос)")
                self._fitting_info.setText("\n".join(lines))
                self._fitting_info.setVisible(True)
                self._preview_widget.set_tee(d_main, d_branch, l_val, h_val)
                self._preview_widget.setVisible(True)
            elif cross_info is not None:
                d_main, d_b1, d_b2, l_val, h_val, found = cross_info
                b_str = f"{d_b1},{d_b2}" if d_b1 != d_b2 else f"{d_b1}"
                lines = [
                    f"Обозначение: КК-У-{d_main}-{b_str}",
                    f"Изготовитель: {CATALOG_MANUFACTURER}",
                    f"Главный проход: Ø1 = {d_main} мм",
                    f"Ответвления: Ø2 = {d_b1} мм, Ø3 = {d_b2} мм",
                    f"Размеры: L = {l_val} мм, H = {h_val} мм",
                ]
                if not found:
                    lines.append("(нестандартный типоразмер: L и H по формуле Арктос)")
                self._fitting_info.setText("\n".join(lines))
                self._fitting_info.setVisible(True)
                self._preview_widget.set_cross(d_main, d_b1, d_b2, l_val, h_val)
                self._preview_widget.setVisible(True)
            if is_box:
                self._box_w_spin.setValue(float(node.width_mm))
                self._box_h_spin.setValue(float(node.height_mm))
            if is_collector:
                z = node.zeta_override
                self._collector_zeta_spin.setValue(DEFAULT_COLLECTOR_ZETA if z is None else float(z))
            elif is_umbrella:
                z = node.zeta_override
                self._collector_zeta_spin.setValue(DEFAULT_UMBRELLA_ZETA if z is None else float(z))
            if is_unit:
                loss = node.unit_loss_pa
                self._unit_loss_spin.setValue(DEFAULT_UNIT_LOSS_PA if loss is None else float(loss))
                if is_erv:
                    eff = node.recovery_eff_pct
                    self._recovery_spin.setValue(
                        DEFAULT_RECOVERY_EFF_PCT if eff is None else float(eff)
                    )
                self._heater_chk.setChecked(bool(node.heater_enabled))
                try:
                    htype = HeaterType(node.heater_type)
                except (ValueError, TypeError):
                    htype = HeaterType.WATER
                hidx = self._heater_type_combo.findData(htype)
                if hidx >= 0:
                    self._heater_type_combo.setCurrentIndex(hidx)
                self._heater_power_spin.setValue(float(node.heater_power_kw or 0.0))
                hloss = node.heater_loss_pa
                self._heater_loss_spin.setValue(
                    DEFAULT_HEATER_LOSS_PA if hloss is None else float(hloss)
                )
                self._on_heater_toggled(self._heater_chk.isChecked())
            self._sil_info.setVisible(is_sil)
            if is_sil:
                self._sil_info.setText(self._silencer_text(item))
            self._form_widget.setVisible(True)
            self._btn_apply.setVisible(True)
        else:
            self._header.setText("Ничего не выбрано")
            self._set_radial_fan_fields_visible(False)
            self._set_reducer_fields_visible(False)
            self._set_elbow_damper_fields_visible(False, False)
            self._show_row(self._transit_flow_label, False)
            self._show_row(self._end_elbow_chk, False)
            self._form_widget.setVisible(False)
            self._btn_apply.setVisible(False)
            self._sil_info.setVisible(False)
    def _set_duct_fields_visible(self, vis: bool) -> None:
        for w in (
            self._shape_combo,
            self._diam_combo,
            self._rect_preset_combo,
            self._rect_w_spin,
            self._rect_h_spin,
            self._length_label,
            self._flex_chk,
            self._seg_flow_spin,
            self._zeta_extra_spin,
        ):
            self._show_row(w, vis)
        if not vis:
            for w in (self._rect_preset_combo, self._rect_w_spin, self._rect_h_spin):
                self._show_row(w, False)
    def _set_node_fields_visible(self, vis: bool, show_flow: bool = True) -> None:
        self._show_row(self._node_label_edit, vis)
        self._show_row(self._node_flow_spin, vis and show_flow)
    def _set_box_fields_visible(
        self,
        is_box: bool,
        is_collector: bool,
        is_unit: bool,
        is_erv: bool = False,
    ) -> None:
        self._show_row(self._box_w_spin, is_box)
        self._show_row(self._box_h_spin, is_box)
        self._show_row(self._collector_zeta_spin, is_collector)
        self._show_row(self._unit_loss_spin, is_unit)
        self._show_row(self._recovery_spin, is_unit and is_erv)
        self._show_row(self._heater_chk, is_unit)
        self._show_row(self._heater_type_combo, is_unit)
        self._show_row(self._heater_power_spin, is_unit)
        self._show_row(self._btn_calc_heater, is_unit)
        self._show_row(self._heater_loss_spin, is_unit)
    # ------------------------------------------------------------------
    # Применение
    # ------------------------------------------------------------------
    def _revert_diameter_combo(self, diameter_mm: int) -> None:
        idx = self._diam_combo.findData(diameter_mm)
        if idx >= 0:
            self._diam_combo.setCurrentIndex(idx)
    def _apply_changes(self) -> None:
        if isinstance(self._current_item, DuctGraphicsItem):
            item = self._current_item
            seg = item.segment
            # Сначала расход, КМС и тип трубы: при разрезании трубы переходами
            # новые куски унаследуют эти значения.
            seg.flow_m3h = self._seg_flow_spin.value()
            seg.zeta_extra = self._zeta_extra_spin.value()
            want_shape = DuctShape(str(self._shape_combo.currentData() or DuctShape.ROUND.value))
            want_flexible = self._flex_chk.isChecked() and want_shape == DuctShape.ROUND
            if want_flexible != is_flexible_segment(seg):
                seg.roughness_mm = roughness_for(want_flexible)
            replaced = False
            sc = item.scene()
            old_sig = seg.section_signature
            if want_shape == DuctShape.RECT:
                seg.duct_shape = DuctShape.RECT
                seg.rect_width_mm = int(round(self._rect_w_spin.value()))
                seg.rect_height_mm = int(round(self._rect_h_spin.value()))
                seg.diameter_mm = int(round(seg.hydraulic_diameter_mm))
                if seg.section_signature != old_sig and sc is not None and hasattr(sc, "sync_segment_section_reducers"):
                    sc.sync_segment_section_reducers(item)
            else:
                was_rect = seg.is_rect
                seg.duct_shape = DuctShape.ROUND
                new_d = int(self._diam_combo.currentData())
                if was_rect:
                    seg.diameter_mm = new_d
                    if sc is not None and hasattr(sc, "sync_segment_section_reducers"):
                        sc.sync_segment_section_reducers(item)
                elif new_d != seg.diameter_mm:
                    old_d = int(seg.diameter_mm)
                    near_silencer = any(
                        n.node_type == NodeType.SILENCER for n in (item.start_node, item.end_node)
                    )
                    if near_silencer:
                        QMessageBox.information(
                            self,
                            "Диаметр участка",
                            "Участок примыкает к глушителю, поэтому его диаметр менять нельзя.\n"
                            "Удалите глушитель и поставьте нужный по диаметру.",
                        )
                        self._revert_diameter_combo(old_d)
                    else:
                        if sc is not None and hasattr(sc, "change_segment_diameter"):
                            err, new_item = sc.change_segment_diameter(item, new_d)
                            if err:
                                QMessageBox.information(self, "Диаметр участка", err)
                                self._revert_diameter_combo(old_d)
                            elif new_item is not None and new_item is not item:
                                item = new_item
                                seg = item.segment
                                self._current_item = item
                                replaced = True
                        else:
                            seg.diameter_mm = new_d
            item.update_geometry()
            if self._on_save_segment:
                self._on_save_segment(seg)
            if replaced:
                item.setSelected(True)
            self.set_selected_item(item)
            self.item_updated.emit()
        elif isinstance(self._current_item, NodeGraphicsItem):
            item = self._current_item
            node = item.node
            node.label = self._node_label_edit.text().strip()
            if not self._node_room_combo.isHidden():
                raw_rid = self._node_room_combo.currentData()
                node.room_id = int(raw_rid) if (raw_rid is not None and int(raw_rid) > 0) else None
            if not self._node_flow_spin.isHidden():
                node.flow_m3h = float(self._node_flow_spin.value())
            if not self._end_elbow_chk.isHidden():
                node.end_elbow_90 = bool(self._end_elbow_chk.isChecked())
            if node.node_type == NodeType.DAMPER:
                node.damper_angle_deg = float(self._damper_angle_spin.value())
                if self._damper_manual_zeta_chk.isChecked():
                    node.zeta_override = float(self._damper_zeta_spin.value())
                else:
                    node.zeta_override = None
            if node.node_type == NodeType.ELBOW:
                sc = item.scene()
                want_angle = self._elbow_angle_combo.currentData()
                if want_angle is not None and sc is not None and hasattr(sc, "_drop_elbow"):
                    cur_info = _analyze_elbow_node(node, sc.incident_ducts(node.id))
                    if cur_info is not None and int(want_angle) != cur_info[0]:
                        sc._drop_elbow(int(want_angle), QPointF(node.x_mm, node.y_mm))
                        refreshed = sc._node_items.get(node.id) if node.id is not None else None
                        if refreshed is not None:
                            item = refreshed
                            self._current_item = refreshed
            if node.node_type == NodeType.REDUCER:
                rtype = self._red_type_combo.currentData()
                if rtype is not None:
                    node.reducer_type = rtype
                rside = self._red_side_combo.currentData()
                if rside is not None:
                    node.reducer_flat_side = rside
            size_changed = False
            if node.is_box:
                new_w = float(self._box_w_spin.value())
                new_h = float(self._box_h_spin.value())
                size_changed = (
                    abs(new_w - float(node.width_mm)) > 0.01
                    or abs(new_h - float(node.height_mm)) > 0.01
                )
                node.width_mm = new_w
                node.height_mm = new_h
            if node.node_type in (NodeType.COLLECTOR, NodeType.UMBRELLA):
                node.zeta_override = float(self._collector_zeta_spin.value())
            if node.node_type in (NodeType.ERV, NodeType.SUPPLY_UNIT):
                node.unit_loss_pa = float(self._unit_loss_spin.value())
                if node.node_type == NodeType.ERV:
                    node.recovery_eff_pct = float(self._recovery_spin.value())
                node.heater_enabled = self._heater_chk.isChecked()
                htype = self._heater_type_combo.currentData()
                if htype is not None:
                    node.heater_type = htype
                node.heater_power_kw = float(self._heater_power_spin.value())
                node.heater_loss_pa = float(self._heater_loss_spin.value())
            if node.node_type == NodeType.RADIAL_FAN:
                raw_fid = int(self._rf_catalog_combo.currentData() or 0)
                node.fan_catalog_id = raw_fid if raw_fid > 0 else None
                new_rot = float(self._rf_rot_combo.currentData() or 0)
                if abs(new_rot - float(node.rotation_deg)) > 0.1:
                    size_changed = True
                node.rotation_deg = new_rot
                node.inlet_shape = DuctShape(str(self._rf_in_shape_combo.currentData() or DuctShape.ROUND.value))
                node.inlet_diameter_mm = int(self._rf_in_diam_combo.currentData() or node.inlet_diameter_mm)
                node.inlet_width_mm = int(round(self._rf_in_w_spin.value()))
                node.inlet_height_mm = int(round(self._rf_in_h_spin.value()))
                node.outlet_shape = DuctShape(str(self._rf_out_shape_combo.currentData() or DuctShape.RECT.value))
                node.outlet_diameter_mm = int(self._rf_out_diam_combo.currentData() or node.outlet_diameter_mm)
                node.outlet_width_mm = int(round(self._rf_out_w_spin.value()))
                node.outlet_height_mm = int(round(self._rf_out_h_spin.value()))
                node.vertical_rise_mm = float(self._rf_rise_spin.value())
                if not self._rf_stack_diam_combo.isHidden():
                    node.stack_diameter_mm = int(self._rf_stack_diam_combo.currentData() or node.stack_diameter_mm)
                if not self._rf_cap_combo.isHidden():
                    node.discharge_cap = DischargeCapType(
                        str(self._rf_cap_combo.currentData() or DischargeCapType.CAP_UMBRELLA.value)
                    )
                node.flex_inlet = bool(self._rf_flex_in_chk.isChecked())
                node.flex_outlet = bool(self._rf_flex_out_chk.isChecked())
                self._fitting_info.setText(self._radial_fan_summary_text(item))
                self._fitting_info.setVisible(True)
            item.refresh_label()
            if self._on_save_node:
                self._on_save_node(node)
            sc = item.scene()
            if sc is not None and hasattr(sc, "_refresh_callouts"):
                sc._refresh_callouts()
            item.update()
            if node.node_type in (NodeType.REDUCER, NodeType.DAMPER, NodeType.ELBOW):
                if sc is not None and hasattr(sc, "network_changed"):
                    sc.network_changed.emit()
                if node.node_type == NodeType.REDUCER:
                    self._red_info.setText(self._reducer_text(item))
                    self._refresh_reducer_preview()
                else:
                    self.set_selected_item(item)
            if node.is_box:
                if sc is not None and hasattr(sc, "refresh_box_attachments"):
                    sc.refresh_box_attachments(node)
                item.update()
            if size_changed and self._on_save_node:
                # после пересчёта труб сохраняем узел ещё раз
                self._on_save_node(node)
            self.item_updated.emit()
