"""CRUD repositories for the equipment & standard parts catalog database."""
from __future__ import annotations

import sqlite3

from hvac_cad.db.connection import transaction
from hvac_cad.domain.catalog_models import (
    DuctCatalogItem,
    FanCatalogItem,
    FittingCatalogItem,
    Manufacturer,
    SilencerCatalogItem,
    TerminalCatalogItem,
)
from hvac_cad.domain.enums import FanType, FittingKind, TerminalKind


class CatalogRepository:
    """Repository providing CRUD & query operations on catalog.db."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    # --- Manufacturers ---
    def list_manufacturers(self) -> list[Manufacturer]:
        rows = self.conn.execute(
            "SELECT id, name, country, website FROM manufacturers ORDER BY name"
        ).fetchall()
        return [
            Manufacturer(
                id=r["id"],
                name=r["name"],
                country=r["country"],
                website=r["website"],
            )
            for r in rows
        ]

    def add_manufacturer(self, item: Manufacturer) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                "INSERT INTO manufacturers (name, country, website) VALUES (?, ?, ?)",
                (item.name.strip(), item.country.strip(), item.website.strip()),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def update_manufacturer(self, item: Manufacturer) -> None:
        if item.id is None:
            raise ValueError("Manufacturer id is required for update")
        with transaction(self.conn):
            self.conn.execute(
                "UPDATE manufacturers SET name = ?, country = ?, website = ? WHERE id = ?",
                (item.name.strip(), item.country.strip(), item.website.strip(), item.id),
            )

    def delete_manufacturer(self, manufacturer_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM manufacturers WHERE id = ?", (manufacturer_id,))

    # --- Ducts ---
    def list_ducts(self, diameter_mm: int | None = None) -> list[DuctCatalogItem]:
        sql = """
            SELECT d.*, COALESCE(m.name, '') AS manufacturer_name
            FROM duct_catalog d
            LEFT JOIN manufacturers m ON m.id = d.manufacturer_id
        """
        params: list[object] = []
        if diameter_mm is not None:
            sql += " WHERE d.diameter_mm = ?"
            params.append(diameter_mm)
        sql += " ORDER BY d.diameter_mm, d.id"
        rows = self.conn.execute(sql, params).fetchall()
        return [
            DuctCatalogItem(
                id=r["id"],
                diameter_mm=r["diameter_mm"],
                wall_thickness_mm=r["wall_thickness_mm"],
                roughness_mm=r["roughness_mm"],
                material=r["material"],
                standard=r["standard"],
                manufacturer_id=r["manufacturer_id"],
                manufacturer_name=r["manufacturer_name"],
            )
            for r in rows
        ]

    def add_duct(self, item: DuctCatalogItem) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO duct_catalog
                    (diameter_mm, wall_thickness_mm, roughness_mm, material, standard, manufacturer_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    item.diameter_mm,
                    item.wall_thickness_mm,
                    item.roughness_mm,
                    item.material,
                    item.standard,
                    item.manufacturer_id,
                ),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def update_duct(self, item: DuctCatalogItem) -> None:
        if item.id is None:
            raise ValueError("DuctCatalogItem id is required for update")
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE duct_catalog
                SET diameter_mm = ?, wall_thickness_mm = ?, roughness_mm = ?,
                    material = ?, standard = ?, manufacturer_id = ?
                WHERE id = ?
                """,
                (
                    item.diameter_mm,
                    item.wall_thickness_mm,
                    item.roughness_mm,
                    item.material,
                    item.standard,
                    item.manufacturer_id,
                    item.id,
                ),
            )

    def delete_duct(self, duct_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM duct_catalog WHERE id = ?", (duct_id,))

    # --- Fittings ---
    def list_fittings(
        self,
        kind: FittingKind | None = None,
        diameter_mm: int | None = None,
    ) -> list[FittingCatalogItem]:
        sql = """
            SELECT f.*, COALESCE(m.name, '') AS manufacturer_name
            FROM fitting_catalog f
            LEFT JOIN manufacturers m ON m.id = f.manufacturer_id
        """
        clauses: list[str] = []
        params: list[object] = []
        if kind is not None:
            clauses.append("f.kind = ?")
            params.append(kind.value)
        if diameter_mm is not None:
            clauses.append("f.diameter_mm = ?")
            params.append(diameter_mm)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY f.kind, f.diameter_mm, f.diameter2_mm"
        rows = self.conn.execute(sql, params).fetchall()
        return [
            FittingCatalogItem(
                id=r["id"],
                kind=FittingKind(r["kind"]),
                name=r["name"],
                diameter_mm=r["diameter_mm"],
                diameter2_mm=r["diameter2_mm"],
                angle_deg=r["angle_deg"],
                radius_ratio=r["radius_ratio"],
                default_zeta=r["default_zeta"],
                manufacturer_id=r["manufacturer_id"],
                manufacturer_name=r["manufacturer_name"],
            )
            for r in rows
        ]

    def find_reducer(self, d1_mm: int, d2_mm: int) -> FittingCatalogItem | None:
        """Find a concentric reducer matching two diameters regardless of order."""
        big, small = max(d1_mm, d2_mm), min(d1_mm, d2_mm)
        row = self.conn.execute(
            """
            SELECT f.*, COALESCE(m.name, '') AS manufacturer_name
            FROM fitting_catalog f
            LEFT JOIN manufacturers m ON m.id = f.manufacturer_id
            WHERE f.kind = 'reducer' AND f.diameter_mm = ? AND f.diameter2_mm = ?
            LIMIT 1
            """,
            (big, small),
        ).fetchone()
        if row is None:
            return None
        return FittingCatalogItem(
            id=row["id"],
            kind=FittingKind(row["kind"]),
            name=row["name"],
            diameter_mm=row["diameter_mm"],
            diameter2_mm=row["diameter2_mm"],
            angle_deg=row["angle_deg"],
            radius_ratio=row["radius_ratio"],
            default_zeta=row["default_zeta"],
            manufacturer_id=row["manufacturer_id"],
            manufacturer_name=row["manufacturer_name"],
        )

    def add_fitting(self, item: FittingCatalogItem) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO fitting_catalog
                    (kind, name, diameter_mm, diameter2_mm, angle_deg, radius_ratio, default_zeta, manufacturer_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.kind.value,
                    item.name,
                    item.diameter_mm,
                    item.diameter2_mm,
                    item.angle_deg,
                    item.radius_ratio,
                    item.default_zeta,
                    item.manufacturer_id,
                ),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def delete_fitting(self, fitting_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM fitting_catalog WHERE id = ?", (fitting_id,))

    # --- Terminals ---
    def list_terminals(self, kind: TerminalKind | None = None) -> list[TerminalCatalogItem]:
        sql = """
            SELECT t.*, COALESCE(m.name, '') AS manufacturer_name
            FROM terminal_catalog t
            LEFT JOIN manufacturers m ON m.id = t.manufacturer_id
        """
        params: list[object] = []
        if kind is not None:
            sql += " WHERE t.kind = ?"
            params.append(kind.value)
        sql += " ORDER BY t.kind, t.connection_diameter_mm, t.model_name"
        rows = self.conn.execute(sql, params).fetchall()
        return [
            TerminalCatalogItem(
                id=r["id"],
                kind=TerminalKind(r["kind"]),
                model_name=r["model_name"],
                mounting_type=r["mounting_type"],
                connection_diameter_mm=r["connection_diameter_mm"],
                min_flow_m3h=r["min_flow_m3h"],
                max_flow_m3h=r["max_flow_m3h"],
                face_area_m2=r["face_area_m2"],
                default_zeta=r["default_zeta"],
                noise_dba_nom=r["noise_dba_nom"],
                manufacturer_id=r["manufacturer_id"],
                manufacturer_name=r["manufacturer_name"],
            )
            for r in rows
        ]

    def get_terminal(self, terminal_id: int) -> TerminalCatalogItem | None:
        row = self.conn.execute(
            """
            SELECT t.*, COALESCE(m.name, '') AS manufacturer_name
            FROM terminal_catalog t
            LEFT JOIN manufacturers m ON m.id = t.manufacturer_id
            WHERE t.id = ?
            """,
            (terminal_id,),
        ).fetchone()
        if row is None:
            return None
        return TerminalCatalogItem(
            id=row["id"],
            kind=TerminalKind(row["kind"]),
            model_name=row["model_name"],
            mounting_type=row["mounting_type"],
            connection_diameter_mm=row["connection_diameter_mm"],
            min_flow_m3h=row["min_flow_m3h"],
            max_flow_m3h=row["max_flow_m3h"],
            face_area_m2=row["face_area_m2"],
            default_zeta=row["default_zeta"],
            noise_dba_nom=row["noise_dba_nom"],
            manufacturer_id=row["manufacturer_id"],
            manufacturer_name=row["manufacturer_name"],
        )

    def add_terminal(self, item: TerminalCatalogItem) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO terminal_catalog
                    (kind, model_name, mounting_type, connection_diameter_mm, min_flow_m3h,
                     max_flow_m3h, face_area_m2, default_zeta, noise_dba_nom, manufacturer_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.kind.value,
                    item.model_name,
                    item.mounting_type,
                    item.connection_diameter_mm,
                    item.min_flow_m3h,
                    item.max_flow_m3h,
                    item.face_area_m2,
                    item.default_zeta,
                    item.noise_dba_nom,
                    item.manufacturer_id,
                ),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def update_terminal(self, item: TerminalCatalogItem) -> None:
        if item.id is None:
            raise ValueError("TerminalCatalogItem id is required for update")
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE terminal_catalog
                SET kind = ?, model_name = ?, mounting_type = ?, connection_diameter_mm = ?,
                    min_flow_m3h = ?, max_flow_m3h = ?, face_area_m2 = ?, default_zeta = ?,
                    noise_dba_nom = ?, manufacturer_id = ?
                WHERE id = ?
                """,
                (
                    item.kind.value,
                    item.model_name,
                    item.mounting_type,
                    item.connection_diameter_mm,
                    item.min_flow_m3h,
                    item.max_flow_m3h,
                    item.face_area_m2,
                    item.default_zeta,
                    item.noise_dba_nom,
                    item.manufacturer_id,
                    item.id,
                ),
            )

    def delete_terminal(self, terminal_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM terminal_catalog WHERE id = ?", (terminal_id,))

    # --- Fans ---
    def list_fans(self, fan_type: FanType | None = None) -> list[FanCatalogItem]:
        sql = """
            SELECT f.*, COALESCE(m.name, '') AS manufacturer_name
            FROM fan_catalog f
            LEFT JOIN manufacturers m ON m.id = f.manufacturer_id
        """
        params: list[object] = []
        if fan_type is not None:
            sql += " WHERE f.fan_type = ?"
            params.append(fan_type.value)
        sql += " ORDER BY f.nominal_flow_m3h, f.nominal_pressure_pa"
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_fan(r) for r in rows]

    def get_fan(self, fan_id: int) -> FanCatalogItem | None:
        row = self.conn.execute(
            """
            SELECT f.*, COALESCE(m.name, '') AS manufacturer_name
            FROM fan_catalog f
            LEFT JOIN manufacturers m ON m.id = f.manufacturer_id
            WHERE f.id = ?
            """,
            (fan_id,),
        ).fetchone()
        return self._row_to_fan(row) if row is not None else None

    def find_fans_for_duty(
        self,
        required_flow_m3h: float,
        required_pressure_pa: float,
    ) -> list[FanCatalogItem]:
        """Return fans whose operating envelope covers (flow, pressure)."""
        rows = self.conn.execute(
            """
            SELECT f.*, COALESCE(m.name, '') AS manufacturer_name
            FROM fan_catalog f
            LEFT JOIN manufacturers m ON m.id = f.manufacturer_id
            WHERE f.min_flow_m3h <= ? AND f.max_flow_m3h >= ?
              AND f.max_pressure_pa >= ?
            ORDER BY f.nominal_flow_m3h, f.power_w
            """,
            (required_flow_m3h, required_flow_m3h, required_pressure_pa),
        ).fetchall()
        return [self._row_to_fan(r) for r in rows]

    def add_fan(self, item: FanCatalogItem) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO fan_catalog
                    (model_name, fan_type, connection_diameter_mm, min_flow_m3h, max_flow_m3h,
                     nominal_flow_m3h, min_pressure_pa, max_pressure_pa, nominal_pressure_pa,
                     power_w, voltage_v, noise_dba, weight_kg, manufacturer_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item.model_name,
                    item.fan_type.value,
                    item.connection_diameter_mm,
                    item.min_flow_m3h,
                    item.max_flow_m3h,
                    item.nominal_flow_m3h,
                    item.min_pressure_pa,
                    item.max_pressure_pa,
                    item.nominal_pressure_pa,
                    item.power_w,
                    item.voltage_v,
                    item.noise_dba,
                    item.weight_kg,
                    item.manufacturer_id,
                ),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def update_fan(self, item: FanCatalogItem) -> None:
        if item.id is None:
            raise ValueError("FanCatalogItem id is required for update")
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE fan_catalog
                SET model_name = ?, fan_type = ?, connection_diameter_mm = ?,
                    min_flow_m3h = ?, max_flow_m3h = ?, nominal_flow_m3h = ?,
                    min_pressure_pa = ?, max_pressure_pa = ?, nominal_pressure_pa = ?,
                    power_w = ?, voltage_v = ?, noise_dba = ?, weight_kg = ?, manufacturer_id = ?
                WHERE id = ?
                """,
                (
                    item.model_name,
                    item.fan_type.value,
                    item.connection_diameter_mm,
                    item.min_flow_m3h,
                    item.max_flow_m3h,
                    item.nominal_flow_m3h,
                    item.min_pressure_pa,
                    item.max_pressure_pa,
                    item.nominal_pressure_pa,
                    item.power_w,
                    item.voltage_v,
                    item.noise_dba,
                    item.weight_kg,
                    item.manufacturer_id,
                    item.id,
                ),
            )

    def delete_fan(self, fan_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM fan_catalog WHERE id = ?", (fan_id,))

    @staticmethod
    def _row_to_fan(r: sqlite3.Row) -> FanCatalogItem:
        return FanCatalogItem(
            id=r["id"],
            model_name=r["model_name"],
            fan_type=FanType(r["fan_type"]),
            connection_diameter_mm=r["connection_diameter_mm"],
            min_flow_m3h=r["min_flow_m3h"],
            max_flow_m3h=r["max_flow_m3h"],
            nominal_flow_m3h=r["nominal_flow_m3h"],
            min_pressure_pa=r["min_pressure_pa"],
            max_pressure_pa=r["max_pressure_pa"],
            nominal_pressure_pa=r["nominal_pressure_pa"],
            power_w=r["power_w"],
            voltage_v=r["voltage_v"],
            noise_dba=r["noise_dba"],
            weight_kg=r["weight_kg"],
            manufacturer_id=r["manufacturer_id"],
            manufacturer_name=r["manufacturer_name"],
        )

    # --- Silencers ---
    def list_silencers(self, diameter_mm: int | None = None) -> list[SilencerCatalogItem]:
        sql = """
            SELECT s.*, COALESCE(m.name, '') AS manufacturer_name
            FROM silencer_catalog s
            LEFT JOIN manufacturers m ON m.id = s.manufacturer_id
        """
        params: list[object] = []
        if diameter_mm is not None:
            sql += " WHERE s.connection_diameter_mm = ?"
            params.append(diameter_mm)
        sql += " ORDER BY s.connection_diameter_mm, s.length_mm, s.id"
        rows = self.conn.execute(sql, params).fetchall()
        return [self._row_to_silencer(r) for r in rows]

    def get_silencer(self, silencer_id: int) -> SilencerCatalogItem | None:
        row = self.conn.execute(
            """
            SELECT s.*, COALESCE(m.name, '') AS manufacturer_name
            FROM silencer_catalog s
            LEFT JOIN manufacturers m ON m.id = s.manufacturer_id
            WHERE s.id = ?
            """,
            (silencer_id,),
        ).fetchone()
        return self._row_to_silencer(row) if row is not None else None

    def add_silencer(self, item: SilencerCatalogItem) -> int:
        with transaction(self.conn):
            cur = self.conn.execute(
                """
                INSERT INTO silencer_catalog
                    (model_name, connection_diameter_mm, length_mm, default_zeta,
                     attenuation_db, manufacturer_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    item.model_name,
                    item.connection_diameter_mm,
                    item.length_mm,
                    item.default_zeta,
                    item.attenuation_db,
                    item.manufacturer_id,
                ),
            )
            item.id = int(cur.lastrowid)
            return item.id

    def update_silencer(self, item: SilencerCatalogItem) -> None:
        if item.id is None:
            raise ValueError("SilencerCatalogItem id is required for update")
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE silencer_catalog
                SET model_name = ?, connection_diameter_mm = ?, length_mm = ?,
                    default_zeta = ?, attenuation_db = ?, manufacturer_id = ?
                WHERE id = ?
                """,
                (
                    item.model_name,
                    item.connection_diameter_mm,
                    item.length_mm,
                    item.default_zeta,
                    item.attenuation_db,
                    item.manufacturer_id,
                    item.id,
                ),
            )

    def delete_silencer(self, silencer_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM silencer_catalog WHERE id = ?", (silencer_id,))

    @staticmethod
    def _row_to_silencer(r: sqlite3.Row) -> SilencerCatalogItem:
        return SilencerCatalogItem(
            id=r["id"],
            model_name=r["model_name"],
            connection_diameter_mm=r["connection_diameter_mm"],
            length_mm=r["length_mm"],
            default_zeta=r["default_zeta"],
            attenuation_db=r["attenuation_db"],
            manufacturer_id=r["manufacturer_id"],
            manufacturer_name=r["manufacturer_name"],
        )
