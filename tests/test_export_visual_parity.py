"""Regression tests for visual parity between live PlanScene editor and PDF/PNG exports."""
from __future__ import annotations

import ctypes.util
import io
from pathlib import Path

from PIL import Image, ImageDraw
import pypdfium2 as pdfium
import pytest

from hvac_cad.db.catalog_repo import CatalogRepository
from hvac_cad.db.connection import open_connection
from hvac_cad.db.schema_catalog import init_catalog_schema
from hvac_cad.db.seed_catalog import seed_catalog_if_empty
from hvac_cad.domain.enums import NodeType, SheetFormat, SystemType, TerminalKind
from hvac_cad.domain.project_models import (
    DuctSegment,
    NetworkNode,
    ProjectData,
    ProjectMeta,
    Room,
    UnderlayPlan,
    VentSystem,
)
from hvac_cad.export.duct_layout import build_duct_layouts
from hvac_cad.export.gost_stamp import STAMP_WIDTH_MM, get_sheet_frame_geometry
from hvac_cad.export.pdf_exporter import (
    _build_plan_transform,
    _compute_world_bounds,
    export_project_to_pdf,
    export_project_to_png,
)
from hvac_cad.export.silencers import build_silencer_geometry

HAS_LIBGL = ctypes.util.find_library("GL") is not None


def _make_workshop_project() -> tuple[ProjectData, CatalogRepository]:
    w_px, h_px = 2000, 1400
    u_img = Image.new("RGB", (w_px, h_px), "#FFFFFF")
    ud = ImageDraw.Draw(u_img)
    # Architectural building walls spanning (2000..18000, 2000..12000 mm) at 10 mm/px
    ud.rectangle([200, 200, 1800, 1200], outline="#111111", width=8)
    ud.line([(720, 200), (720, 1200)], fill="#111111", width=6)
    ud.line([(980, 200), (980, 1200)], fill="#111111", width=6)
    buf = io.BytesIO()
    u_img.save(buf, format="PNG")

    cat_conn = open_connection(":memory:")
    init_catalog_schema(cat_conn)
    seed_catalog_if_empty(cat_conn)
    cat_repo = CatalogRepository(cat_conn)
    grilles = [t for t in cat_repo.list_terminals() if t.kind == TerminalKind.GRILLE]
    sup_g = next(t for t in grilles if "приточ" in t.model_name.lower())
    exh_g = next(t for t in grilles if "вытяж" in t.model_name.lower())

    proj = ProjectData(
        meta=ProjectMeta(sheet_format=SheetFormat.A3, allow_table_overflow_sheet=True),
        underlays=[
            UnderlayPlan(
                id=1,
                name="План цеха",
                image_width_px=w_px,
                image_height_px=h_px,
                mm_per_px=10.0,
                image_blob=buf.getvalue(),
            )
        ],
        rooms=[
            Room(id=1, number="101", name="Аэрография", area_m2=52.0, height_m=3.5),
            Room(id=2, number="102", name="ЧПУ 1", area_m2=40.0, height_m=3.5),
        ],
        systems=[
            VentSystem(id=1, code="П1", name="Приточная", system_type=SystemType.SUPPLY, color_hex="#0066CC"),
            VentSystem(id=2, code="В1", name="Вытяжная", system_type=SystemType.EXHAUST, color_hex="#CC2222"),
        ],
        nodes=[
            NetworkNode(id=1, system_id=1, node_type=NodeType.SUPPLY_UNIT, x_mm=8100, y_mm=2600, label="ПУ1", flow_m3h=500),
            NetworkNode(id=2, system_id=1, node_type=NodeType.ELBOW, x_mm=8100, y_mm=6500),
            NetworkNode(id=3, system_id=1, node_type=NodeType.DAMPER, x_mm=6700, y_mm=6500, label="ДК1", damper_angle_deg=21),
            NetworkNode(id=4, system_id=1, node_type=NodeType.TERMINAL, x_mm=5600, y_mm=6500, label="РП1", flow_m3h=500, terminal_catalog_id=sup_g.id, room_id=1),
            NetworkNode(id=10, system_id=2, node_type=NodeType.RADIAL_FAN, x_mm=9300, y_mm=2600, label="ВР1", flow_m3h=400),
            NetworkNode(id=11, system_id=2, node_type=NodeType.JUNCTION, x_mm=9300, y_mm=5200),
            NetworkNode(id=12, system_id=2, node_type=NodeType.DAMPER, x_mm=9300, y_mm=7600, label="ДК2", damper_angle_deg=22),
            NetworkNode(id=13, system_id=2, node_type=NodeType.TERMINAL, x_mm=9300, y_mm=9200, label="РВ1", flow_m3h=200, terminal_catalog_id=exh_g.id, room_id=1),
            NetworkNode(id=14, system_id=2, node_type=NodeType.TERMINAL, x_mm=13200, y_mm=5200, label="РВ2", flow_m3h=200, terminal_catalog_id=exh_g.id, room_id=2),
        ],
        segments=[
            DuctSegment(id=1, system_id=1, start_node_id=1, end_node_id=2, diameter_mm=250, length_mm=3900, flow_m3h=500),
            DuctSegment(id=2, system_id=1, start_node_id=2, end_node_id=3, diameter_mm=200, length_mm=1400, flow_m3h=500),
            DuctSegment(id=3, system_id=1, start_node_id=3, end_node_id=4, diameter_mm=200, length_mm=1100, flow_m3h=500),
            DuctSegment(id=10, system_id=2, start_node_id=11, end_node_id=10, diameter_mm=250, length_mm=2600, flow_m3h=400),
            DuctSegment(id=11, system_id=2, start_node_id=12, end_node_id=11, diameter_mm=200, length_mm=2400, flow_m3h=200),
            DuctSegment(id=12, system_id=2, start_node_id=13, end_node_id=12, diameter_mm=200, length_mm=1600, flow_m3h=200),
            DuctSegment(id=13, system_id=2, start_node_id=14, end_node_id=11, diameter_mm=200, length_mm=3900, flow_m3h=200),
        ],
    )
    return proj, cat_repo


def test_underlay_bounds_preserved_not_cropped_around_ducts() -> None:
    """Architectural walls (2000..18000 x 2000..12000 mm) must never be chopped around the duct bbox."""
    proj, cat_repo = _make_workshop_project()
    sil_geo = build_silencer_geometry(proj, cat_repo)
    wx0, wy0, ww, wh = _compute_world_bounds(proj, sil_geo)
    assert wx0 <= 2000.0
    assert wy0 <= 2000.0
    assert wx0 + ww >= 18000.0
    assert wy0 + wh >= 12000.0


def test_a3_table_overflow_increases_plan_scale_and_png_widens_sheet(tmp_path: Path) -> None:
    """On A3 with allow_table_overflow_sheet=True, tables move to Sheet 2 in PDF and widen PNG."""
    proj, cat_repo = _make_workshop_project()
    geom = get_sheet_frame_geometry(SheetFormat.A3)
    sil_geo = build_silencer_geometry(proj, cat_repo)
    tf_cramped = _build_plan_transform(proj, geom, STAMP_WIDTH_MM + 4.0, sil_geo)
    tf_full = _build_plan_transform(proj, geom, 0.0, sil_geo)
    assert tf_full.scale_mm_per_world_mm > tf_cramped.scale_mm_per_world_mm * 1.45

    pdf_2p = export_project_to_pdf(proj, tmp_path / "a3_overflow.pdf", cat_repo)
    doc = pdfium.PdfDocument(str(pdf_2p))
    assert len(doc) == 2

    png_wide = export_project_to_png(proj, tmp_path / "a3_wide.png", cat_repo, dpi=150)
    proj.meta.allow_table_overflow_sheet = False
    png_single = export_project_to_png(proj, tmp_path / "a3_single.png", cat_repo, dpi=150)
    with Image.open(png_wide) as im_w, Image.open(png_single) as im_s:
        assert im_w.width > im_s.width


def test_duct_layout_exports_centerlines_and_directional_flow_arrows() -> None:
    """Exported DuctLayout must include dash-dot centerlines and directional airflow triangles."""
    proj, cat_repo = _make_workshop_project()
    sil_geo = build_silencer_geometry(proj, cat_repo)
    layouts = build_duct_layouts(proj, sil_geo, 0.0)
    by_id = {lay.segment.id: lay for lay in layouts}

    # Supply vertical segment (1 -> 2, downward +Y): arrow tip must point downward (+Y)
    sup_lay = by_id[1]
    assert len(sup_lay.axis_lines) >= 1
    assert sup_lay.arrow is not None
    tip_s, b1_s, _b2_s = sup_lay.arrow
    assert tip_s[1] > b1_s[1]

    # Exhaust vertical main (11 -> 10, upward -Y toward radial fan): arrow tip must point upward (-Y)
    exh_lay = by_id[10]
    assert len(exh_lay.axis_lines) >= 1
    assert exh_lay.arrow is not None
    tip_e, b1_e, _b2_e = exh_lay.arrow
    assert tip_e[1] < b1_e[1]


def test_export_label_modes_full_ducts_only_and_clean_no_labels(tmp_path: Path) -> None:
    """Verify full GOST callouts, ducts-only, and clean no-labels modes in PDF & PNG."""
    proj, cat_repo = _make_workshop_project()

    pdf_clean = export_project_to_pdf(
        proj, tmp_path / "clean.pdf", cat_repo, show_callouts=False, show_duct_labels=False
    )
    png_clean = export_project_to_png(
        proj, tmp_path / "clean.png", cat_repo, dpi=150, show_callouts=False, show_duct_labels=False
    )
    assert png_clean.stat().st_size > 5000
    doc_clean = pdfium.PdfDocument(str(pdf_clean))
    p1_clean_txt = doc_clean[0].get_textpage().get_text_bounded()
    assert "ДК1" not in p1_clean_txt
    assert "ДК2" not in p1_clean_txt
    assert "Ø250" not in p1_clean_txt

    pdf_ducts = export_project_to_pdf(
        proj, tmp_path / "ducts.pdf", cat_repo, show_callouts=False, show_duct_labels=True
    )
    doc_ducts = pdfium.PdfDocument(str(pdf_ducts))
    p1_ducts_txt = doc_ducts[0].get_textpage().get_text_bounded()
    assert "Ø250" in p1_ducts_txt
    assert "ДК2: 22" not in p1_ducts_txt  # No raw unplaced inline node text dumped over ducts

    pdf_full = export_project_to_pdf(
        proj, tmp_path / "full.pdf", cat_repo, show_callouts=True, show_duct_labels=True
    )
    doc_full = pdfium.PdfDocument(str(pdf_full))
    p1_full_txt = doc_full[0].get_textpage().get_text_bounded()
    assert "Ø250" in p1_full_txt
    assert "Дроссель" in p1_full_txt
    assert "Решётка" in p1_full_txt


@pytest.mark.skipif(not HAS_LIBGL, reason="Qt GUI requires libGL.so.1")
def test_gui_hide_all_labels_hides_node_inline_text_and_syncs_export_dialog() -> None:
    """Pressing H (Hide All Labels) must hide ALL node _text items and sync ExportDialog mode."""
    from PySide6.QtWidgets import QApplication

    from hvac_cad.gui.dialogs.export_dialog import ExportDialog
    from hvac_cad.gui.main_window import MainWindow

    app = QApplication.instance() or QApplication([])
    win = MainWindow()
    sys_id = win.scene.active_supply_system_id or 1

    n_damp = NetworkNode(
        system_id=sys_id,
        node_type=NodeType.DAMPER,
        x_mm=1500.0,
        y_mm=1500.0,
        label="ДК1",
        damper_angle_deg=25.0,
    )
    win._persist_node(n_damp)
    assert n_damp.id is not None
    win.scene._add_node_item(n_damp, "#0066CC")
    it_damp = win.scene._node_items[n_damp.id]

    win._hide_all_labels_btn.setChecked(True)
    assert win.scene.hide_all_labels is True
    assert not it_damp._text.isVisible()
    if it_damp._callout is not None:
        assert not it_damp._callout.isVisible()

    dlg_hidden = ExportDialog(
        win.project_repo,
        win.catalog_repo,
        win,
        show_callouts=False,
        hide_all_labels=True,
    )
    assert dlg_hidden._label_mode_combo.currentData() == "none"
    dlg_hidden.close()

    win._hide_all_labels_btn.setChecked(False)
    assert win.scene.hide_all_labels is False
    dlg_shown = ExportDialog(
        win.project_repo,
        win.catalog_repo,
        win,
        show_callouts=True,
        hide_all_labels=False,
    )
    assert dlg_shown._label_mode_combo.currentData() == "full"
    dlg_shown.close()
    win.close()
    _ = app
