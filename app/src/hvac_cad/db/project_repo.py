"""CRUD repository for portable project files (*.hvac.sqlite)."""
from __future__ import annotations
import sqlite3
from hvac_cad.db.connection import transaction
from hvac_cad.domain.enums import (
    AirCalcMethod,
    DischargeCapType,
    DuctRenderMode,
    DuctShape,
    HeaterType,
    NodeType,
    ReducerFlatSide,
    ReducerType,
    RoomType,
    SheetFormat,
    SystemType,
    UnitPort,
)
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    ProjectMeta,
    Room,
    UnderlayPlan,
    VentSystem,
)
# Список колонок узла и участка в одном месте: SQL строится из него,
# поэтому число колонок и значений всегда совпадает.
_NODE_COLUMNS: tuple[str, ...] = (
    "system_id",
    "node_type",
    "x_mm",
    "y_mm",
    "elevation_mm",
    "rotation_deg",
    "room_id",
    "fitting_catalog_id",
    "terminal_catalog_id",
    "fan_catalog_id",
    "silencer_catalog_id",
    "flow_m3h",
    "zeta_override",
    "label",
    "width_mm",
    "height_mm",
    "unit_loss_pa",
    "recovery_eff_pct",
    "heater_enabled",
    "heater_type",
    "heater_power_kw",
    "heater_loss_pa",
    "exhaust_system_id",
    "reducer_type",
    "reducer_flat_side",
    "damper_angle_deg",
    "end_elbow_90",
    "inlet_shape",
    "inlet_diameter_mm",
    "inlet_width_mm",
    "inlet_height_mm",
    "outlet_shape",
    "outlet_diameter_mm",
    "outlet_width_mm",
    "outlet_height_mm",
    "vertical_rise_mm",
    "stack_diameter_mm",
    "discharge_cap",
    "flex_inlet",
    "flex_outlet",
)
_NODE_INSERT_SQL = (
    "INSERT INTO network_nodes ("
    + ", ".join(_NODE_COLUMNS)
    + ") VALUES ("
    + ", ".join("?" for _ in _NODE_COLUMNS)
    + ")"
)
_NODE_UPDATE_SQL = (
    "UPDATE network_nodes SET "
    + ", ".join(f"{c} = ?" for c in _NODE_COLUMNS)
    + " WHERE id = ?"
)
_SEGMENT_COLUMNS: tuple[str, ...] = (
    "system_id",
    "start_node_id",
    "end_node_id",
    "duct_catalog_id",
    "diameter_mm",
    "length_mm",
    "roughness_mm",
    "flow_m3h",
    "zeta_extra",
    "start_port",
    "end_port",
    "duct_shape",
    "rect_width_mm",
    "rect_height_mm",
)
_SEGMENT_INSERT_SQL = (
    "INSERT INTO duct_segments ("
    + ", ".join(_SEGMENT_COLUMNS)
    + ") VALUES ("
    + ", ".join("?" for _ in _SEGMENT_COLUMNS)
    + ")"
)
_SEGMENT_UPDATE_SQL = (
    "UPDATE duct_segments SET "
    + ", ".join(f"{c} = ?" for c in _SEGMENT_COLUMNS)
    + " WHERE id = ?"
)
def _enum_value(value):
    """Значение перечисления для записи в базу (допускает и обычную строку, и None)."""
    return getattr(value, "value", value)
def _node_values(node: NetworkNode) -> tuple:
    return (
        node.system_id,
        _enum_value(node.node_type),
        node.x_mm,
        node.y_mm,
        node.elevation_mm,
        node.rotation_deg,
        node.room_id,
        node.fitting_catalog_id,
        node.terminal_catalog_id,
        node.fan_catalog_id,
        node.silencer_catalog_id,
        node.flow_m3h,
        node.zeta_override,
        node.label,
        node.width_mm,
        node.height_mm,
        node.unit_loss_pa,
        node.recovery_eff_pct,
        1 if node.heater_enabled else 0,
        _enum_value(node.heater_type),
        node.heater_power_kw,
        node.heater_loss_pa,
        node.exhaust_system_id,
        _enum_value(node.reducer_type),
        _enum_value(node.reducer_flat_side),
        node.damper_angle_deg,
        1 if node.end_elbow_90 else 0,
        _enum_value(node.inlet_shape),
        max(50, int(node.inlet_diameter_mm)),
        max(0, int(node.inlet_width_mm)),
        max(0, int(node.inlet_height_mm)),
        _enum_value(node.outlet_shape),
        max(50, int(node.outlet_diameter_mm)),
        max(0, int(node.outlet_width_mm)),
        max(0, int(node.outlet_height_mm)),
        max(0.0, float(node.vertical_rise_mm)),
        max(50, int(node.stack_diameter_mm)),
        _enum_value(node.discharge_cap),
        1 if node.flex_inlet else 0,
        1 if node.flex_outlet else 0,
    )
def _segment_values(seg: DuctSegment) -> tuple:
    is_rect = seg.is_rect
    eff_diam = int(max(50, round(seg.hydraulic_diameter_mm))) if is_rect else int(seg.diameter_mm)
    return (
        seg.system_id,
        seg.start_node_id,
        seg.end_node_id,
        seg.duct_catalog_id,
        eff_diam,
        seg.length_mm,
        seg.roughness_mm,
        seg.flow_m3h,
        seg.zeta_extra,
        _enum_value(seg.start_port),
        _enum_value(seg.end_port),
        DuctShape.RECT.value if is_rect else DuctShape.ROUND.value,
        int(seg.rect_width_mm) if is_rect else 0,
        int(seg.rect_height_mm) if is_rect else 0,
    )
class ProjectRepository:
    """Repository for reading and writing project entities in *.hvac.sqlite."""
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
    # --- Meta ---
    def get_meta(self) -> ProjectMeta:
        r = self.conn.execute("SELECT * FROM project_meta WHERE id = 1").fetchone()
        if r is None:
            return ProjectMeta()
        rkeys = r.keys()
        return ProjectMeta(
            id=r["id"],
            project_code=r["project_code"],
            project_name=r["project_name"],
            object_address=r["object_address"],
            stage=r["stage"],
            organization=r["organization"],
            designer=r["designer"],
            checker=r["checker"],
            sheet_format=SheetFormat(r["sheet_format"]),
            sheet_scale_text=r["sheet_scale_text"],
            duct_render_mode=DuctRenderMode(r["duct_render_mode"]),
            allow_table_overflow_sheet=bool(r["allow_table_overflow_sheet"]),
            outdoor_winter_temp_c=float(r["outdoor_winter_temp_c"]) if "outdoor_winter_temp_c" in rkeys else -26.0,
            indoor_temp_c=float(r["indoor_temp_c"]) if "indoor_temp_c" in rkeys else 20.0,
            supply_target_temp_c=float(r["supply_target_temp_c"]) if "supply_target_temp_c" in rkeys else 20.0,
        )
    def save_meta(self, meta: ProjectMeta) -> None:
        with transaction(self.conn):
            self.conn.execute(
                """
                UPDATE project_meta
                SET project_code = ?, project_name = ?, object_address = ?, stage = ?,
                    organization = ?, designer = ?, checker = ?, sheet_format = ?,
                    sheet_scale_text = ?, duct_render_mode = ?, allow_table_overflow_sheet = ?,
                    outdoor_winter_temp_c = ?, indoor_temp_c = ?, supply_target_temp_c = ?
                WHERE id = 1
                """,
                (
                    meta.project_code,
                    meta.project_name,
                    meta.object_address,
                    meta.stage,
                    meta.organization,
                    meta.designer,
                    meta.checker,
                    getattr(meta.sheet_format, "value", meta.sheet_format),
                    meta.sheet_scale_text,
                    meta.duct_render_mode.value,
                    1 if meta.allow_table_overflow_sheet else 0,
                    float(meta.outdoor_winter_temp_c),
                    float(meta.indoor_temp_c),
                    float(meta.supply_target_temp_c),
                ),
            )
    # --- Underlay plans ---
    def list_underlays(self) -> list[UnderlayPlan]:
        rows = self.conn.execute("SELECT * FROM underlay_plans ORDER BY id").fetchall()
        out: list[UnderlayPlan] = []
        for r in rows:
            rkeys = r.keys()
            raw_blob = r["image_blob"] if "image_blob" in rkeys else None
            out.append(
                UnderlayPlan(
                    id=r["id"],
                    name=r["name"],
                    image_path=r["image_path"],
                    image_width_px=r["image_width_px"],
                    image_height_px=r["image_height_px"],
                    calib_p1_x_px=r["calib_p1_x_px"],
                    calib_p1_y_px=r["calib_p1_y_px"],
                    calib_p2_x_px=r["calib_p2_x_px"],
                    calib_p2_y_px=r["calib_p2_y_px"],
                    calib_real_dist_mm=r["calib_real_dist_mm"],
                    mm_per_px=r["mm_per_px"],
                    image_blob=bytes(raw_blob) if raw_blob is not None else None,
                    pdf_page=int(r["pdf_page"]) if "pdf_page" in rkeys else 1,
                )
            )
        return out
    def save_underlay(self, plan: UnderlayPlan) -> int:
        with transaction(self.conn):
            if plan.id is None:
                cur = self.conn.execute(
                    """
                    INSERT INTO underlay_plans
                        (name, image_path, image_width_px, image_height_px,
                         calib_p1_x_px, calib_p1_y_px, calib_p2_x_px, calib_p2_y_px,
                         calib_real_dist_mm, mm_per_px, image_blob, pdf_page)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        plan.name,
                        plan.image_path,
                        plan.image_width_px,
                        plan.image_height_px,
                        plan.calib_p1_x_px,
                        plan.calib_p1_y_px,
                        plan.calib_p2_x_px,
                        plan.calib_p2_y_px,
                        plan.calib_real_dist_mm,
                        plan.mm_per_px,
                        plan.image_blob,
                        int(plan.pdf_page),
                    ),
                )
                plan.id = int(cur.lastrowid)
            else:
                self.conn.execute(
                    """
                    UPDATE underlay_plans
                    SET name = ?, image_path = ?, image_width_px = ?, image_height_px = ?,
                        calib_p1_x_px = ?, calib_p1_y_px = ?, calib_p2_x_px = ?, calib_p2_y_px = ?,
                        calib_real_dist_mm = ?, mm_per_px = ?, image_blob = ?, pdf_page = ?
                    WHERE id = ?
                    """,
                    (
                        plan.name,
                        plan.image_path,
                        plan.image_width_px,
                        plan.image_height_px,
                        plan.calib_p1_x_px,
                        plan.calib_p1_y_px,
                        plan.calib_p2_x_px,
                        plan.calib_p2_y_px,
                        plan.calib_real_dist_mm,
                        plan.mm_per_px,
                        plan.image_blob,
                        int(plan.pdf_page),
                        plan.id,
                    ),
                )
        return plan.id
    # --- Rooms ---
    def list_rooms(self) -> list[Room]:
        rows = self.conn.execute("SELECT * FROM rooms ORDER BY number, id").fetchall()
        return [self._row_to_room(r) for r in rows]
    def save_room(self, room: Room) -> int:
        with transaction(self.conn):
            if room.id is None:
                cur = self.conn.execute(
                    """
                    INSERT INTO rooms
                        (number, name, room_type, area_m2, height_m, occupants_count, norm_flow_per_person_m3h,
                         supply_rate_1h, exhaust_rate_1h, calc_method, manual_supply_m3h,
                         manual_exhaust_m3h, calc_supply_m3h, calc_exhaust_m3h, polygon_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        room.number,
                        room.name,
                        _enum_value(room.room_type),
                        room.area_m2,
                        room.height_m,
                        room.occupants_count,
                        room.norm_flow_per_person_m3h,
                        room.supply_rate_1h,
                        room.exhaust_rate_1h,
                        room.calc_method.value,
                        room.manual_supply_m3h,
                        room.manual_exhaust_m3h,
                        room.calc_supply_m3h,
                        room.calc_exhaust_m3h,
                        room.polygon_json,
                    ),
                )
                room.id = int(cur.lastrowid)
            else:
                self.conn.execute(
                    """
                    UPDATE rooms
                    SET number = ?, name = ?, room_type = ?, area_m2 = ?, height_m = ?, occupants_count = ?,
                        norm_flow_per_person_m3h = ?, supply_rate_1h = ?, exhaust_rate_1h = ?,
                        calc_method = ?, manual_supply_m3h = ?, manual_exhaust_m3h = ?,
                        calc_supply_m3h = ?, calc_exhaust_m3h = ?, polygon_json = ?
                    WHERE id = ?
                    """,
                    (
                        room.number,
                        room.name,
                        _enum_value(room.room_type),
                        room.area_m2,
                        room.height_m,
                        room.occupants_count,
                        room.norm_flow_per_person_m3h,
                        room.supply_rate_1h,
                        room.exhaust_rate_1h,
                        room.calc_method.value,
                        room.manual_supply_m3h,
                        room.manual_exhaust_m3h,
                        room.calc_supply_m3h,
                        room.calc_exhaust_m3h,
                        room.polygon_json,
                        room.id,
                    ),
                )
        return room.id
    def delete_room(self, room_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM rooms WHERE id = ?", (room_id,))
    # --- Ventilation Systems ---
    def list_systems(self) -> list[VentSystem]:
        rows = self.conn.execute("SELECT * FROM vent_systems ORDER BY id").fetchall()
        return [
            VentSystem(
                id=r["id"],
                code=r["code"],
                name=r["name"],
                system_type=SystemType(r["system_type"]),
                color_hex=r["color_hex"],
                fan_catalog_id=r["fan_catalog_id"],
                fan_reserve_flow_pct=r["fan_reserve_flow_pct"],
                fan_reserve_pressure_pct=r["fan_reserve_pressure_pct"],
            )
            for r in rows
        ]
    def save_system(self, system: VentSystem) -> int:
        with transaction(self.conn):
            if system.id is None:
                cur = self.conn.execute(
                    """
                    INSERT INTO vent_systems
                        (code, name, system_type, color_hex, fan_catalog_id,
                         fan_reserve_flow_pct, fan_reserve_pressure_pct)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        system.code,
                        system.name,
                        system.system_type.value,
                        system.color_hex,
                        system.fan_catalog_id,
                        system.fan_reserve_flow_pct,
                        system.fan_reserve_pressure_pct,
                    ),
                )
                system.id = int(cur.lastrowid)
            else:
                self.conn.execute(
                    """
                    UPDATE vent_systems
                    SET code = ?, name = ?, system_type = ?, color_hex = ?,
                        fan_catalog_id = ?, fan_reserve_flow_pct = ?, fan_reserve_pressure_pct = ?
                    WHERE id = ?
                    """,
                    (
                        system.code,
                        system.name,
                        system.system_type.value,
                        system.color_hex,
                        system.fan_catalog_id,
                        system.fan_reserve_flow_pct,
                        system.fan_reserve_pressure_pct,
                        system.id,
                    ),
                )
        return system.id
    def delete_system(self, system_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM vent_systems WHERE id = ?", (system_id,))
    # --- Network Nodes ---
    def list_nodes(self, system_id: int | None = None) -> list[NetworkNode]:
        """Узлы проекта; для системы — её узлы и узлы, где она указана второй (ПВУ)."""
        if system_id is None:
            rows = self.conn.execute("SELECT * FROM network_nodes ORDER BY id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM network_nodes "
                "WHERE system_id = ? OR exhaust_system_id = ? ORDER BY id",
                (system_id, system_id),
            ).fetchall()
        return [self._row_to_node(r) for r in rows]
    def save_node(self, node: NetworkNode) -> int:
        with transaction(self.conn):
            if node.id is None:
                cur = self.conn.execute(_NODE_INSERT_SQL, _node_values(node))
                node.id = int(cur.lastrowid)
            else:
                self.conn.execute(_NODE_UPDATE_SQL, _node_values(node) + (node.id,))
        return node.id
    def delete_node(self, node_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM network_nodes WHERE id = ?", (node_id,))
    # --- Duct Segments ---
    def list_segments(self, system_id: int | None = None) -> list[DuctSegment]:
        if system_id is None:
            rows = self.conn.execute("SELECT * FROM duct_segments ORDER BY id").fetchall()
        else:
            rows = self.conn.execute(
                "SELECT * FROM duct_segments WHERE system_id = ? ORDER BY id",
                (system_id,),
            ).fetchall()
        return [self._row_to_segment(r) for r in rows]
    def save_segment(self, seg: DuctSegment) -> int:
        with transaction(self.conn):
            if seg.id is None:
                cur = self.conn.execute(_SEGMENT_INSERT_SQL, _segment_values(seg))
                seg.id = int(cur.lastrowid)
            else:
                self.conn.execute(_SEGMENT_UPDATE_SQL, _segment_values(seg) + (seg.id,))
        return seg.id
    def delete_segment(self, segment_id: int) -> None:
        with transaction(self.conn):
            self.conn.execute("DELETE FROM duct_segments WHERE id = ?", (segment_id,))
    # --- Full project load ---
    def load_project(self) -> ProjectData:
        return ProjectData(
            meta=self.get_meta(),
            underlays=self.list_underlays(),
            rooms=self.list_rooms(),
            systems=self.list_systems(),
            nodes=self.list_nodes(),
            segments=self.list_segments(),
        )
    @staticmethod
    def _row_to_room(r: sqlite3.Row) -> Room:
        raw_type = r["room_type"] if "room_type" in r.keys() else RoomType.CUSTOM.value
        try:
            room_type = RoomType(raw_type)
        except ValueError:
            room_type = RoomType.CUSTOM
        return Room(
            id=r["id"],
            number=r["number"],
            name=r["name"],
            room_type=room_type,
            area_m2=r["area_m2"],
            height_m=r["height_m"],
            occupants_count=r["occupants_count"],
            norm_flow_per_person_m3h=r["norm_flow_per_person_m3h"],
            supply_rate_1h=r["supply_rate_1h"],
            exhaust_rate_1h=r["exhaust_rate_1h"],
            calc_method=AirCalcMethod(r["calc_method"]),
            manual_supply_m3h=r["manual_supply_m3h"],
            manual_exhaust_m3h=r["manual_exhaust_m3h"],
            calc_supply_m3h=r["calc_supply_m3h"],
            calc_exhaust_m3h=r["calc_exhaust_m3h"],
            polygon_json=r["polygon_json"],
        )
    @staticmethod
    def _row_to_node(r: sqlite3.Row) -> NetworkNode:
        rkeys = r.keys()
        raw_in_shape = r["inlet_shape"] if "inlet_shape" in rkeys else "round"
        raw_out_shape = r["outlet_shape"] if "outlet_shape" in rkeys else "rect"
        raw_cap = r["discharge_cap"] if "discharge_cap" in rkeys else "umbrella"
        try:
            in_shape = DuctShape(str(raw_in_shape))
        except ValueError:
            in_shape = DuctShape.ROUND
        try:
            out_shape = DuctShape(str(raw_out_shape))
        except ValueError:
            out_shape = DuctShape.RECT
        try:
            cap = DischargeCapType(str(raw_cap))
        except ValueError:
            cap = DischargeCapType.CAP_UMBRELLA
        return NetworkNode(
            id=r["id"],
            system_id=r["system_id"],
            node_type=NodeType(r["node_type"]),
            x_mm=r["x_mm"],
            y_mm=r["y_mm"],
            elevation_mm=r["elevation_mm"],
            rotation_deg=r["rotation_deg"],
            room_id=r["room_id"],
            fitting_catalog_id=r["fitting_catalog_id"],
            terminal_catalog_id=r["terminal_catalog_id"],
            fan_catalog_id=r["fan_catalog_id"],
            flow_m3h=r["flow_m3h"],
            zeta_override=r["zeta_override"],
            label=r["label"],
            silencer_catalog_id=r["silencer_catalog_id"],
            width_mm=r["width_mm"],
            height_mm=r["height_mm"],
            unit_loss_pa=r["unit_loss_pa"],
            recovery_eff_pct=r["recovery_eff_pct"],
            heater_enabled=bool(r["heater_enabled"]),
            heater_type=HeaterType(r["heater_type"]),
            heater_power_kw=r["heater_power_kw"],
            heater_loss_pa=r["heater_loss_pa"],
            exhaust_system_id=r["exhaust_system_id"],
            reducer_type=ReducerType(r["reducer_type"]),
            reducer_flat_side=ReducerFlatSide(r["reducer_flat_side"]),
            damper_angle_deg=r["damper_angle_deg"],
            end_elbow_90=bool(r["end_elbow_90"]) if "end_elbow_90" in rkeys else True,
            inlet_shape=in_shape,
            inlet_diameter_mm=int(r["inlet_diameter_mm"]) if "inlet_diameter_mm" in rkeys else 250,
            inlet_width_mm=int(r["inlet_width_mm"]) if "inlet_width_mm" in rkeys else 250,
            inlet_height_mm=int(r["inlet_height_mm"]) if "inlet_height_mm" in rkeys else 180,
            outlet_shape=out_shape,
            outlet_diameter_mm=int(r["outlet_diameter_mm"]) if "outlet_diameter_mm" in rkeys else 250,
            outlet_width_mm=int(r["outlet_width_mm"]) if "outlet_width_mm" in rkeys else 250,
            outlet_height_mm=int(r["outlet_height_mm"]) if "outlet_height_mm" in rkeys else 180,
            vertical_rise_mm=float(r["vertical_rise_mm"]) if "vertical_rise_mm" in rkeys else 3000.0,
            stack_diameter_mm=int(r["stack_diameter_mm"]) if "stack_diameter_mm" in rkeys else 250,
            discharge_cap=cap,
            flex_inlet=bool(r["flex_inlet"]) if "flex_inlet" in rkeys else True,
            flex_outlet=bool(r["flex_outlet"]) if "flex_outlet" in rkeys else True,
        )
    @staticmethod
    def _row_to_segment(r: sqlite3.Row) -> DuctSegment:
        start_port = r["start_port"]
        end_port = r["end_port"]
        rkeys = r.keys()
        raw_shape = r["duct_shape"] if "duct_shape" in rkeys else "round"
        try:
            shape = DuctShape(str(raw_shape))
        except ValueError:
            shape = DuctShape.ROUND
        rw = int(r["rect_width_mm"]) if "rect_width_mm" in rkeys else 0
        rh = int(r["rect_height_mm"]) if "rect_height_mm" in rkeys else 0
        return DuctSegment(
            id=r["id"],
            system_id=r["system_id"],
            start_node_id=r["start_node_id"],
            end_node_id=r["end_node_id"],
            duct_catalog_id=r["duct_catalog_id"],
            diameter_mm=r["diameter_mm"],
            length_mm=r["length_mm"],
            roughness_mm=r["roughness_mm"],
            flow_m3h=r["flow_m3h"],
            zeta_extra=r["zeta_extra"],
            start_port=UnitPort(start_port) if start_port else None,
            end_port=UnitPort(end_port) if end_port else None,
            duct_shape=shape,
            rect_width_mm=rw,
            rect_height_mm=rh,
        )
