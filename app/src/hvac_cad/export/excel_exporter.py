"""Excel (.xlsx) specification and engineering calculation report exporter (OpenPyXL)."""
from __future__ import annotations

from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from hvac_cad.calc import calculate_network_aerodynamics, calculate_project_room_coverage
from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.domain.project_models import ProjectData
from hvac_cad.export.specification import build_equipment_specification


def export_project_to_excel(
    project: ProjectData,
    output_xlsx_path: str | Path,
    catalog_repo: CatalogRepository | None = None,
) -> Path:
    """Export room air balance, GOST equipment specification, and aerodynamics to .xlsx."""
    out_path = Path(output_xlsx_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook()
    header_fill = PatternFill(start_color="DCE6F1", end_color="DCE6F1", fill_type="solid")
    header_font = Font(name="Calibri", size=10, bold=True)
    bold_font = Font(name="Calibri", size=10, bold=True)
    thin = Side(border_style="thin", color="888888")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    # --- Sheet 1: Room Explication & Air Exchange ---
    ws1 = wb.active
    ws1.title = "Воздухообмен"
    ws1.append([f"Расчёт воздухообмена (СП 60.13330.2020) — {project.meta.project_code} {project.meta.project_name}"])
    ws1["A1"].font = Font(name="Calibri", size=12, bold=True)
    headers1 = [
        "№ пом.", "Наименование", "Тип помещения", "S, м²", "H, м", "V, м³",
        "Люди, чел.", "Кратн. П", "Кратн. В",
        "Приток норма, м³/ч", "Приток факт, м³/ч",
        "Вытяжка норма, м³/ч", "Вытяжка факт, м³/ч",
        "Статус сети", "Примечание",
    ]
    ws1.append(headers1)
    for col in range(1, len(headers1) + 1):
        cell = ws1.cell(row=2, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    status_fills = {
        "ok": PatternFill(start_color="E6F4EA", end_color="E6F4EA", fill_type="solid"),
        "deficit": PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid"),
        "unassigned": PatternFill(start_color="FCE8E6", end_color="FCE8E6", fill_type="solid"),
        "excess": PatternFill(start_color="FEF7E0", end_color="FEF7E0", fill_type="solid"),
    }
    coverage = calculate_project_room_coverage(project, update_rooms=True)
    for room, bal in zip(project.rooms, coverage.room_balances, strict=False):
        ws1.append([
            room.number,
            room.name,
            bal.room_type_label,
            room.area_m2,
            room.height_m,
            bal.volume_m3,
            room.occupants_count,
            room.supply_rate_1h,
            room.exhaust_rate_1h,
            bal.required_supply_m3h,
            bal.actual_supply_m3h,
            bal.required_exhaust_m3h,
            bal.actual_exhaust_m3h,
            bal.status_text,
            bal.formula_note,
        ])
        fill = status_fills.get(bal.status)
        if fill is not None:
            ws1.cell(row=ws1.max_row, column=14).fill = fill

    ws1.append([
        "", "ИТОГО:", "", "", "", "", "", "", "",
        coverage.total_required_supply_m3h,
        coverage.total_actual_supply_m3h,
        coverage.total_required_exhaust_m3h,
        coverage.total_actual_exhaust_m3h,
        "", "",
    ])
    for row in ws1.iter_rows(min_row=3, max_row=ws1.max_row, max_col=len(headers1)):
        for cell in row:
            cell.border = border
    ws1.cell(row=ws1.max_row, column=2).font = bold_font
    for col_tot in (10, 11, 12, 13):
        ws1.cell(row=ws1.max_row, column=col_tot).font = bold_font
    # --- Sheet 2: Equipment Specification ---
    ws2 = wb.create_sheet("Спецификация")
    ws2.append(["Спецификация оборудования, изделий и материалов (ГОСТ 21.110-2013)"])
    ws2["A1"].font = Font(name="Calibri", size=12, bold=True)
    headers2 = ["Поз.", "Наименование и техническая характеристика", "Тип / Марка", "Завод-изготовитель", "Ед. изм.", "Количество"]
    ws2.append(headers2)
    for col in range(1, len(headers2) + 1):
        cell = ws2.cell(row=2, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
    for s in build_equipment_specification(project, catalog_repo):
        ws2.append([s.pos, s.name, s.model, s.manufacturer, s.unit, s.qty])
    for row in ws2.iter_rows(min_row=3, max_row=ws2.max_row, max_col=len(headers2)):
        for cell in row:
            cell.border = border
    # --- Sheet 3: Aerodynamic Calculation ---
    ws3 = wb.create_sheet("Аэродинамика")
    ws3.append(["Аэродинамический расчёт сетей (СП 60.13330.2020)"])
    ws3["A1"].font = Font(name="Calibri", size=12, bold=True)
    headers3 = [
        "Система", "Участок", "Ø, мм", "L, м", "Расход, м³/ч",
        "v, м/с", "λ", "R, Па/м", "ΔPтр, Па", "Σζ", "ΔPм, Па", "ΔPполн, Па",
    ]
    ws3.append(headers3)
    for col in range(1, len(headers3) + 1):
        cell = ws3.cell(row=2, column=col)
        cell.fill = header_fill
        cell.font = header_font
        cell.border = border
    terms = {t.id: t for t in catalog_repo.list_terminals() if t.id is not None} if catalog_repo else {}
    fittings = {f.id: f for f in catalog_repo.list_fittings() if f.id is not None} if catalog_repo else {}
    silencers = {s.id: s for s in catalog_repo.list_silencers() if s.id is not None} if catalog_repo else {}
    for sys_obj in project.systems:
        sys_nodes = [
            n for n in project.nodes
            if n.system_id == sys_obj.id or n.exhaust_system_id == sys_obj.id
        ]
        sys_segs = [s for s in project.segments if s.system_id == sys_obj.id]
        if not sys_nodes or not sys_segs:
            continue
        aero = calculate_network_aerodynamics(
            sys_obj,
            sys_nodes,
            sys_segs,
            terminals_by_id=terms,
            fittings_by_id=fittings,
            silencers_by_id=silencers,
        )
        for seg in aero.segments:
            ws3.append([
                sys_obj.code,
                f"#{seg.segment_id} ({seg.start_node_id}->{seg.end_node_id})",
                seg.diameter_mm,
                seg.length_m,
                seg.flow_m3h,
                seg.velocity_ms,
                seg.friction_factor_lambda,
                seg.linear_loss_pa_per_m,
                seg.linear_loss_pa,
                seg.local_zeta_sum,
                seg.local_loss_pa,
                seg.total_loss_pa,
            ])
        ws3.append([
            sys_obj.code, "ГЛАВНОЕ КОЛЬЦО:", "", "", aero.total_flow_m3h,
            aero.max_velocity_ms, "", "", "", "", "", aero.main_ring_loss_pa,
        ])
    for row in ws3.iter_rows(min_row=3, max_row=ws3.max_row, max_col=len(headers3)):
        for cell in row:
            cell.border = border
    # Auto-fit column widths reasonably
    for ws in (ws1, ws2, ws3):
        for col in ws.columns:
            col_letter = col[0].column_letter
            max_len = max((len(str(cell.value or "")) for cell in col[1:]), default=10)
            ws.column_dimensions[col_letter].width = min(48, max(10, max_len + 3))
    wb.save(out_path)
    return out_path
