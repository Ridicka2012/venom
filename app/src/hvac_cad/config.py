"""Global application constants, paths, and engineering defaults."""
from __future__ import annotations
import os
import sys
from pathlib import Path
# Project root & assets (supports both source checkout and PyInstaller bundle)
PACKAGE_DIR = Path(__file__).resolve().parent
if hasattr(sys, "_MEIPASS"):
    PROJECT_ROOT = Path(sys._MEIPASS)  # type: ignore[attr-defined]
else:
    PROJECT_ROOT = PACKAGE_DIR.parent.parent
ASSETS_DIR = PROJECT_ROOT / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
ICONS_DIR = ASSETS_DIR / "icons"
def get_app_data_dir() -> Path:
    """Return cross-platform writable directory for application data (Windows/Linux/macOS)."""
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
    app_dir = base / "HVAC_CAD_MVP"
    app_dir.mkdir(parents=True, exist_ok=True)
    return app_dir
DEFAULT_CATALOG_DB_PATH = get_app_data_dir() / "catalog.db"
# Visual system colors (per HVAC design conventions)
SUPPLY_COLOR_HEX = "#0055FF"   # Приток — синий
EXHAUST_COLOR_HEX = "#DD2222"  # Вытяжка — красный
SUPPLY_SYSTEM_PALETTE: tuple[str, ...] = (
    "#0055FF",  # П1 — классический синий
    "#0088CC",  # П2 — голубой
    "#0D9488",  # П3 — бирюзовый
    "#2563EB",  # П4 — индиго
)
EXHAUST_SYSTEM_PALETTE: tuple[str, ...] = (
    "#DD2222",  # В1 — красный (общеобменная вытяжка)
    "#D97706",  # В2 — янтарно-оранжевый (санузлы)
    "#9333EA",  # В3 — фиолетовый (кухонный зонт / местные отсосы)
    "#BE185D",  # В4 — бордово-малиновый
)
# Engineering defaults (SP 60.13330.2020, air at t=20°C, p=101.325 kPa)
AIR_DENSITY_KG_M3 = 1.204
AIR_KINEMATIC_VISCOSITY_M2_S = 15.06e-6
AIR_VOLUMETRIC_HEAT_FACTOR_KW = 0.000336  # c_p * rho / 3600 ≈ 0.000336 кВт/(м³·ч·°C)
DEFAULT_OUTDOOR_WINTER_TEMP_C = -26.0
DEFAULT_INDOOR_TEMP_C = 20.0
DEFAULT_SUPPLY_TARGET_TEMP_C = 20.0
DEFAULT_STEEL_ROUGHNESS_MM = 0.1  # Оцинкованная сталь (спирально-навивная/прямошовная)
DEFAULT_ELBOW_RADIUS_RATIO = 1.0  # R/D стандартного отвода
# Standard round duct diameters (mm) per catalog "Арктос" (круглые воздуховоды)
STANDARD_ROUND_DIAMETERS_MM: tuple[int, ...] = (
    100, 125, 160, 200, 224, 250, 280, 300, 315, 355,
    400, 450, 500, 630, 710, 800, 1000, 1120, 1250,
)
# Стандартные прямоугольные сечения воздуховодов (ширина A × высота B, мм) по СП 60.13330 / ГОСТ
STANDARD_RECT_SIZES_MM: tuple[tuple[int, int], ...] = (
    (150, 100),
    (180, 130),
    (204, 60),
    (200, 100),
    (220, 160),
    (250, 100),
    (250, 150),
    (250, 180),
    (300, 100),
    (300, 150),
    (300, 200),
    (315, 220),
    (400, 150),
    (400, 200),
    (400, 250),
    (400, 280),
    (500, 250),
    (500, 300),
    (500, 350),
    (600, 300),
    (600, 400),
    (800, 400),
)
# Длина стандартного прямого куска воздуховода (мм): на каждом стыке кусков ставится ниппель
STANDARD_DUCT_PIECE_LENGTH_MM = 3000.0
# Углы отводов по каталогу Арктос (градусы)
STANDARD_ELBOW_ANGLES_DEG: tuple[int, ...] = (90, 60, 45, 30, 15)
# Производитель фасонных изделий и воздуховодов в спецификации
CATALOG_MANUFACTURER = "Арктос"
# Default fan selection reserve (SP 60.13330)
DEFAULT_FAN_FLOW_RESERVE_PCT = 10.0
DEFAULT_FAN_PRESSURE_RESERVE_PCT = 10.0
DEFAULT_BRANCH_IMBALANCE_LIMIT_PCT = 10.0  # Допустимая невязка по СП 60.13330
PROJECT_FILE_EXTENSION = ".hvac.sqlite"
