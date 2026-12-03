"""DDL schema for portable project files (*.hvac.sqlite)."""
from __future__ import annotations
import sqlite3
PROJECT_SCHEMA_VERSION = 3
class ProjectSchemaVersionError(Exception):
    """Файл проекта создан другой версией программы и не может быть открыт."""
    def __init__(self, found_version: int, expected_version: int) -> None:
        self.found_version = found_version
        self.expected_version = expected_version
        super().__init__(
            f"Версия структуры файла проекта: {found_version}, "
            f"а программа работает с версией {expected_version}."
        )
PROJECT_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS project_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    project_code TEXT NOT NULL DEFAULT '01-2026-ОВ',
    project_name TEXT NOT NULL DEFAULT 'Система вентиляции помещений',
    object_address TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL DEFAULT 'Р',
    organization TEXT NOT NULL DEFAULT 'ООО «ПроектОВиК»',
    designer TEXT NOT NULL DEFAULT '',
    checker TEXT NOT NULL DEFAULT '',
    sheet_format TEXT NOT NULL DEFAULT 'A3' CHECK (sheet_format IN ('A3', 'A2', 'A1')),
    sheet_scale_text TEXT NOT NULL DEFAULT '1:100',
    duct_render_mode TEXT NOT NULL DEFAULT 'double_line'
        CHECK (duct_render_mode IN ('single_line', 'double_line')),
    allow_table_overflow_sheet INTEGER NOT NULL DEFAULT 1 CHECK (allow_table_overflow_sheet IN (0, 1)),
    outdoor_winter_temp_c REAL NOT NULL DEFAULT -26.0,
    indoor_temp_c REAL NOT NULL DEFAULT 20.0,
    supply_target_temp_c REAL NOT NULL DEFAULT 20.0
);
CREATE TABLE IF NOT EXISTS underlay_plans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL DEFAULT 'План 1 этажа',
    image_path TEXT NOT NULL DEFAULT '',
    image_width_px INTEGER NOT NULL DEFAULT 0,
    image_height_px INTEGER NOT NULL DEFAULT 0,
    calib_p1_x_px REAL NOT NULL DEFAULT 0.0,
    calib_p1_y_px REAL NOT NULL DEFAULT 0.0,
    calib_p2_x_px REAL NOT NULL DEFAULT 0.0,
    calib_p2_y_px REAL NOT NULL DEFAULT 0.0,
    calib_real_dist_mm REAL NOT NULL DEFAULT 1000.0 CHECK (calib_real_dist_mm > 0),
    mm_per_px REAL NOT NULL DEFAULT 10.0 CHECK (mm_per_px > 0),
    image_blob BLOB,
    pdf_page INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS rooms (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    number TEXT NOT NULL,
    name TEXT NOT NULL,
    room_type TEXT NOT NULL DEFAULT 'custom',
    area_m2 REAL NOT NULL CHECK (area_m2 > 0),
    height_m REAL NOT NULL CHECK (height_m > 0),
    occupants_count INTEGER NOT NULL DEFAULT 0 CHECK (occupants_count >= 0),
    norm_flow_per_person_m3h REAL NOT NULL DEFAULT 60.0 CHECK (norm_flow_per_person_m3h >= 0),
    supply_rate_1h REAL NOT NULL DEFAULT 1.0 CHECK (supply_rate_1h >= 0),
    exhaust_rate_1h REAL NOT NULL DEFAULT 1.0 CHECK (exhaust_rate_1h >= 0),
    calc_method TEXT NOT NULL DEFAULT 'max_rate_people'
        CHECK (calc_method IN ('by_rate', 'by_people', 'max_rate_people', 'manual')),
    manual_supply_m3h REAL NOT NULL DEFAULT 0.0 CHECK (manual_supply_m3h >= 0),
    manual_exhaust_m3h REAL NOT NULL DEFAULT 0.0 CHECK (manual_exhaust_m3h >= 0),
    calc_supply_m3h REAL NOT NULL DEFAULT 0.0 CHECK (calc_supply_m3h >= 0),
    calc_exhaust_m3h REAL NOT NULL DEFAULT 0.0 CHECK (calc_exhaust_m3h >= 0),
    polygon_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS vent_systems (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    system_type TEXT NOT NULL CHECK (system_type IN ('supply', 'exhaust')),
    color_hex TEXT NOT NULL DEFAULT '#0055FF',
    fan_catalog_id INTEGER,
    fan_reserve_flow_pct REAL NOT NULL DEFAULT 10.0 CHECK (fan_reserve_flow_pct >= 0),
    fan_reserve_pressure_pct REAL NOT NULL DEFAULT 10.0 CHECK (fan_reserve_pressure_pct >= 0)
);
CREATE TABLE IF NOT EXISTS network_nodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    system_id INTEGER NOT NULL REFERENCES vent_systems(id) ON DELETE CASCADE,
    node_type TEXT NOT NULL
        CHECK (node_type IN ('fan', 'junction', 'elbow', 'reducer', 'terminal', 'open_end',
                             'silencer', 'collector', 'erv', 'supply_unit',
                             'cross', 'damper', 'umbrella', 'radial_fan')),
    x_mm REAL NOT NULL,
    y_mm REAL NOT NULL,
    elevation_mm REAL NOT NULL DEFAULT 2800.0,
    rotation_deg REAL NOT NULL DEFAULT 0.0,
    room_id INTEGER REFERENCES rooms(id) ON DELETE SET NULL,
    fitting_catalog_id INTEGER,
    terminal_catalog_id INTEGER,
    fan_catalog_id INTEGER,
    silencer_catalog_id INTEGER,
    flow_m3h REAL NOT NULL DEFAULT 0.0 CHECK (flow_m3h >= 0),
    zeta_override REAL CHECK (zeta_override IS NULL OR zeta_override >= 0),
    label TEXT NOT NULL DEFAULT '',
    width_mm REAL NOT NULL DEFAULT 0.0 CHECK (width_mm >= 0),
    height_mm REAL NOT NULL DEFAULT 0.0 CHECK (height_mm >= 0),
    unit_loss_pa REAL NOT NULL DEFAULT 0.0 CHECK (unit_loss_pa >= 0),
    recovery_eff_pct REAL NOT NULL DEFAULT 70.0
        CHECK (recovery_eff_pct >= 0 AND recovery_eff_pct <= 100),
    heater_enabled INTEGER NOT NULL DEFAULT 0 CHECK (heater_enabled IN (0, 1)),
    heater_type TEXT NOT NULL DEFAULT 'water' CHECK (heater_type IN ('water', 'electric')),
    heater_power_kw REAL NOT NULL DEFAULT 0.0 CHECK (heater_power_kw >= 0),
    heater_loss_pa REAL NOT NULL DEFAULT 50.0 CHECK (heater_loss_pa >= 0),
    exhaust_system_id INTEGER REFERENCES vent_systems(id) ON DELETE SET NULL,
    reducer_type TEXT NOT NULL DEFAULT 'central' CHECK (reducer_type IN ('central', 'side')),
    reducer_flat_side TEXT NOT NULL DEFAULT 'left' CHECK (reducer_flat_side IN ('left', 'right')),
    damper_angle_deg REAL NOT NULL DEFAULT 0.0
        CHECK (damper_angle_deg >= 0 AND damper_angle_deg <= 90),
    end_elbow_90 INTEGER NOT NULL DEFAULT 1 CHECK (end_elbow_90 IN (0, 1)),
    inlet_shape TEXT NOT NULL DEFAULT 'round' CHECK (inlet_shape IN ('round', 'rect')),
    inlet_diameter_mm INTEGER NOT NULL DEFAULT 250 CHECK (inlet_diameter_mm > 0),
    inlet_width_mm INTEGER NOT NULL DEFAULT 250 CHECK (inlet_width_mm >= 0),
    inlet_height_mm INTEGER NOT NULL DEFAULT 180 CHECK (inlet_height_mm >= 0),
    outlet_shape TEXT NOT NULL DEFAULT 'rect' CHECK (outlet_shape IN ('round', 'rect')),
    outlet_diameter_mm INTEGER NOT NULL DEFAULT 250 CHECK (outlet_diameter_mm > 0),
    outlet_width_mm INTEGER NOT NULL DEFAULT 250 CHECK (outlet_width_mm >= 0),
    outlet_height_mm INTEGER NOT NULL DEFAULT 180 CHECK (outlet_height_mm >= 0),
    vertical_rise_mm REAL NOT NULL DEFAULT 3000.0 CHECK (vertical_rise_mm >= 0),
    stack_diameter_mm INTEGER NOT NULL DEFAULT 250 CHECK (stack_diameter_mm > 0),
    discharge_cap TEXT NOT NULL DEFAULT 'umbrella'
        CHECK (discharge_cap IN ('umbrella', 'deflector', 'torch', 'elbow_out')),
    flex_inlet INTEGER NOT NULL DEFAULT 1 CHECK (flex_inlet IN (0, 1)),
    flex_outlet INTEGER NOT NULL DEFAULT 1 CHECK (flex_outlet IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_network_nodes_system
    ON network_nodes (system_id);
CREATE INDEX IF NOT EXISTS idx_network_nodes_exhaust_system
    ON network_nodes (exhaust_system_id);
CREATE TABLE IF NOT EXISTS duct_segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    system_id INTEGER NOT NULL REFERENCES vent_systems(id) ON DELETE CASCADE,
    start_node_id INTEGER NOT NULL REFERENCES network_nodes(id) ON DELETE CASCADE,
    end_node_id INTEGER NOT NULL REFERENCES network_nodes(id) ON DELETE CASCADE,
    duct_catalog_id INTEGER,
    diameter_mm INTEGER NOT NULL CHECK (diameter_mm > 0),
    length_mm REAL NOT NULL CHECK (length_mm > 0),
    roughness_mm REAL NOT NULL DEFAULT 0.1 CHECK (roughness_mm >= 0),
    flow_m3h REAL NOT NULL DEFAULT 0.0 CHECK (flow_m3h >= 0),
    zeta_extra REAL NOT NULL DEFAULT 0.0 CHECK (zeta_extra >= 0),
    start_port TEXT
        CHECK (start_port IS NULL OR start_port IN ('supply', 'exhaust', 'intake', 'discharge')),
    end_port TEXT
        CHECK (end_port IS NULL OR end_port IN ('supply', 'exhaust', 'intake', 'discharge')),
    duct_shape TEXT NOT NULL DEFAULT 'round' CHECK (duct_shape IN ('round', 'rect')),
    rect_width_mm INTEGER NOT NULL DEFAULT 0 CHECK (rect_width_mm >= 0),
    rect_height_mm INTEGER NOT NULL DEFAULT 0 CHECK (rect_height_mm >= 0),
    CHECK (start_node_id != end_node_id)
);
CREATE INDEX IF NOT EXISTS idx_duct_segments_system
    ON duct_segments (system_id);
"""
def read_project_schema_version(conn: sqlite3.Connection) -> int | None:
    """Версия структуры уже существующего файла проекта; None, если файл пустой (новый)."""
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'"
    )
    if cur.fetchone() is None:
        return None
    row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    if row is None or row[0] is None:
        return None
    return int(row[0])
def init_project_schema(conn: sqlite3.Connection) -> None:
    """Create project tables, default metadata row, and schema version.
    Если файл создан другой версией программы, вызывает ProjectSchemaVersionError
    (файл при этом не изменяется).
    """
    found = read_project_schema_version(conn)
    if found is not None and found != PROJECT_SCHEMA_VERSION:
        raise ProjectSchemaVersionError(found, PROJECT_SCHEMA_VERSION)
    conn.executescript(PROJECT_DDL)
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(network_nodes)").fetchall()}
    if "end_elbow_90" not in cols:
        conn.execute(
            "ALTER TABLE network_nodes ADD COLUMN end_elbow_90 INTEGER NOT NULL DEFAULT 1 "
            "CHECK (end_elbow_90 IN (0, 1))"
        )
    _radial_node_alters: tuple[tuple[str, str], ...] = (
        ("inlet_shape", "TEXT NOT NULL DEFAULT 'round'"),
        ("inlet_diameter_mm", "INTEGER NOT NULL DEFAULT 250"),
        ("inlet_width_mm", "INTEGER NOT NULL DEFAULT 250"),
        ("inlet_height_mm", "INTEGER NOT NULL DEFAULT 180"),
        ("outlet_shape", "TEXT NOT NULL DEFAULT 'rect'"),
        ("outlet_diameter_mm", "INTEGER NOT NULL DEFAULT 250"),
        ("outlet_width_mm", "INTEGER NOT NULL DEFAULT 250"),
        ("outlet_height_mm", "INTEGER NOT NULL DEFAULT 180"),
        ("vertical_rise_mm", "REAL NOT NULL DEFAULT 3000.0"),
        ("stack_diameter_mm", "INTEGER NOT NULL DEFAULT 250"),
        ("discharge_cap", "TEXT NOT NULL DEFAULT 'umbrella'"),
        ("flex_inlet", "INTEGER NOT NULL DEFAULT 1"),
        ("flex_outlet", "INTEGER NOT NULL DEFAULT 1"),
    )
    for col_name, col_ddl in _radial_node_alters:
        if col_name not in cols:
            conn.execute(f"ALTER TABLE network_nodes ADD COLUMN {col_name} {col_ddl}")

    # Если в существующем проекте на таблице network_nodes стоял старый CHECK без 'radial_fan',
    # обновляем таблицу с сохранением всех ID и связей.
    # ВАЖНО: PRAGMA legacy_alter_table = ON обязателен, чтобы SQLite 3.26+ при RENAME
    # не переписал FOREIGN KEY в duct_segments на '_network_nodes_old'!
    tbl_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'network_nodes'"
    ).fetchone()
    tbl_sql = str(tbl_sql_row[0] or "") if tbl_sql_row else ""
    if "CHECK" in tbl_sql.upper() and "radial_fan" not in tbl_sql:
        cur_cols = [str(r[1]) for r in conn.execute("PRAGMA table_info(network_nodes)").fetchall()]
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            conn.execute("ALTER TABLE network_nodes RENAME TO _network_nodes_old")
            conn.executescript(PROJECT_DDL)
            new_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(network_nodes)").fetchall()}
            common_cols = [c for c in cur_cols if c in new_cols]
            c_sql = ", ".join(common_cols)
            conn.execute(
                f"INSERT INTO network_nodes ({c_sql}) SELECT {c_sql} FROM _network_nodes_old"
            )
            conn.execute("DROP TABLE _network_nodes_old")
            conn.commit()
        finally:
            conn.execute("PRAGMA legacy_alter_table = OFF")
            conn.execute("PRAGMA foreign_keys = ON")

    # Автоматическое лечение уже открытых ранее файлов проекта, где SQLite успел переписать
    # внешний ключ duct_segments на несуществующую таблицу '_network_nodes_old':
    seg_sql_row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'duct_segments'"
    ).fetchone()
    seg_sql = str(seg_sql_row[0] or "") if seg_sql_row else ""
    if "_network_nodes_old" in seg_sql:
        cur_seg_cols = [str(r[1]) for r in conn.execute("PRAGMA table_info(duct_segments)").fetchall()]
        conn.commit()
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("PRAGMA legacy_alter_table = ON")
        try:
            conn.execute("ALTER TABLE duct_segments RENAME TO _duct_segments_broken")
            conn.executescript(PROJECT_DDL)
            new_seg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(duct_segments)").fetchall()}
            common_seg_cols = [c for c in cur_seg_cols if c in new_seg_cols]
            sc_sql = ", ".join(common_seg_cols)
            conn.execute(
                f"INSERT INTO duct_segments ({sc_sql}) SELECT {sc_sql} FROM _duct_segments_broken"
            )
            conn.execute("DROP TABLE _duct_segments_broken")
            conn.commit()
        finally:
            conn.execute("PRAGMA legacy_alter_table = OFF")
            conn.execute("PRAGMA foreign_keys = ON")
    room_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(rooms)").fetchall()}
    if "room_type" not in room_cols:
        conn.execute(
            "ALTER TABLE rooms ADD COLUMN room_type TEXT NOT NULL DEFAULT 'custom'"
        )
    meta_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(project_meta)").fetchall()}
    if "outdoor_winter_temp_c" not in meta_cols:
        conn.execute(
            "ALTER TABLE project_meta ADD COLUMN outdoor_winter_temp_c REAL NOT NULL DEFAULT -26.0"
        )
    if "indoor_temp_c" not in meta_cols:
        conn.execute(
            "ALTER TABLE project_meta ADD COLUMN indoor_temp_c REAL NOT NULL DEFAULT 20.0"
        )
    if "supply_target_temp_c" not in meta_cols:
        conn.execute(
            "ALTER TABLE project_meta ADD COLUMN supply_target_temp_c REAL NOT NULL DEFAULT 20.0"
        )
    underlay_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(underlay_plans)").fetchall()}
    if "image_blob" not in underlay_cols:
        conn.execute("ALTER TABLE underlay_plans ADD COLUMN image_blob BLOB")
    if "pdf_page" not in underlay_cols:
        conn.execute(
            "ALTER TABLE underlay_plans ADD COLUMN pdf_page INTEGER NOT NULL DEFAULT 1"
        )
    seg_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(duct_segments)").fetchall()}
    if "duct_shape" not in seg_cols:
        conn.execute(
            "ALTER TABLE duct_segments ADD COLUMN duct_shape TEXT NOT NULL DEFAULT 'round' "
            "CHECK (duct_shape IN ('round', 'rect'))"
        )
    if "rect_width_mm" not in seg_cols:
        conn.execute(
            "ALTER TABLE duct_segments ADD COLUMN rect_width_mm INTEGER NOT NULL DEFAULT 0 "
            "CHECK (rect_width_mm >= 0)"
        )
    if "rect_height_mm" not in seg_cols:
        conn.execute(
            "ALTER TABLE duct_segments ADD COLUMN rect_height_mm INTEGER NOT NULL DEFAULT 0 "
            "CHECK (rect_height_mm >= 0)"
        )
    cur = conn.execute(
        "SELECT version FROM schema_version WHERE version = ?",
        (PROJECT_SCHEMA_VERSION,),
    )
    if cur.fetchone() is None:
        conn.execute(
            "INSERT INTO schema_version (version) VALUES (?)",
            (PROJECT_SCHEMA_VERSION,),
        )
    cur_meta = conn.execute("SELECT id FROM project_meta WHERE id = 1")
    if cur_meta.fetchone() is None:
        conn.execute("INSERT INTO project_meta (id) VALUES (1)")
    conn.commit()
