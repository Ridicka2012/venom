"""DDL schema for the equipment & parts catalog database (catalog.db)."""
from __future__ import annotations

import sqlite3

CATALOG_SCHEMA_VERSION = 1

CATALOG_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS manufacturers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    country TEXT NOT NULL DEFAULT '',
    website TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS duct_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    diameter_mm INTEGER NOT NULL CHECK (diameter_mm > 0),
    wall_thickness_mm REAL NOT NULL CHECK (wall_thickness_mm > 0),
    roughness_mm REAL NOT NULL CHECK (roughness_mm >= 0),
    material TEXT NOT NULL DEFAULT 'Оцинкованная сталь',
    standard TEXT NOT NULL DEFAULT 'ГОСТ 24751-81 / СП 60.13330',
    manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_duct_catalog_diameter
    ON duct_catalog (diameter_mm);

CREATE TABLE IF NOT EXISTS fitting_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (
        kind IN ('elbow_90', 'elbow_60', 'elbow_45', 'elbow_30', 'elbow_15', 'tee', 'reducer')
    ),
    name TEXT NOT NULL,
    diameter_mm INTEGER NOT NULL CHECK (diameter_mm > 0),
    diameter2_mm INTEGER CHECK (diameter2_mm IS NULL OR diameter2_mm > 0),
    angle_deg REAL NOT NULL DEFAULT 90.0,
    radius_ratio REAL NOT NULL DEFAULT 1.0 CHECK (radius_ratio > 0),
    default_zeta REAL NOT NULL CHECK (default_zeta >= 0),
    manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_fitting_catalog_kind_diam
    ON fitting_catalog (kind, diameter_mm);

CREATE TABLE IF NOT EXISTS terminal_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('grille', 'diffuser', 'valve')),
    model_name TEXT NOT NULL,
    mounting_type TEXT NOT NULL DEFAULT 'Потолочный / стеновой',
    connection_diameter_mm INTEGER NOT NULL CHECK (connection_diameter_mm > 0),
    min_flow_m3h REAL NOT NULL CHECK (min_flow_m3h >= 0),
    max_flow_m3h REAL NOT NULL CHECK (max_flow_m3h >= min_flow_m3h),
    face_area_m2 REAL NOT NULL CHECK (face_area_m2 > 0),
    default_zeta REAL NOT NULL CHECK (default_zeta >= 0),
    noise_dba_nom REAL NOT NULL DEFAULT 28.0,
    manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_terminal_catalog_kind_diam
    ON terminal_catalog (kind, connection_diameter_mm);

CREATE TABLE IF NOT EXISTS fan_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_name TEXT NOT NULL,
    fan_type TEXT NOT NULL CHECK (fan_type IN ('duct_round', 'radial', 'roof')),
    connection_diameter_mm INTEGER NOT NULL CHECK (connection_diameter_mm > 0),
    min_flow_m3h REAL NOT NULL CHECK (min_flow_m3h >= 0),
    max_flow_m3h REAL NOT NULL CHECK (max_flow_m3h >= min_flow_m3h),
    nominal_flow_m3h REAL NOT NULL CHECK (nominal_flow_m3h >= 0),
    min_pressure_pa REAL NOT NULL CHECK (min_pressure_pa >= 0),
    max_pressure_pa REAL NOT NULL CHECK (max_pressure_pa >= min_pressure_pa),
    nominal_pressure_pa REAL NOT NULL CHECK (nominal_pressure_pa >= 0),
    power_w REAL NOT NULL CHECK (power_w >= 0),
    voltage_v INTEGER NOT NULL DEFAULT 230,
    noise_dba REAL NOT NULL DEFAULT 40.0,
    weight_kg REAL NOT NULL DEFAULT 1.0 CHECK (weight_kg >= 0),
    manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_fan_catalog_flow_pressure
    ON fan_catalog (min_flow_m3h, max_flow_m3h, max_pressure_pa);

CREATE TABLE IF NOT EXISTS silencer_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    model_name TEXT NOT NULL,
    connection_diameter_mm INTEGER NOT NULL CHECK (connection_diameter_mm > 0),
    length_mm INTEGER NOT NULL CHECK (length_mm > 0),
    default_zeta REAL NOT NULL CHECK (default_zeta >= 0),
    attenuation_db REAL NOT NULL DEFAULT 0.0 CHECK (attenuation_db >= 0),
    manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_silencer_catalog_diam_len
    ON silencer_catalog (connection_diameter_mm, length_mm);
"""


def _migrate_fitting_catalog_if_needed(conn: sqlite3.Connection) -> None:
    """Upgrade existing fitting_catalog CHECK constraint to include 15°/30°/60° elbows."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'fitting_catalog'"
    ).fetchone()
    if row is None or "elbow_15" in str(row[0] or ""):
        return
    conn.executescript(
        """
        PRAGMA foreign_keys = OFF;
        BEGIN;
        CREATE TABLE fitting_catalog_new (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            kind TEXT NOT NULL CHECK (
                kind IN ('elbow_90', 'elbow_60', 'elbow_45', 'elbow_30', 'elbow_15', 'tee', 'reducer')
            ),
            name TEXT NOT NULL,
            diameter_mm INTEGER NOT NULL CHECK (diameter_mm > 0),
            diameter2_mm INTEGER CHECK (diameter2_mm IS NULL OR diameter2_mm > 0),
            angle_deg REAL NOT NULL DEFAULT 90.0,
            radius_ratio REAL NOT NULL DEFAULT 1.0 CHECK (radius_ratio > 0),
            default_zeta REAL NOT NULL CHECK (default_zeta >= 0),
            manufacturer_id INTEGER REFERENCES manufacturers(id) ON DELETE SET NULL
        );
        INSERT INTO fitting_catalog_new
            (id, kind, name, diameter_mm, diameter2_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id)
        SELECT
            id, kind, name, diameter_mm, diameter2_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id
        FROM fitting_catalog;
        DROP TABLE fitting_catalog;
        ALTER TABLE fitting_catalog_new RENAME TO fitting_catalog;
        CREATE INDEX IF NOT EXISTS idx_fitting_catalog_kind_diam
            ON fitting_catalog (kind, diameter_mm);
        COMMIT;
        PRAGMA foreign_keys = ON;
        """
    )


def init_catalog_schema(conn: sqlite3.Connection) -> None:
    """Create catalog tables and record schema version if missing."""
    conn.executescript(CATALOG_DDL)
    _migrate_fitting_catalog_if_needed(conn)
    cur = conn.execute(
        "SELECT version FROM schema_version WHERE version = ?",
        (CATALOG_SCHEMA_VERSION,),
    )
    if cur.fetchone() is None:
        conn.execute(
            "INSERT INTO schema_version (version) VALUES (?)",
            (CATALOG_SCHEMA_VERSION,),
        )
    conn.commit()
