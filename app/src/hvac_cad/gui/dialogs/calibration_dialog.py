"""Dialog for 2-point underlay scale calibration in millimeters."""

from __future__ import annotations

import math

from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QLabel,
    QVBoxLayout,
)

from hvac_cad.gui.scene.geometry import compute_mm_per_px


class CalibrationDialog(QDialog):
    """Prompts user for real-world distance (mm) between two picked underlay points."""

    def __init__(
        self,
        p1_px: tuple[float, float],
        p2_px: tuple[float, float],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Калибровка масштаба подложки")
        self.setMinimumWidth(360)

        self.p1_px = p1_px
        self.p2_px = p2_px
        self.dist_px = math.hypot(p2_px[0] - p1_px[0], p2_px[1] - p1_px[1])

        layout = QVBoxLayout(self)
        form = QFormLayout()

        self._px_label = QLabel(f"{self.dist_px:.1f} px")
        form.addRow("Расстояние на изображении:", self._px_label)

        self._mm_spin = QDoubleSpinBox()
        self._mm_spin.setRange(10.0, 500_000.0)
        self._mm_spin.setDecimals(1)
        self._mm_spin.setSingleStep(100.0)
        self._mm_spin.setValue(3000.0)
        self._mm_spin.setSuffix(" мм")
        self._mm_spin.valueChanged.connect(self._update_scale_preview)
        form.addRow("Реальное расстояние:", self._mm_spin)

        self._scale_label = QLabel()
        form.addRow("Итоговый масштаб:", self._scale_label)

        layout.addLayout(form)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._update_scale_preview()

    def _update_scale_preview(self) -> None:
        try:
            mm_per_px = compute_mm_per_px(self.p1_px, self.p2_px, self._mm_spin.value())
            self._scale_label.setText(f"{mm_per_px:.4f} мм/px")
        except ValueError as exc:
            self._scale_label.setText(str(exc))

    @property
    def real_distance_mm(self) -> float:
        return self._mm_spin.value()

    @property
    def mm_per_px(self) -> float:
        return compute_mm_per_px(self.p1_px, self.p2_px, self._mm_spin.value())
