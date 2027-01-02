"""Phase 2 output formats for Gafy AI Engine (Ahmed's formats, 1 Jan 2027).

Cutting-list Excel and A4 detail-sheet DXF in Ahmed's exact layout, driven
only by workshop-owner / job data. All sample data from the format files
(project, client, company, logo, numbers, names) is stripped: a field with
no owner/job value is written as MISSING_FIELD (Excel) or left blank
(detail-sheet attributes), never filled from the sample.

Hard rules: no guessing; empty/degenerate output raises instead of
reporting success; joints are separators (handled in the core engine);
identical pieces share one tag within a view/group.
"""
from __future__ import annotations

import math
import os
import textwrap
from dataclasses import dataclass, field, replace

import ezdxf
from ezdxf import units
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

MISSING = "MISSING_FIELD"

# Sample strings from Ahmed's format files that must never ship in a
# customer output. Used by assert_no_sample_data() in tests and exports.
SAMPLE_STRINGS = [
    "Shura", "Elegancia", "FA53", "D18770", "RED SEA", "NOV - 2025",
    "Habeebullah", "MARBLE & GRANITE", "International Co",
    "Shell Reef", "Volakas", "FITNESS", "HC1",
]

# --- Brand rename (Ahmed, 1 Jan 2027): everything generated is GAFY ---
# Input drawings from customers may still carry legacy brand tokens in
# layer/block names; the parser ACCEPTS and maps them to the GAFY
# equivalents, but no generated output may contain them. These two
# literals are the only intentional occurrences in the engine code.
LEGACY_BRAND_TOKENS = ("MGIC", "MGI")
BRAND = "GAFY"


def normalize_brand_name(name: str) -> str:
    """Map a legacy-branded layer/block/style name to its GAFY name.

    e.g. legacy '... - Border' / 'Material Type-...' -> GAFY forms.
    Names without a legacy token are returned unchanged.
    """
    out = str(name or "")
    for tok in LEGACY_BRAND_TOKENS:
        out = out.replace(tok, BRAND)
    return out


def is_material_type_block(name: str) -> bool:
    """True for the material-code block under GAFY or legacy naming."""
    return normalize_brand_name(name) == "Material Type-GAFY"


def layer_name_matches(entity_layer: str, gafy_layer: str) -> bool:
    """Entity layer (GAFY or legacy naming) equals the GAFY layer."""
    return normalize_brand_name(entity_layer) == normalize_brand_name(gafy_layer)


def assert_no_legacy_brand(text: str) -> None:
    hits = [tok for tok in LEGACY_BRAND_TOKENS if tok in (text or "")]
    if hits:
        raise ValueError(f"Legacy brand leaked into output: {hits}")


@dataclass
class JobData:
    """Workshop-owner + job fields. Everything optional; empty = missing."""
    workshop_name: str = ""
    department: str = "Shop Drawing Department"
    date: str = ""
    list_no: str = ""
    co: str = ""
    project: str = ""
    prj_code: str = ""
    client: str = ""
    building: str = ""
    area: str = ""
    ext_int: str = ""
    subject: str = ""
    floor: str = ""
    prepared_by: str = ""
    checked_by: str = ""
    form_no: str = "F/SD/03"          # cutting-list form footer (Ahmed format)
    detail_form_no: str = "F / SD/ 04"  # detail-sheet form footer
    revision: str = ""
    logo_path: str = ""               # owner's raster logo (PNG/JPG), may be ""
    logo_filename: str = ""           # name shipped alongside DXF/DWG package

    def v(self, name: str) -> str:
        val = str(getattr(self, name, "") or "").strip()
        return val if val else MISSING

    def missing_fields(self) -> list:
        required = ["workshop_name", "date", "list_no", "project", "client",
                    "building", "area", "subject", "floor",
                    "prepared_by", "checked_by"]
        return [f for f in required if not str(getattr(self, f, "") or "").strip()]


@dataclass
class CuttingRow:
    tag: str = ""
    pcs: float = 0
    w_mm: float = 0
    h_mm: float = 0
    th_mm: float = 0
    material: str = ""
    finish: str = ""
    details_sheet: str = "-"
    remarks: str = "-"


@dataclass
class CuttingGroup:
    letter: str          # view letter, e.g. "D"
    name: str            # e.g. "ELEVATION - A"
    rows: list = field(default_factory=list)


def assert_no_sample_data(text: str) -> None:
    hits = [s for s in SAMPLE_STRINGS if s.lower() in (text or "").lower()]
    if hits:
        raise ValueError(f"Sample data leaked into output: {hits}")
    assert_no_legacy_brand(text)


def assign_tags(group: CuttingGroup) -> CuttingGroup:
    """Tags restart per view: 01, 01A, 02, 02A... (Ahmed format).

    A suffix variant (01A) is the same family as the previous row: same
    height/material/finish/thickness and a close width (the format's
    570 -> 580 variant). Anything else starts the next base number.
    Rows that already carry a tag are left untouched.
    """
    base = 0
    suffix = 0
    prev = None
    for row in group.rows:
        if row.tag:
            prev = row
            continue
        same_family = (
            prev is not None
            and abs(row.h_mm - prev.h_mm) < 0.5
            and row.material == prev.material
            and row.finish == prev.finish
            and row.th_mm == prev.th_mm
            and 0 < abs(row.w_mm - prev.w_mm) <= 50
        )
        if same_family:
            suffix += 1
            row.tag = f"{base:02d}{chr(ord('A') + suffix - 1)}"
        else:
            base += 1
            suffix = 0
            row.tag = f"{base:02d}"
        prev = row
    return group


def export_cutting_list_excel(path: str, job: JobData, groups: list) -> dict:
    """Write Ahmed-format cutting list. Returns totals; raises if empty."""
    groups = [g for g in groups if g.rows]
    if not groups:
        raise ValueError("Cutting list is empty: no groups/rows. Refusing to "
                         "write a degenerate file as success.")
    for g in groups:
        assign_tags(g)

    wb = Workbook()
    ws = wb.active
    ws.title = "Cutting List"
    thin = Side(style="thin", color="B0B0B0")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    title_font = Font(name="Calibri", size=16, bold=True)
    bold = Font(name="Calibri", size=11, bold=True)
    normal = Font(name="Calibri", size=11)
    hdr_fill = PatternFill("solid", fgColor="1F4E79")
    hdr_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    grp_fill = PatternFill("solid", fgColor="D9E2F3")

    header_lines = [
        ("Cutting List", title_font, "center"),
        (f"DATE : {job.v('date')}", normal, "left"),
        (f"{job.department}    Cutting List No : {job.v('list_no')}    CO : {job.co}", normal, "left"),
        (f"Project : {job.v('project')}    Prj Code : {job.v('prj_code')}", normal, "left"),
        (f"Client : {job.v('client')}", normal, "left"),
        (f"Bldg. : {job.v('building')}    Area : {job.v('area')}", normal, "left"),
        (f"Ext/Int : {job.v('ext_int')}    Subj. : {job.v('subject')}    Floor : {job.v('floor')}", normal, "left"),
        (f"Workshop : {job.v('workshop_name')}", normal, "left"),
    ]
    r = 1
    for text, font, align in header_lines:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        c = ws.cell(row=r, column=1, value=text)
        c.font = font
        c.alignment = Alignment(horizontal=align)
        r += 1
    r += 1
    cols = ["TagN", "Pcs", "W mm", "H mm", "Th", "Qty (m2)",
            "Material", "Finish", "Details Sheet", "Remarks"]
    hdr_row = r
    for i, col in enumerate(cols, 1):
        c = ws.cell(row=r, column=i, value=col)
        c.font = hdr_font; c.fill = hdr_fill; c.border = border
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    r += 1
    first_data = r
    total_pcs = 0.0
    total_rows = 0
    for g in groups:
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
        c = ws.cell(row=r, column=1, value=f"{g.letter}    {g.name}")
        c.font = bold; c.fill = grp_fill; c.border = border
        for i in range(2, 11):
            ws.cell(row=r, column=i).fill = grp_fill
            ws.cell(row=r, column=i).border = border
        r += 1
        for row in g.rows:
            vals = [row.tag, row.pcs, row.w_mm, row.h_mm, row.th_mm, None,
                    row.material or MISSING, row.finish or MISSING,
                    row.details_sheet or "-", row.remarks or "-"]
            for i, v in enumerate(vals, 1):
                c = ws.cell(row=r, column=i, value=v)
                c.font = normal; c.border = border
                c.alignment = Alignment(horizontal="center" if i not in (7, 8) else "left")
            ws.cell(row=r, column=2).number_format = "0.0"
            # Live formula, unrounded so the total matches the PDF total.
            ws.cell(row=r, column=6).value = f"=B{r}*C{r}*D{r}/1000000"
            ws.cell(row=r, column=6).number_format = "0.00"
            total_pcs += float(row.pcs)
            total_rows += 1
            r += 1
    last_data = r - 1
    ws.cell(row=r, column=5, value="M2 Total").font = bold
    c = ws.cell(row=r, column=6, value=f"=SUM(F{first_data}:F{last_data})")
    c.font = bold; c.number_format = "0.00"; c.border = border
    total_row = r
    r += 2
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=10)
    ws.cell(row=r, column=1,
            value='Remarks: Check Material "Type & Finishing" Approval').font = normal
    r += 2
    ws.cell(row=r, column=1, value="Prepared by").font = bold
    ws.cell(row=r, column=7, value="Checked by").font = bold
    r += 1
    ws.cell(row=r, column=1, value=job.v("prepared_by")).font = normal
    ws.cell(row=r, column=7, value=job.v("checked_by")).font = normal
    r += 2
    ws.cell(row=r, column=10, value=job.form_no).font = normal

    for i, w in enumerate([10, 10, 10, 10, 8, 12, 24, 14, 15, 14], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=hdr_row + 1, column=1).coordinate
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "portrait"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = f"{hdr_row}:{hdr_row}"
    ws.oddFooter.center.text = f"Cutting List {job.v('list_no')}  -  Page &P of &N"
    wb.save(path)
    total_m2 = sum(float(row.pcs) * float(row.w_mm) * float(row.h_mm) / 1e6
                   for g in groups for row in g.rows)
    return {"rows": total_rows, "pcs": total_pcs, "total_m2": round(total_m2, 2),
            "total_row": total_row, "missing_fields": job.missing_fields()}


# --------------------------------------------------------------------------
# Detail sheets (A4 border blocks, raster logo, dashed ABB, dimensions)
# --------------------------------------------------------------------------

def _min_area_rect(points):
    """Minimum-area bounding rectangle (ABB): (corners, w, h, angle_deg)."""
    pts = [(float(p[0]), float(p[1])) for p in points]
    best = None
    angles = [float(a) for a in range(0, 180, 2)]
    for i in range(len(pts)):
        p1, p2 = pts[i], pts[(i + 1) % len(pts)]
        angles.append(math.degrees(math.atan2(p2[1] - p1[1], p2[0] - p1[0])))
    for ang in angles:
        rad = math.radians(ang)
        ca, sa = math.cos(rad), math.sin(rad)
        rot = [(x * ca + y * sa, -x * sa + y * ca) for x, y in pts]
        xs = [p[0] for p in rot]; ys = [p[1] for p in rot]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if best is None or w * h < best[0]:
            corners_rot = [(min(xs), min(ys)), (max(xs), min(ys)),
                           (max(xs), max(ys)), (min(xs), max(ys))]
            corners = [(x * ca - y * sa, x * sa + y * ca) for x, y in corners_rot]
            best = (w * h, corners, w, h, ang)
    _, _corners, w, h, ang = best
    # Phase 15 canonical orientation (Ahmed): the ABB width axis is
    # the side closer to horizontal (|angle| <= 45 deg), height axis
    # closer to vertical. Without this, equal-area ties returned
    # e.g. angle=90 with W/H swapped vs the panel orientation, so
    # detail-sheet and cutting-list W/H disagreed with the drawing.
    ang = ang % 180.0
    if ang > 90.0:
        ang -= 180.0
    if ang > 45.0:
        ang -= 90.0
        w, h = h, w
    elif ang <= -45.0:
        ang += 90.0
        w, h = h, w
    rad = math.radians(ang)
    ux, uy = math.cos(rad), math.sin(rad)
    vx, vy = -math.sin(rad), math.cos(rad)
    us = [x * ux + y * uy for x, y in pts]
    vs = [x * vx + y * vy for x, y in pts]
    w, h = max(us) - min(us), max(vs) - min(vs)
    corners = [(u * ux + v * vx, u * uy + v * vy)
               for u, v in ((min(us), min(vs)), (max(us), min(vs)),
                            (max(us), max(vs)), (min(us), max(vs)))]
    return corners, w, h, ang


def _define_border_blocks(doc, job: JobData):
    """Recreate Ahmed's A4 border blocks (labels only, no sample data).

    Block geometry follows DETAIL_SHEET_FOR_FITNESS.dxf: border block
    bbox approx (-10,-19)..(198,279), logo top-right at ~(164,261),
    sheet block bbox (-4,-13.5)..(192,238). Units mm, A4 portrait.
    """
    if "GAFY - Border" not in doc.layers:
        doc.layers.add("GAFY - Border")
    if "DASHED" not in doc.linetypes:
        doc.linetypes.add("DASHED", pattern=[6.0, 3.0, -3.0],
                          description="Dashed")
    border = doc.blocks.new(name="A4 Detail Sheet (Border)")
    # outer + inner border
    border.add_lwpolyline([(-10, -19), (198, -19), (198, 279), (-10, 279)],
                          close=True, dxfattribs={"layer": "GAFY - Border"})
    border.add_lwpolyline([(-4, -13.5), (192, -13.5), (192, 238), (-4, 238)],
                          close=True, dxfattribs={"layer": "GAFY - Border"})
    labels = [
        ("SHOP DRAWING DIVISION", -1.9, 266.4, 3.0),
        ("DETAIL SHEET", 71.6, 248.9, 4.0),
        ("PROJECT TITLE", -1.1, 240.7, 2.2),
        ("SUBJECT", 58.4, 241.1, 2.2),
        ("AREA", 58.4, 225.3, 2.2),
        ("DATE :-", 142.8, 240.5, 1.8),
    ]
    for text, x, y, h in labels:
        border.add_text(text, dxfattribs={"layer": "GAFY - Border", "height": h}
                        ).set_placement((x, y))
    # Workshop name where the sample company text sat (top-right, under logo).
    if job.workshop_name.strip():
        border.add_text(job.workshop_name.strip(),
                        dxfattribs={"layer": "GAFY - Border", "height": 2.4}
                        ).set_placement((153.0, 257.2))
    attdefs = [
        ("SUBJECT", 91.4, 237.2, 2.5), ("AREA", 91.7, 222.4, 2.4),
        ("SUBJECT-1", 92.1, 233.9, 2.3), ("PROJECT-TITLE", 17.3, 233.6, 2.9),
        ("LOCATION", 17.9, 229.5, 2.7), ("SUBJECT-2", 92.7, 230.6, 2.1),
        ("DATE", 159.2, 240.2, 2.5), ("LOCATION2", 17.9, 225.3, 2.7),
    ]
    for tag, x, y, h in attdefs:
        border.add_attdef(tag, dxfattribs={"layer": "GAFY - Border", "height": h}
                          ).set_placement((x, y))

    sheet = doc.blocks.new(name="A4-Detail Sheet")
    sheet.add_text("SHEET NO.   :", dxfattribs={"layer": "GAFY - Border", "height": 1.8}
                   ).set_placement((142.8, 232.6))
    sheet.add_text("REVISION     :", dxfattribs={"layer": "GAFY - Border", "height": 1.8}
                   ).set_placement((142.8, 223.6))
    sheet.add_text("REMARKS", dxfattribs={"layer": "GAFY - Border", "height": 2.2}
                   ).set_placement((-1.9, -1.5))
    sheet.add_text(job.detail_form_no,
                   dxfattribs={"layer": "GAFY - Border", "height": 2.2}
                   ).set_placement((87.1, -1.5))
    for tag, x, y, h in [("SHEETNO", 163.8, 231.7, 4.0),
                         ("REVISION", 163.1, 222.7, 3.0),
                         ("TAGNO", 163.5, 1.9, 3.0)]:
        sheet.add_attdef(tag, dxfattribs={"layer": "GAFY - Border", "height": h}
                         ).set_placement((x, y))


def _image_size_px(path):
    """PNG/JPG pixel size without third-party deps (header parse)."""
    with open(path, "rb") as f:
        head = f.read(32)
        if head[:8] == b"\x89PNG\r\n\x1a\n":
            w = int.from_bytes(head[16:20], "big")
            h = int.from_bytes(head[20:24], "big")
            return w, h
        if head[:2] == b"\xff\xd8":  # JPEG: scan markers
            f.seek(2)
            while True:
                marker = f.read(2)
                if len(marker) < 2 or marker[0] != 0xFF:
                    break
                length = int.from_bytes(f.read(2), "big")
                if marker[1] in (0xC0, 0xC1, 0xC2):
                    data = f.read(5)
                    h = int.from_bytes(data[1:3], "big")
                    w = int.from_bytes(data[3:5], "big")
                    return w, h
                f.seek(length - 2, 1)
    raise ValueError(f"Logo must be PNG or JPG raster image: {path}")


# Phase 7 section detail + thick finish line (Ahmed, 1 Jan 2027).
# Evidence in DETAIL_SHEET_FOR_FITNESS-ALL.dxf: sheets with a section
# (R6/R7/R7A/R8A/R10/R11/R12/R12A/R14/R14A/R25, RA1) draw PLAN view
# plus a SEC.-A (sometimes SEC.-B) profile through the thickness.
# The finish line is an open LWPOLYLINE with const_width 1.0 (model
# units; 0.5 mm plotted at the sheets' 1:2 scale) on layer
# "GAFY - 0.25" -- all 26 entities on that layer are such lines, and
# no entity in the file carries an explicit lineweight (GAFY layers
# are named by pen width, lineweight = default). It runs offset
# ~2.5 sheet-mm OUTSIDE the section profile, wrapping the finished
# (exposed/front, chamfered) face and its edge returns, stopping at
# the back-face corners; the back face gets no thick line. Sheets
# R21/R21A/R22/R22A have no section and no thick line at all.
# Our generator uses an explicit heavy lineweight on a named layer
# so the convention survives without Ahmed's plot style.
# Phase 16 (Ahmed): section profile hatch in the style of his
# original sample detail sheets (DETAIL_SHEET_FOR_FITNESS-ALL.dxf
# inspected 2 Jan 2027): section profiles (20mm thickness side)
# are hatched ANSI31, angle -90, on the sample's "others" layer
# -> GAFY layer naming here. (A minority of sample sections use
# ANSI36; ANSI31/-90 is the dominant section style, 23 of 28.)
# Phase 17 (Ahmed screenshot, SECTION B, 2 Jan 2027): the sample
# file's literal pattern scale 20 renders 63.5 sheet-mm spacing
# (1-2 lines per section) -- far sparser than Ahmed's section,
# where dense diagonal lines cross the 20mm stone at roughly
# 1/6 of the section thickness. So the pattern SCALE is derived
# from the DRAWN section thickness: perpendicular line spacing
# = drawn thickness / 6, clamped to 2.5-3.5 sheet-mm, keeping
# the same visual density on every sheet/scale. ANSI31's base
# perpendicular spacing at pattern scale 1 is 3.175 sheet-mm
# (offset vector 2.245,2.245), hence scale = spacing / 3.175.
SECTION_HATCH_PATTERN = "ANSI31"
SECTION_HATCH_ANGLE = -90.0
SECTION_HATCH_LAYER = "GAFY - Others"
SECTION_HATCH_BASE_SPACING = 3.175   # ANSI31 spacing at scale 1
SECTION_HATCH_SPACING_DIVISOR = 6.0  # spacing = drawn th / 6
SECTION_HATCH_SPACING_MIN = 2.5      # sheet-mm
SECTION_HATCH_SPACING_MAX = 3.5      # sheet-mm


def section_hatch_spacing(th_drawn: float) -> float:
    """Perpendicular hatch line spacing (sheet-mm) for a section
    drawn `th_drawn` sheet-mm thick: th/6 clamped to 2.5-3.5."""
    return max(SECTION_HATCH_SPACING_MIN,
               min(SECTION_HATCH_SPACING_MAX,
                   float(th_drawn) / SECTION_HATCH_SPACING_DIVISOR))


def section_hatch_scale(th_drawn: float) -> float:
    """ANSI31 pattern scale giving section_hatch_spacing()."""
    return section_hatch_spacing(th_drawn) / SECTION_HATCH_BASE_SPACING
FINISH_LAYER = "GAFY-FINISH"
FINISH_LINEWEIGHT = 70          # 0.70 mm, DXF lineweight units (1/100 mm)
FINISH_FACES = ("front", "back", "left", "right", "top", "bottom", "none")


def _norm_finish_face(face) -> str:
    face = str(face or "").strip().lower()
    if face in ("", "exposed"):
        return "front" if face == "exposed" else ""
    if face not in FINISH_FACES:
        raise ValueError(f"Unknown finish_face {face!r}; expected one of "
                         f"{FINISH_FACES} (never guessed).")
    return face


@dataclass
class DetailPiece:
    sheet_no: str
    tag_no: str
    points: list                 # polygon points, mm, piece-local
    material: str = ""
    finish: str = ""
    th_mm: float = 0
    remarks: str = ""
    arcs: list = field(default_factory=list)  # [(center, radius)] mm
    # Phase 7: which face receives the finish treatment, shown by the
    # thick line beside that face in the section detail. Default is
    # the exposed/front face (Ahmed's convention); a non-front face is
    # only ever drawn when the piece data explicitly says so.
    # "none" = no finished face marked. Section profile is drawn
    # through the thickness T.
    finish_face: str = "front"
    include_section: bool = True
    # Phase 6 typical detail (Ahmed, 1 Jan 2027): one sheet may serve
    # several pieces of the same profile family at different sizes.
    # symbolic_dims holds the varying overall dimensions among
    # ("W", "H", "T"); their dimension/note text is the symbol, and the
    # actual W/H/T per piece live in its cutting-list row. Dimensions
    # constant across the family stay exact (e.g. R21: W symbolic,
    # H = 300 exact). edge_dim_texts optionally overrides per-edge
    # dimension text ("" = exact length, None = omit that dimension).
    typical: bool = False
    symbolic_dims: tuple = ()
    edge_dim_texts: tuple = ()
    family_tags: tuple = ()
    # Phase 15 (Ahmed): overall dimensions aligned to the ABB
    # rectangle axes (rotated dimension lines parallel to ABB
    # sides), values = ABB width/height, matching the cutting
    # list. abb_* may carry the exact ABB from the unsimplified
    # piece path so sheet text == cutting-list W/H exactly.
    abb_aligned: bool = False
    abb_w_mm: float = 0
    abb_h_mm: float = 0
    abb_angle_deg: float = 0


def export_detail_sheets_dxf(path: str, job: JobData, pieces: list,
                             logo_ship_name: str = "") -> dict:
    """One A4 detail sheet per special piece, side by side in model space.

    Owner logo (raster PNG/JPG) is placed top-right as an IMAGE entity
    replacing the sample Logo block; the DXF references the image file by
    relative name, so the caller must ship that file alongside the DXF/DWG
    in the output package. No logo -> blank space, never the sample logo.
    """
    if not pieces:
        raise ValueError("No special pieces: refusing to write an empty "
                         "detail-sheet file as success.")
    doc = ezdxf.new("R2013", setup=True)
    doc.units = units.MM
    doc.header["$INSUNITS"] = 4
    for layer in ("GAFY - 0.40", "GAFY - Dim", "GAFY - Anno - Text",
                  SECTION_HATCH_LAYER):
        if layer not in doc.layers:
            doc.layers.add(layer)
    if FINISH_LAYER not in doc.layers:
        finish_layer = doc.layers.add(FINISH_LAYER, color=2)
        finish_layer.dxf.lineweight = FINISH_LINEWEIGHT
    _define_border_blocks(doc, job)
    msp = doc.modelspace()

    logo_def = None
    logo_w = logo_h = 0.0
    ship_name = logo_ship_name or job.logo_filename or (
        os.path.basename(job.logo_path) if job.logo_path else "")
    if job.logo_path:
        px_w, px_h = _image_size_px(job.logo_path)
        # Fit into the sample logo slot (~28 x 12 mm top-right), keep aspect.
        logo_w = 28.0
        logo_h = logo_w * px_h / px_w
        if logo_h > 12.0:
            logo_h = 12.0
            logo_w = logo_h * px_w / px_h
        logo_def = doc.add_image_def(filename=ship_name, size_in_pixel=(px_w, px_h))

    sheet_pitch = 230.0  # mm between sheet origins
    dims_skipped = 0
    radius_dims = 0
    radius_dims_skipped = 0
    hatch_spacings = []
    for idx, piece in enumerate(pieces):
        ox = idx * sheet_pitch
        border_ref = msp.add_blockref("A4 Detail Sheet (Border)", (ox, 0))
        border_ref.add_auto_attribs({
            "SUBJECT": job.subject.strip(),
            "AREA": job.area.strip(),
            "SUBJECT-1": "",
            "PROJECT-TITLE": job.project.strip(),
            "LOCATION": job.building.strip(),
            "SUBJECT-2": "",
            "DATE": job.date.strip(),
            "LOCATION2": job.floor.strip(),
        })
        # Shrink over-long title-block values to fit their cells
        # (Phase 14: no text running into neighbouring cells).
        for attrib in border_ref.attribs:
            avail = {"SUBJECT": 48, "AREA": 48, "SUBJECT-1": 48,
                     "SUBJECT-2": 48, "PROJECT-TITLE": 38,
                     "LOCATION": 38, "LOCATION2": 38,
                     "DATE": 30}.get(attrib.dxf.tag, 62)
            text = attrib.dxf.text or ""
            if text and len(text) * 0.85 * attrib.dxf.height > avail:
                attrib.dxf.height = avail / (len(text) * 0.85)
        sheet_ref = msp.add_blockref("A4-Detail Sheet", (ox, 0))
        sheet_ref.add_auto_attribs({
            "SHEETNO": piece.sheet_no,
            "REVISION": job.revision.strip(),
            # Phase 16 (Ahmed): sheet number always; tag number
            # only for a special piece -- a typical detail sheet
            # carries NO tag number.
            "TAGNO": "" if piece.typical else (piece.tag_no or "-"),
        })
        if logo_def is not None:
            # Top-right slot, right-aligned at x=ox+192, top at y=276.
            msp.add_image(logo_def, insert=(ox + 192 - logo_w, 276 - logo_h),
                          size_in_units=(logo_w, logo_h),
                          dxfattribs={"layer": "GAFY - Border"})

        pts = [(float(p[0]), float(p[1])) for p in piece.points]
        if len(pts) < 3:
            raise ValueError(f"Detail piece {piece.sheet_no} has <3 points.")
        xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w <= 0 or h <= 0:
            raise ValueError(f"Detail piece {piece.sheet_no} is degenerate.")
        # Phase 14 layout (Ahmed real-AutoCAD feedback): reserve
        # dimension margins INSIDE the inner border (x -4..192,
        # y -13.5..238) and below the title block (labels/attribs
        # y >= 222). Nothing may cross the border or touch the
        # title block.
        corners, abb_w, abb_h, abb_ang = _min_area_rect(pts)
        if piece.abb_w_mm and piece.abb_h_mm:
            abb_w, abb_h = float(piece.abb_w_mm), float(piece.abb_h_mm)
            abb_ang = float(piece.abb_angle_deg)
        cx, cy = ox + 99, 153
        if piece.abb_aligned:
            # Phase 15 (Ahmed): plan oriented with its ABB; fit the
            # rotated ABB extents with margin for the rotated
            # overall dimensions parallel to the ABB sides.
            rad = math.radians(abb_ang)
            ext_w = abb_w * abs(math.cos(rad)) + abb_h * abs(math.sin(rad))
            ext_h = abb_w * abs(math.sin(rad)) + abb_h * abs(math.cos(rad))
            scale = min(140.0 / ext_w, 84.0 / ext_h)
            acx = sum(p[0] for p in corners) / 4
            acy = sum(p[1] for p in corners) / 4
            def tx(p):
                return (cx + (p[0] - acx) * scale,
                        cy + (p[1] - acy) * scale)
        else:
            scale = min(158.0 / w, 98.0 / h)
            def tx(p):
                return (cx + (p[0] - (min(xs) + max(xs)) / 2) * scale,
                        cy + (p[1] - (min(ys) + max(ys)) / 2) * scale)
        drawn = [tx(p) for p in pts]
        msp.add_lwpolyline(drawn, close=True,
                           dxfattribs={"layer": "GAFY - 0.40"})
        # Dashed ABB (minimum-waste rectangle), rotated.
        drawn_corners = [tx(p) for p in corners]
        msp.add_lwpolyline(drawn_corners, close=True,
                           dxfattribs={"layer": "GAFY - Dim",
                                       "linetype": "DASHED"})
        dimstyle = {"dimtxt": 3.0, "dimasz": 2.0}
        safe = (ox + 3, 90, ox + 189, 214)  # dims must stay inside
        # Phase 16 (Ahmed): no text-on-text overlap in the sheet.
        # Every dimension text / label registers its rendered bbox;
        # later dims try other placements or are skipped+counted.
        text_boxes = []
        line_segments = []  # dim/ABB lines text must not sit on

        def _rot_box(cx_, cy_, w_, h_, rot_deg):
            rad_ = math.radians(rot_deg or 0.0)
            ca_, sa_ = math.cos(rad_), math.sin(rad_)
            pts_ = [(cx_ + x * ca_ - y * sa_, cy_ + x * sa_ + y * ca_)
                    for x, y in ((-w_ / 2, -h_ / 2), (w_ / 2, -h_ / 2),
                                 (w_ / 2, h_ / 2), (-w_ / 2, h_ / 2))]
            return (min(q[0] for q in pts_), min(q[1] for q in pts_),
                    max(q[0] for q in pts_), max(q[1] for q in pts_))

        def _dim_text_box(ent):
            """Rendered MTEXT bbox of a DIMENSION's geometry block."""
            try:
                blk = doc.blocks.get(ent.dxf.geometry)
            except Exception:
                blk = None
            if blk is not None:
                for e_ in blk:
                    if e_.dxftype() == "MTEXT" and e_.text:
                        h_ = float(e_.dxf.char_height or 3.0)
                        return _rot_box(
                            e_.dxf.insert.x, e_.dxf.insert.y,
                            max(len(e_.text), 1) * h_ * 0.78, h_,
                            e_.dxf.get("rotation", 0.0))
            mid = ent.dxf.text_midpoint
            return _rot_box(mid.x, mid.y, 12.0, 3.0, 0.0)

        def _seg_hits_box(a, b, bb):
            def _in(q):
                return bb[0] <= q[0] <= bb[2] and bb[1] <= q[1] <= bb[3]
            if _in(a) or _in(b):
                return True
            def _cross(o, p_, q):
                return ((p_[0] - o[0]) * (q[1] - o[1])
                        - (p_[1] - o[1]) * (q[0] - o[0]))
            corners = [(bb[0], bb[1]), (bb[2], bb[1]),
                       (bb[2], bb[3]), (bb[0], bb[3])]
            for i in range(4):
                c, d_ = corners[i], corners[(i + 1) % 4]
                if ((_cross(a, b, c) > 0) != (_cross(a, b, d_) > 0)
                        and (_cross(c, d_, a) > 0)
                        != (_cross(c, d_, b) > 0)):
                    return True
            return False

        def _box_free(bb, margin=0.6):
            if not (safe[0] - 2 <= bb[0] and bb[2] <= safe[2] + 2
                    and 12 <= bb[1] and bb[3] <= safe[3] + 2):
                return False
            if not all(bb[2] + margin <= ob[0]
                       or ob[2] + margin <= bb[0]
                       or bb[3] + margin <= ob[1]
                       or ob[3] + margin <= bb[1]
                       for ob in text_boxes):
                return False
            # Phase 16 eyeball fix: dimension text must not sit
            # ON another dimension/ABB line either.
            inner = (bb[0] + 0.4, bb[1] + 0.4,
                     bb[2] - 0.4, bb[3] - 0.4)
            return not any(_seg_hits_box(a, b, inner)
                           for a, b in line_segments)

        def _register_dim(ent):
            text_boxes.append(_dim_text_box(ent))
            try:
                blk = doc.blocks.get(ent.dxf.geometry)
            except Exception:
                blk = None
            if blk is not None:
                for e_ in blk:
                    if e_.dxftype() == "LINE":
                        line_segments.append(
                            ((e_.dxf.start.x, e_.dxf.start.y),
                             (e_.dxf.end.x, e_.dxf.end.y)))

        def _delete_dim(ent):
            name = ent.dxf.get("geometry", "")
            msp.delete_entity(ent)
            if name:
                try:
                    doc.blocks.delete_block(name, safe=False)
                except Exception:
                    pass

        def _inside(x0, y0, x1, y1):
            return (safe[0] <= min(x0, x1) and max(x0, x1) <= safe[2]
                    and safe[1] <= min(y0, y1)
                    and max(y0, y1) <= safe[3])

        for i in range(4):
            line_segments.append((drawn_corners[i],
                                  drawn_corners[(i + 1) % 4]))
        if piece.abb_aligned:
            # Overall W/H dimensions ALIGNED to the ABB axes:
            # dimension lines parallel to the ABB sides (rotated
            # by abb_ang / abb_ang+90), offset outside the ABB,
            # values = ABB width/height = cutting-list W/H.
            # Real DIMENSION entities; offset tried until both
            # texts are inside the sheet and clear of each other.
            rad = math.radians(abb_ang)
            uax, uay = math.cos(rad), math.sin(rad)      # width axis
            vax, vay = -math.sin(rad), math.cos(rad)     # height axis
            c0, c1, c2, c3 = drawn_corners
            w_text = "W" if "W" in piece.symbolic_dims else f"{abb_w:.0f}"
            h_text = "H" if "H" in piece.symbolic_dims else f"{abb_h:.0f}"
            placed_overall = False
            for off in (8.0, 12.0, 16.0, 6.0, 20.0):
                w_mid = ((c0[0] + c1[0]) / 2 - vax * off,
                         (c0[1] + c1[1]) / 2 - vay * off)
                dw = msp.add_linear_dim(
                    base=w_mid, p1=c0, p2=c1, angle=abb_ang,
                    override=dimstyle, dxfattribs={"layer": "GAFY - Dim"})
                dw.set_text(w_text)
                dw.render()
                h_mid = ((c0[0] + c3[0]) / 2 - uax * off,
                         (c0[1] + c3[1]) / 2 - uay * off)
                dh = msp.add_linear_dim(
                    base=h_mid, p1=c0, p2=c3, angle=abb_ang + 90,
                    override=dimstyle, dxfattribs={"layer": "GAFY - Dim"})
                dh.set_text(h_text)
                dh.render()
                bw, bh = _dim_text_box(dw.dimension), _dim_text_box(dh.dimension)
                if _box_free(bw) and _box_free(bh) and (
                        bw[2] + 0.6 <= bh[0] or bh[2] + 0.6 <= bw[0]
                        or bw[3] + 0.6 <= bh[1] or bh[3] + 0.6 <= bw[1]):
                    _register_dim(dw.dimension)
                    _register_dim(dh.dimension)
                    placed_overall = True
                    break
                _delete_dim(dw.dimension)
                _delete_dim(dh.dimension)
            if not placed_overall:
                raise ValueError(
                    f"DETAIL_DIM_PLACEMENT: overall ABB dimensions "
                    f"for sheet {piece.sheet_no} cannot be placed "
                    f"inside the sheet without text overlap.")
        else:
            # Overall dimensions (real mm values via override text).
            d = msp.add_linear_dim(
                base=(cx - w * scale / 2, 96),
                p1=(cx - w * scale / 2, cy - h * scale / 2),
                p2=(cx + w * scale / 2, cy - h * scale / 2),
                angle=0, override=dimstyle,
                dxfattribs={"layer": "GAFY - Dim"})
            d.set_text("W" if "W" in piece.symbolic_dims else f"{w:.0f}")
            d.render()
            _register_dim(d.dimension)
            d = msp.add_linear_dim(
                base=(ox + 12, cy - h * scale / 2),
                p1=(cx - w * scale / 2, cy - h * scale / 2),
                p2=(cx - w * scale / 2, cy + h * scale / 2),
                angle=90, override=dimstyle,
                dxfattribs={"layer": "GAFY - Dim"})
            d.set_text("H" if "H" in piece.symbolic_dims else f"{h:.0f}")
            d.render()
            _register_dim(d.dimension)
        # Per-edge aligned dimensions: offset OUTWARD from the
        # piece centroid (signed distance; Phase 13 always offset
        # to one side), longest edges first, max 10, and only when
        # the whole dimension stays in the safe zone — otherwise
        # try inward, else skip and count it (never fly outside).
        edge_candidates = []
        for i in range(len(pts)):
            p1, p2 = pts[i], pts[(i + 1) % len(pts)]
            length = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
            override = (piece.edge_dim_texts[i]
                        if i < len(piece.edge_dim_texts) else "")
            if override is None:
                continue
            if length < 20 and not override:
                continue
            if piece.abb_aligned:
                # Duplicate of an overall ABB dimension: edge
                # parallel to an ABB axis with the ABB side length.
                eang = math.degrees(math.atan2(p2[1] - p1[1],
                                               p2[0] - p1[0])) % 180
                dang = abs((eang - abb_ang) % 180)
                dang = min(dang, 180 - dang)
                if not override and ((dang < 2
                                      and abs(length - abb_w) < 1)
                                     or (abs(dang - 90) < 2
                                         and abs(length - abb_h) < 1)):
                    continue
                # Edge lying on an ABB side: dimension inside so
                # it never collides with the overall ABB dims.
                rad = math.radians(abb_ang)
                acx = sum(p[0] for p in corners) / 4
                acy = sum(p[1] for p in corners) / 4
                def _uv(p):
                    return ((p[0] - acx) * math.cos(rad)
                            + (p[1] - acy) * math.sin(rad),
                            -(p[0] - acx) * math.sin(rad)
                            + (p[1] - acy) * math.cos(rad))
                u1, v1 = _uv(p1)
                u2, v2 = _uv(p2)
                tol_u = max(2.0, abb_w * 0.01)
                tol_v = max(2.0, abb_h * 0.01)
                bbox_side = (
                    (abs(abs(u1) - abb_w / 2) < tol_u
                     and abs(abs(u2) - abb_w / 2) < tol_u
                     and abs(u1 - u2) < tol_u)
                    or (abs(abs(v1) - abb_h / 2) < tol_v
                        and abs(abs(v2) - abb_h / 2) < tol_v
                        and abs(v1 - v2) < tol_v))
            else:
                if not override and (abs(length - w) < 1
                                     or abs(length - h) < 1):
                    continue  # overall W/H dims already state this
                bbox_side = (
                    (abs(p1[0] - p2[0]) < 1 and
                     (abs(p1[0] - min(xs)) < 1
                      or abs(p1[0] - max(xs)) < 1)) or
                    (abs(p1[1] - p2[1]) < 1 and
                     (abs(p1[1] - min(ys)) < 1
                      or abs(p1[1] - max(ys)) < 1)))
            d1, d2 = tx(p1), tx(p2)
            if math.hypot(d2[0] - d1[0], d2[1] - d1[1]) < 14:
                continue  # text would not fit the drawn edge
            edge_candidates.append((length, i, d1, d2, override,
                                    bbox_side))
        edge_candidates.sort(reverse=True)
        for (length, i, d1, d2, override,
                 bbox_side) in edge_candidates[:10]:
            ex, ey = d2[0] - d1[0], d2[1] - d1[1]
            elen = math.hypot(ex, ey) or 1.0
            # Left normal of edge direction = +distance side.
            nx, ny = -ey / elen, ex / elen
            mx, my = (d1[0] + d2[0]) / 2, (d1[1] + d2[1]) / 2
            outward = 1.0 if (mx - cx) * nx + (my - cy) * ny >= 0 \
                else -1.0
            if d2[0] < d1[0] - 0.01 or (abs(d2[0] - d1[0]) <= 0.01
                                         and d2[1] < d1[1]):
                d1, d2 = d2, d1
                nx, ny = -nx, -ny
            placed = False
            # Bbox-side edges dimension INSIDE the piece so they
            # never collide with the overall W/H dimensions.
            order = (-6.0 * outward, 6.0 * outward) if bbox_side \
                else (6.0 * outward, -6.0 * outward)
            for dist in (order[0], order[1],
                         order[0] * 1.8, order[1] * 1.8):
                ox_, oy_ = nx * dist, ny * dist
                if _inside(d1[0] + ox_, d1[1] + oy_,
                           d2[0] + ox_, d2[1] + oy_):
                    d = msp.add_aligned_dim(
                        p1=d1, p2=d2, distance=dist,
                        override=dimstyle,
                        dxfattribs={"layer": "GAFY - Dim"})
                    d.set_text(override if override
                               else f"{length:.0f}")
                    d.render()
                    bb = _dim_text_box(d.dimension)
                    if _box_free(bb):
                        _register_dim(d.dimension)
                        placed = True
                        break
                    _delete_dim(d.dimension)  # text would overlap
            if not placed:
                dims_skipped += 1
        # Phase 16 (Ahmed): curve dimensions are REAL standard
        # radius DIMENSION entities (dimtype 4, EZ_RADIUS style,
        # centre + point-on-arc defpoints) -- never exploded
        # lines with plain text. The centre may sit far off-sheet
        # (large radii); the dimension geometry block carries the
        # arrow on the arc and the R text outside it. Candidate
        # angles along the drawn arc are tried until the rendered
        # text is inside the sheet and clear of all other text.
        seen_radii = set()
        for center, radius in piece.arcs:
            rkey = round(radius)
            if rkey in seen_radii or len(seen_radii) >= 4:
                continue
            seen_radii.add(rkey)
            c_drawn = tx(center)
            r_drawn = radius * scale
            on_arc = [q for q in drawn
                      if abs(math.hypot(q[0] - c_drawn[0],
                                        q[1] - c_drawn[1])
                             - r_drawn) <= max(1.5, 0.02 * r_drawn)]
            if not on_arc:
                on_arc = [min(drawn, key=lambda q: abs(
                    math.hypot(q[0] - c_drawn[0], q[1] - c_drawn[1])
                    - r_drawn))]
            angs = sorted(math.degrees(math.atan2(
                q[1] - c_drawn[1], q[0] - c_drawn[0])) for q in on_arc)
            # Evenly spaced candidate angles along the arc, plus
            # small swings either side of each.
            # Candidate angles ONLY on the drawn arc itself --
            # the arrow must touch the curve, never float on the
            # circle extension beyond the arc span.
            if len(angs) > 25:
                idxs = [round(i * (len(angs) - 1) / 24)
                        for i in range(25)]
                cand = [angs[i] for i in sorted(set(idxs))]
            else:
                cand = list(angs)
            placed_r = False
            # Trial 1: standard outside text along the radius.
            # Trial 2: user-defined text location farther out /
            # swung sideways -- arrow stays on the arc (checked
            # against the drawn arc vertices), text moves clear.
            trials = [(ang, None) for ang in cand]
            for ang in cand[::max(1, len(cand) // 8)]:
                rad_a = math.radians(ang)
                ux_, uy_ = math.cos(rad_a), math.sin(rad_a)
                anchor = (c_drawn[0] + ux_ * r_drawn,
                          c_drawn[1] + uy_ * r_drawn)
                for dist in (14.0, 22.0, 32.0, 44.0):
                    for tang in (0.0, 12.0, -12.0, 24.0, -24.0):
                        loc = (anchor[0] + ux_ * dist - uy_ * tang,
                               anchor[1] + uy_ * dist + ux_ * tang)
                        # Arrow point for this location direction
                        vx_, vy_ = (loc[0] - c_drawn[0],
                                    loc[1] - c_drawn[1])
                        vn = math.hypot(vx_, vy_) or 1.0
                        arrow = (c_drawn[0] + vx_ / vn * r_drawn,
                                 c_drawn[1] + vy_ / vn * r_drawn)
                        if min(math.hypot(arrow[0] - q[0],
                                          arrow[1] - q[1])
                               for q in on_arc) > 6.0:
                            continue  # arrow would leave the arc
                        trials.append((ang, loc))
            for ang, loc in trials:
                kw = {}
                if loc is not None:
                    kw["location"] = loc
                d = msp.add_radius_dim(
                    center=c_drawn, radius=r_drawn, angle=ang,
                    override=dimstyle,
                    dxfattribs={"layer": "GAFY - Dim"}, **kw)
                d.set_text(f"R{radius:.0f}")
                d.render()
                bb = _dim_text_box(d.dimension)
                if _box_free(bb):
                    _register_dim(d.dimension)
                    radius_dims += 1
                    placed_r = True
                    break
                _delete_dim(d.dimension)
            if not placed_r:
                radius_dims_skipped += 1
        th_text = "T" if "T" in piece.symbolic_dims else (
            f"{piece.th_mm:g}" if piece.th_mm else MISSING)
        # --- Phase 7: section detail through thickness + thick
        # finish line beside the finished face (Ahmed's convention).
        # Section axis runs across W (front = bottom of profile,
        # back = top, as in R6/R10 SEC.-A); for a top/bottom-edge
        # finish the axis runs along H and that edge is the marked
        # end. Profile is the thickness rectangle: chamfer/bevel
        # profile data is not in the piece model, so none is invented.
        face = _norm_finish_face(piece.finish_face) or "front"
        section_drawn = False
        if piece.include_section:
            sec_len_mm = (abb_h if face in ("top", "bottom")
                          else abb_w) if piece.abb_aligned else (
                h if face in ("top", "bottom") else w)
            sec_len = min(sec_len_mm * scale, 140.0)
            # Drawn thickness floor 15 / cap 18 sheet-mm (Phase 17)
            # so the th/6 hatch spacing lands in the 2.5-3.5mm
            # band Ahmed's SECTION B shows; the section is a
            # schematic profile, the dimension text stays exact.
            th_drawn = max((piece.th_mm or 20) * scale, 15.0)
            th_drawn = min(th_drawn, 18.0)
            sx0, sx1 = cx - sec_len / 2, cx + sec_len / 2
            sy0, sy1 = 52.0, 52.0 + th_drawn   # sy0 = front side
            # Phase 16/17 (Ahmed): section filled with dense
            # diagonal hatch (ANSI31, angle -90) at spacing
            # th_drawn/6 clamped 2.5-3.5 sheet-mm -- NOT the
            # sample file's literal scale 20 (63.5mm spacing).
            # No backing layer / engraving is drawn: those belong
            # to Ahmed's specific SECTION B detail and are only
            # drawn when backing is specified in the job data
            # (no backing field exists yet -- future input).
            hatch_spacings.append(section_hatch_spacing(th_drawn))
            hatch = msp.add_hatch(
                dxfattribs={"layer": SECTION_HATCH_LAYER})
            hatch.set_pattern_fill(SECTION_HATCH_PATTERN,
                                   scale=section_hatch_scale(th_drawn),
                                   angle=SECTION_HATCH_ANGLE)
            hatch.paths.add_polyline_path(
                [(sx0, sy0), (sx1, sy0), (sx1, sy1), (sx0, sy1)],
                is_closed=True)
            # Centre the pattern on the section so every sheet
            # shows the hatch (pattern phase otherwise varies
            # with sheet offset and small sections can miss it).
            try:
                from ezdxf.math import Vec2 as _Vec2
                for _pl in hatch.pattern.lines:
                    _pl.base_point = _Vec2((sx0 + sx1) / 2,
                                           (sy0 + sy1) / 2)
            except Exception:
                pass
            msp.add_lwpolyline(
                [(sx0, sy0), (sx1, sy0), (sx1, sy1), (sx0, sy1)],
                close=True, dxfattribs={"layer": "GAFY - 0.40"})
            off = 2.5  # thick-line offset, sheet mm (Ahmed evidence)
            thick_pts = {
                # Phase 14 (Ahmed): finish on the front face ONLY;
                # the side edges (thickness) get NO finish, so the
                # thick line is one segment beside that face and
                # never wraps up the sides.
                "front": [(sx0, sy0 - off), (sx1, sy0 - off)],
                "back": [(sx0, sy1 + off), (sx1, sy1 + off)],
                "left": [(sx0 - off, sy0), (sx0 - off, sy1)],
                "right": [(sx1 + off, sy0), (sx1 + off, sy1)],
                # section along H: bottom edge = left end, top = right
                "bottom": [(sx0 - off, sy0), (sx0 - off, sy1)],
                "top": [(sx1 + off, sy0), (sx1 + off, sy1)],
                "none": [],
            }[face]
            if thick_pts:
                pl = msp.add_lwpolyline(
                    thick_pts, close=False,
                    dxfattribs={"layer": FINISH_LAYER,
                                "lineweight": FINISH_LINEWEIGHT})
                pl.dxf.const_width = 0.7
            # Thickness dimension on the section (symbolic T on
            # typical sheets where T varies).
            d = msp.add_linear_dim(
                base=(sx0 - 9, sy0), p1=(sx0, sy0), p2=(sx0, sy1),
                angle=90, override=dimstyle,
                dxfattribs={"layer": "GAFY - Dim"})
            d.set_text(th_text)
            d.render()
            _register_dim(d.dimension)
            # Phase 16 (Ahmed): minimal sheet text -- only the
            # sheet number and (special pieces) tag number in the
            # title block, plus this bare section label. No written
            # piece details; material/finish live in the cutting
            # list, finish face is the thick line itself.
            label_y = sy0 - off - 7 if face in ("front", "left", "right",
                                                "top", "bottom") \
                else sy1 + off + 4
            msp.add_text(
                "SEC.-A",
                dxfattribs={"layer": "GAFY - Anno - Text", "height": 3.0}
            ).set_placement((sx0, label_y))
            text_boxes.append((sx0, label_y, sx0 + 6 * 2.34,
                               label_y + 3.0))
            section_drawn = True
    # Strict gate (Phase 14): audit fixes = undefined references
    # AutoCAD may refuse; never ship them silently.
    aud = doc.audit()
    if aud.errors or aud.fixes:
        raise ValueError(
            "DETAIL_DXF_AUDIT: refusing to write detail sheets with "
            f"{len(aud.errors)} errors / {len(aud.fixes)} fixes: "
            + "; ".join(f.message for f in
                        (aud.errors + aud.fixes)[:5]))
    doc.saveas(path)
    return {"sheets": len(pieces), "dims_skipped_outside_sheet":
            dims_skipped, "radius_dimensions": radius_dims,
            "radius_dimensions_skipped": radius_dims_skipped,
            "section_hatch": (
                f"{SECTION_HATCH_PATTERN} angle "
                f"{SECTION_HATCH_ANGLE:g} spacing "
                + (f"{min(hatch_spacings):.2f}-"
                   f"{max(hatch_spacings):.2f} sheet-mm "
                   f"(drawn thickness/6, clamped "
                   f"{SECTION_HATCH_SPACING_MIN:g}-"
                   f"{SECTION_HATCH_SPACING_MAX:g})"
                   if hatch_spacings else "none")),
            "section_hatch_spacing_mm": (
                [round(s, 3) for s in hatch_spacings]),
            "typical_sheets": sum(1 for p in pieces if p.typical),
            "section_sheets": sum(1 for p in pieces if p.include_section),
            "logo": bool(logo_def),
            "logo_ship_name": ship_name if logo_def else "",
            "missing_fields": job.missing_fields()}


# --------------------------------------------------------------------------
# Phase 3: COS allowances + mirror-identical grouping (Ahmed, 1 Jan 2027)
# --------------------------------------------------------------------------

@dataclass
class CosConfig:
    """Cut-on-site allowances, explicit and configurable.

    Ahmed (clarified 1 Jan 2027): +20 mm is added to the WIDTH of END
    pieces (at the elevation/view boundary ends) as a site-installation
    allowance, remarked "width cut on site" (W-COS). Non-end pieces get
    no width allowance. Height: listed = drawn + 40 (= +50 over the
    300/600 nominal module; bottom row 310->350, niche strip 610->650).

    Golden reconciliation (D-G): A left end column drawn 550 -> listed
    570 (allowance NOT in drawn spacing). Every other W-COS end column
    is drawn == listed (580/423/443/453/270/180/575): the drafter
    already drew those at finished size, i.e. drawn spacing includes
    the +20. Adding +20 again would break 15+ golden rows, so callers
    flag drawn_includes_width_allowance for such columns; the remark
    W-COS is still written for end pieces either way.
    """
    width_allowance: float = 20.0
    height_allowance_over_drawn: float = 40.0
    height_allowance_nominal: float = 50.0


def cos_remarks(end_piece: bool = False, bottom_piece: bool = False) -> str:
    """Remark from position: end -> W-COS, bottom -> H-COS, both -> H/W-COS."""
    if end_piece and bottom_piece:
        return "H/W-COS"
    if end_piece:
        return "W-COS"
    if bottom_piece:
        return "H-COS"
    return "-"


def apply_cos(drawn_w, drawn_h, remarks, cfg: CosConfig = None,
              end_piece: bool = False,
              drawn_includes_width_allowance: bool = False,
              width_shortfall: bool = None):
    """Return (listed_w, listed_h).

    Width +20 only for end pieces whose drawn width does not already
    include the allowance. `width_shortfall` is the Phase 3 name for
    (end_piece and not drawn_includes_width_allowance); kept as alias.
    """
    cfg = cfg or CosConfig()
    w, h = float(drawn_w), float(drawn_h)
    r = (remarks or "-").upper()
    if width_shortfall is None:
        width_shortfall = end_piece and not drawn_includes_width_allowance
    if "W-COS" in r and width_shortfall:
        w += cfg.width_allowance
    if "H-COS" in r or "H/W-COS" in r:
        h += cfg.height_allowance_over_drawn
    return w, h


# --------------------------------------------------------------------------
# Phase 4: material identification — code legend AND hatch legend
# --------------------------------------------------------------------------

FINISH_WORDS = ("POLISHED", "HONED", "BRUSHED", "BUSH-HAMMERED",
                "BUSH HAMMERED", "SANDBLASTED", "SEMI-POLISHED", "FLAMED",
                "LEATHERED", "MATT", "MATTE")


@dataclass
class MaterialEntry:
    code: str = ""          # legend code letter, e.g. "A" (code route)
    material: str = ""
    finish: str = ""
    ref: str = ""           # e.g. "ST-14"
    th_mm: float = 0
    hatch_pattern: str = ""  # hatch-legend route key, e.g. "AR-SAND"

    @property
    def complete(self) -> bool:
        return bool(self.material.strip())


def parse_legend_material_text(text: str):
    """'SHELL REEF BEIGE BRUSHED' -> ('Shell Reef Beige', 'Brushed').
    'VOLAKAS FLOWER MARBLE' -> ('Volakas Flower', ''): no finish word in
    legend text means finish is NOT guessed here (caller/owner supplies).
    """
    t = " ".join((text or "").strip().upper().split())
    finish = ""
    for fw in FINISH_WORDS:
        if t.endswith(" " + fw):
            finish = fw.title()
            t = t[: -len(fw)].strip()
            break
    if t.endswith(" MARBLE"):
        t = t[: -len(" MARBLE")].strip()
    return t.title(), finish


def resolve_material(code: str = "", hatch_pattern: str = "",
                     code_legend: dict = None, hatch_legend: dict = None):
    """Piece material via circled-letter code first, then hatch pattern.

    Ahmed 1 Jan 2027: legend may be by CODE (A/B/C... mapped to a
    material; same letter in a circle on a piece marks its material)
    or by hatch. No code/hatch match -> None (caller writes
    MISSING_FIELD); never guessed.
    """
    code = (code or "").strip().upper()
    if code and code_legend and code in code_legend:
        return code_legend[code]
    pat = (hatch_pattern or "").strip().upper()
    if pat and hatch_legend:
        for key, entry in hatch_legend.items():
            if key.strip().upper() == pat:
                return entry
    return None


def assign_elevation_material(codes_in_elevation, piece_code: str = ""):
    """Elevation-level code assignment (Ahmed, 1 Jan 2027).

    The circled code is NOT on every piece: it appears once or 2-3
    times per elevation at the draftsman's discretion, and that means
    the WHOLE elevation follows that material code. So:
    - piece-level code evidence (code on/in that piece's zone) wins;
    - else one distinct code in the elevation -> all pieces get it;
    - else multiple distinct codes -> (None, flag) do not guess zones;
      caller must use hatch/piece-level evidence or flag for Ahmed.
    Returns (code_or_None, flag_str).
    """
    piece_code = (piece_code or "").strip().upper()
    if piece_code:
        return piece_code, "piece-level code evidence"
    distinct = sorted(set(c.strip().upper() for c in codes_in_elevation if c))
    if len(distinct) == 1:
        return distinct[0], "elevation-level: single code, whole elevation"
    if not distinct:
        return None, "MISSING_FIELD: no material code in elevation"
    return None, (f"FLAG: multiple material codes {distinct} in one "
                  "elevation; zones not guessed")


def mirror_key(points, tol=1.0):
    """Canonical key identical for mirror/rotated/translated copies.

    Ahmed 1 Jan 2027: mirror pieces ARE identical (same tag); ABB
    rotation is allowed. Key = sorted edge lengths + sorted pairwise
    distances (rounded to tol), invariant under reflection/rotation.
    """
    pts = [(float(p[0]), float(p[1])) for p in points]
    if len(pts) < 3:
        raise ValueError("mirror_key needs >=3 points")
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    rel = [(x - cx, y - cy) for x, y in pts]
    dists = []
    for i in range(len(rel)):
        for j in range(i + 1, len(rel)):
            dists.append(round(math.hypot(rel[i][0] - rel[j][0],
                                          rel[i][1] - rel[j][1]) / tol))
    edges = [round(math.hypot(pts[(i + 1) % len(pts)][0] - pts[i][0],
                              pts[(i + 1) % len(pts)][1] - pts[i][1]) / tol)
             for i in range(len(pts))]
    return (len(pts), tuple(sorted(edges)), tuple(sorted(dists)))


# --------------------------------------------------------------------------
# Phase 5: arch-row special piece listed width (R21/R21A type)
# --------------------------------------------------------------------------
# Evidence (Fitness Elevation-D, golden group G): the detail profile
# (R21/R21A, mirror-identical) is generic -- top dim text is 'W', profile
# bbox 354x300, arc R370 -- yet listed widths differ per side, so listed W
# comes from elevation context, not the detail shape alone. Front-face
# boundary bbox in the elevation (top joint line / outer arch R400 at the
# top joint y=2430): left 427 (joint line 225.5->652.5), right 329
# (1470.5 - arch x 1141.2). Listed W = boundary bbox + 90 on BOTH sides
# (427+90, 329+90). The +90 is a return/band allowance over the front
# face (consistent with lining depth 145 - strip 50 - joint 5 = 90; the
# exact physical decomposition is inferred, not proven -- see Phase 5
# report). It is therefore a configurable allowance, never a hardcoded
# listed width. Other R21/R21A rows in the reference list (250..432) are consistent
# with varying boundary bbox + a constant allowance.

@dataclass
class ArchSpecialConfig:
    return_allowance: float = 90.0  # mm over front-face boundary bbox


def arch_special_listed_width(boundary_bbox_w, cfg: ArchSpecialConfig = None):
    """Listed W for an arch-row special piece = boundary bbox + allowance."""
    cfg = cfg or ArchSpecialConfig()
    return round(float(boundary_bbox_w) + cfg.return_allowance)


# --------------------------------------------------------------------------
# Phase 6: TYPICAL detail sheets with symbolic W/H/T (Ahmed, 1 Jan 2027)
# --------------------------------------------------------------------------
# General rule for any customer / new job: a detail sheet may be a
# TYPICAL detail serving several pieces of the same profile family at
# different dimensions. The sheet then carries symbolic dimensions
# W = width, H = height, T = thickness instead of exact numbers, to
# reduce the number of detail sheets; the actual W/H/T of each piece
# are in its cutting-list row, which references the typical sheet.
# Several cutting-list rows therefore point at the same sheet number.
# A dimension constant across the family stays exact (evidence: R21 /
# R21A in the Fitness ALL file -- top dim text literally "W", H = 300
# exact). A shape with no family mate keeps a fully exact sheet.
# Mirror pieces are the same family (Ahmed, 1 Jan 2027).
#
# This planner is for NEW jobs. It does not renumber or regroup an
# existing package: the golden D-G package (42 rows / 135 pcs, refs
# R6..R22A) is produced by the direct export path above, unchanged.

import re as _re

SYMBOLIC_DIM_SYMBOLS = ("W", "H", "T")


def _piece_wh(piece):
    pts = [(float(p[0]), float(p[1])) for p in piece.points]
    if len(pts) < 3:
        raise ValueError(f"Detail piece {piece.sheet_no} has <3 points.")
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    w, h = max(xs) - min(xs), max(ys) - min(ys)
    if w <= 0 or h <= 0:
        raise ValueError(f"Detail piece {piece.sheet_no} is degenerate.")
    return pts, w, h


def _point_variants(pts):
    """Identity / mirror-x / mirror-y / both, each also reversed.

    Mirror = same family, so all of these are the same profile.
    """
    xs = [p[0] for p in pts]; ys = [p[1] for p in pts]
    mx, my = min(xs) + max(xs), min(ys) + max(ys)
    variants = []
    for fx, fy in ((False, False), (True, False), (False, True), (True, True)):
        v = [((mx - x) if fx else x, (my - y) if fy else y) for x, y in pts]
        variants.append(v)
        variants.append(list(reversed(v)))
    return variants


def _direction_signs(pts):
    """Per-edge direction sign pattern, e.g. ((1,0),(0,1),(-1,0),...).

    Topology of the profile ignoring overall size and exact slope:
    an L, trapezoid or arch-row special keeps its sign pattern when
    W and/or H change. Exact angles are deliberately not in the key --
    they change when only W varies (the R21 typical case).
    """
    signs = []
    for i in range(len(pts)):
        x1, y1 = pts[i]; x2, y2 = pts[(i + 1) % len(pts)]
        signs.append(((x2 > x1 + 0.5) - (x2 < x1 - 0.5),
                      (y2 > y1 + 0.5) - (y2 < y1 - 0.5)))
    return tuple(signs)


def profile_family_key(piece):
    """Family key: same profile shape ignoring overall W/H/T size.

    Vertex count + canonical (mirror/reversal/rotation-invariant)
    direction-sign sequence + arc radii. Arc radius stays in the key:
    a different radius is a different profile unless Ahmed says the
    radius is symbolic too -- never guessed.
    """
    pts, _, _ = _piece_wh(piece)
    best = None
    for variant in _point_variants(pts):
        signs = _direction_signs(variant)
        for shift in range(len(signs)):
            cand = signs[shift:] + signs[:shift]
            if best is None or cand < best:
                best = cand
    radii = tuple(sorted(round(float(r)) for _, r in piece.arcs))
    return (len(pts), best, radii)


def _aligned_edge_lengths(rep_pts, piece):
    """Edge lengths of `piece` aligned to representative edge order.

    Tries every mirror/reversal variant and cyclic shift, keeping the
    alignment whose direction signs match the representative and whose
    normalised points lie closest to it. Returns None if no variant
    matches the representative topology.
    """
    rep_signs = _direction_signs(rep_pts)
    rw = max(p[0] for p in rep_pts) - min(p[0] for p in rep_pts)
    rh = max(p[1] for p in rep_pts) - min(p[1] for p in rep_pts)
    rx0 = min(p[0] for p in rep_pts); ry0 = min(p[1] for p in rep_pts)
    rep_norm = [((x - rx0) / rw, (y - ry0) / rh) for x, y in rep_pts]
    pts, w, h = _piece_wh(piece)
    best = None
    for variant in _point_variants(pts):
        signs = _direction_signs(variant)
        for shift in range(len(signs)):
            if signs[shift:] + signs[:shift] != rep_signs:
                continue
            aligned = variant[shift:] + variant[:shift]
            ax0 = min(p[0] for p in aligned); ay0 = min(p[1] for p in aligned)
            dev = max(abs((x - ax0) / w - nx) + abs((y - ay0) / h - ny)
                      for (x, y), (nx, ny) in zip(aligned, rep_norm))
            if best is None or dev < best[0]:
                lengths = [math.hypot(aligned[(i + 1) % len(aligned)][0] - aligned[i][0],
                                      aligned[(i + 1) % len(aligned)][1] - aligned[i][1])
                           for i in range(len(aligned))]
                best = (dev, lengths)
    return best[1] if best else None


def _edge_rule(lengths, widths, heights, prefer="W"):
    """How one edge dimension reads on a typical sheet, or None.

    Constant across the family -> exact number. Varying but a fixed
    ratio of W (or H) -> "W" / "0.50W" style symbolic text. Anything
    else -> None: the typical sheet could not describe that edge from
    the cutting-list W/H/T, so such pieces must not share a sheet.
    """
    if max(lengths) - min(lengths) <= 1.0:
        return f"{lengths[0]:.0f}"
    ordered = (("W", widths), ("H", heights)) if prefer == "W" else \
        (("H", heights), ("W", widths))
    for symbol, dims in ordered:
        if max(dims) - min(dims) <= 0.5:
            continue
        ratios = [length / dim for length, dim in zip(lengths, dims)]
        if max(ratios) - min(ratios) <= 0.02 * max(ratios):
            ratio = sum(ratios) / len(ratios)
            return symbol if abs(ratio - 1.0) < 0.005 else f"{ratio:.2f}{symbol}"
    return None


def _family_edge_texts(members):
    """Per-edge dimension texts for a family, or None if incompatible."""
    rep_pts, _, _ = _piece_wh(members[0])
    aligned, widths, heights = [], [], []
    for piece in members:
        lengths = _aligned_edge_lengths(rep_pts, piece)
        if lengths is None:
            return None
        _, w, h = _piece_wh(piece)
        aligned.append(lengths); widths.append(w); heights.append(h)
    texts = []
    for i in range(len(rep_pts)):
        x1, y1 = rep_pts[i]; x2, y2 = rep_pts[(i + 1) % len(rep_pts)]
        # Horizontal edge reads in W, vertical in H, diagonal either.
        prefer = "H" if abs(y2 - y1) > abs(x2 - x1) else "W"
        text = _edge_rule([a[i] for a in aligned], widths, heights, prefer)
        if text is None:
            return None
        texts.append(text)
    return tuple(texts)


@dataclass
class DetailPlan:
    """Planned detail sheets for a new job.

    sheets: DetailPiece list to pass to export_detail_sheets_dxf.
    sheet_no_by_index: sheet number for each input piece, in input
    order -- write it into that piece's cutting-list row
    (details_sheet). Several rows sharing one number = typical detail.
    families: audit info per sheet (tags, sizes, symbolic dims).
    """
    sheets: list = field(default_factory=list)
    sheet_no_by_index: list = field(default_factory=list)
    families: list = field(default_factory=list)


def plan_detail_sheets(pieces, prefix: str = "R", start: int = 1) -> DetailPlan:
    """Group specials into profile families; one sheet per family.

    Family of >=2 pieces whose W/H/T are not all identical -> TYPICAL
    sheet: varying overall dimensions symbolic (W/H/T), constant ones
    exact, actual sizes per cutting-list row. Family of identical
    pieces -> one exact sheet. Unique shape -> its own exact sheet.
    Pieces whose edges cannot be expressed from W/H/T (see _edge_rule)
    are split into separate exact sheets rather than sharing a typical
    sheet that would misdescribe them.
    """
    if not pieces:
        raise ValueError("No special pieces to plan detail sheets for.")
    buckets = {}
    for idx, piece in enumerate(pieces):
        # Phase 7: the thick finish line in the section encodes the
        # finished FACE, so pieces with different finish faces must
        # never share a typical sheet (it would mark the wrong face
        # for some rows) -- split by face, like the edge safety split.
        # Differing finish NAMES within one face keep the Phase 6
        # rule: sheet finish blank, actual finish per cutting row.
        key = (profile_family_key(piece),
               _norm_finish_face(piece.finish_face) or "front")
        buckets.setdefault(key, []).append(idx)
    # Greedy split inside each topology bucket by edge compatibility.
    groups = []
    for indices in buckets.values():
        remaining = list(indices)
        while remaining:
            group = [remaining.pop(0)]
            for idx in list(remaining):
                trial = [pieces[i] for i in group + [idx]]
                if _family_edge_texts(trial) is not None:
                    group.append(idx); remaining.remove(idx)
            groups.append(sorted(group))
    groups.sort(key=lambda g: g[0])  # stable sheet order = first appearance

    plan = DetailPlan(sheet_no_by_index=[""] * len(pieces))
    for n, group in enumerate(groups):
        sheet_no = f"{prefix}{start + n}"
        members = [pieces[i] for i in group]
        sizes = []
        for piece in members:
            _, w, h = _piece_wh(piece)
            sizes.append((round(w, 1), round(h, 1), float(piece.th_mm or 0)))
        varying = tuple(sym for sym, vals in
                        zip(SYMBOLIC_DIM_SYMBOLS, zip(*sizes))
                        if max(vals) - min(vals) > 0.5)
        typical = len(members) > 1 and bool(varying)
        rep = members[0]
        materials = {p.material for p in members}
        finishes = {p.finish for p in members}
        sheet = DetailPiece(
            sheet_no=sheet_no,
            tag_no=rep.tag_no if len(members) == 1 else "/".join(
                p.tag_no for p in members if p.tag_no),
            points=list(rep.points),
            # Material/finish on the sheet only when common to the
            # family; otherwise blank -> MISSING_FIELD note, actual
            # values stay in each cutting-list row. Never guessed.
            material=rep.material if len(materials) == 1 else "",
            finish=rep.finish if len(finishes) == 1 else "",
            finish_face=_norm_finish_face(rep.finish_face) or "front",
            th_mm=rep.th_mm,
            remarks=rep.remarks if len(members) == 1 else "",
            arcs=list(rep.arcs),
            typical=typical,
            symbolic_dims=varying if typical else (),
            edge_dim_texts=_family_edge_texts(members) if typical else (),
            family_tags=tuple(p.tag_no for p in members),
        )
        plan.sheets.append(sheet)
        for idx in group:
            plan.sheet_no_by_index[idx] = sheet_no
        plan.families.append({
            "sheet_no": sheet_no, "typical": typical,
            "symbolic_dims": list(sheet.symbolic_dims),
            "tags": [p.tag_no for p in members],
            "sizes_w_h_t": sizes,
        })
    return plan


def assign_detail_refs(rows, plan: DetailPlan) -> list:
    """Write planned sheet numbers into cutting-list rows.

    rows must align 1:1 with the pieces given to plan_detail_sheets.
    Multiple rows receiving the same number is the typical-detail case.
    """
    if len(rows) != len(plan.sheet_no_by_index):
        raise ValueError("Rows and planned pieces are not aligned 1:1.")
    for row, sheet_no in zip(rows, plan.sheet_no_by_index):
        row.details_sheet = sheet_no
    return rows


def plan_detail_sheets_for_cutting_rows(rows, pieces_by_tag,
                                        finish_face: str = "front"):
    """Phase 9 Path 2 wiring: plan typical/exact sheets for grouped rows.

    rows: CuttingRow list (one row per tag). pieces_by_tag: mapping of
    tag -> representative DetailPiece for the SPECIAL tags only
    (standard rectangles get no detail sheet, Ahmed's rule).
    finish_face is the explicitly selected finished face for this job
    (front default; a non-front face only when the user selected it --
    never guessed). It is applied to every special piece, so the
    section thick finish line marks that face; plan_detail_sheets
    still splits families if faces ever differ per piece.

    Mutates rows in place: special rows receive their planned sheet
    number (several rows sharing one number = typical detail with
    symbolic W/H/T, actual sizes stay in each row); non-special rows
    keep "-". Returns the DetailPlan, or None when there are no
    special pieces (caller then exports the explicit no-specials DXF).
    """
    face = _norm_finish_face(finish_face) or "front"
    special_rows, special_pieces = [], []
    for row in rows:
        piece = pieces_by_tag.get(str(row.tag))
        if piece is None:
            if str(row.details_sheet or "-") in ("", "PENDING"):
                row.details_sheet = "-"
            continue
        special_rows.append(row)
        special_pieces.append(replace(piece, finish_face=face,
                                      include_section=True))
    if not special_pieces:
        return None
    plan = plan_detail_sheets(special_pieces)
    assign_detail_refs(special_rows, plan)
    return plan


# --- Parser side: symbolic dims in an INPUT detail sheet ---------------
# Reading a customer's/Ahmed's detail sheet, a dimension whose override
# text is W, H or T is a TYPICAL dimension: the value comes from the
# cutting-list row referencing the sheet. It is neither an exact
# measurement nor a missing field, and must never be read as either.

_DIM_FORMAT_CODE = _re.compile(r"\\[A-Za-z][^;]*;|%%[A-Za-z]|[{}\\]")
_SYMBOLIC_DIM = _re.compile(r"^(\d+(?:\.\d+)?)?\s*([WHT])$")
_NUMERIC_DIM = _re.compile(r"^[Rr]?\s*(\d+(?:\.\d+)?)$")


def classify_dimension_text(text):
    """Classify one DIMENSION override text from an input detail sheet.

    Returns dict(kind, symbol, value): kind is "symbolic" (W/H/T,
    typical detail), "exact" (numeric override or "<>" = measured
    value in DXF), or "missing" (empty/unrecognised -> flag, never
    guessed).
    """
    cleaned = _DIM_FORMAT_CODE.sub("", str(text or "")).strip().upper()
    if cleaned in ("", "<>"):
        # "<>" in DXF means: display the measured value -> exact.
        return {"kind": "exact" if cleaned else "missing",
                "symbol": None, "value": None}
    m = _SYMBOLIC_DIM.match(cleaned)
    if m:
        return {"kind": "symbolic", "symbol": m.group(2),
                "value": float(m.group(1)) if m.group(1) else 1.0}
    m = _NUMERIC_DIM.match(cleaned)
    if m:
        return {"kind": "exact", "symbol": None, "value": float(m.group(1))}
    return {"kind": "missing", "symbol": None, "value": None}


def parse_detail_dimensions(dim_texts):
    """Summarise an input detail sheet's dimension texts.

    typical=True when any dimension is symbolic W/H/T; those symbols
    are reported, not treated as missing or as exact values. Exact
    numeric values are listed separately; unrecognised texts are
    listed as missing for flagging.
    """
    symbolic, exact, missing = [], [], []
    for text in dim_texts or []:
        c = classify_dimension_text(text)
        if c["kind"] == "symbolic":
            symbolic.append(c["symbol"])
        elif c["kind"] == "exact":
            if c["value"] is not None:
                exact.append(c["value"])
        else:
            missing.append(text)
    return {"typical": bool(symbolic),
            "symbolic_dims": sorted(set(symbolic)),
            "exact_values": exact,
            "missing_texts": missing}


# --- Parser side: thick finish line in an INPUT section detail -------
# Ahmed (1 Jan 2027): the finished face is shown in the section detail
# by a THICK line beside the face that receives the finish treatment
# named in the shop drawing / cutting list. Evidence (Fitness ALL):
# open LWPOLYLINE, const_width 1.0 model units, layer "GAFY - 0.25",
# offset outside the section profile, wrapping the front face + edge
# returns and stopping at the back corners. No thick line (e.g.
# R21/R22) => finished face UNKNOWN (MISSING_FIELD), never assumed
# to be the front face on the reading side.

def _entity_points(e):
    t = e.dxftype()
    if t == "LINE":
        return [(e.dxf.start.x, e.dxf.start.y), (e.dxf.end.x, e.dxf.end.y)]
    if t == "LWPOLYLINE":
        return [(float(x), float(y)) for x, y in e.get_points("xy")]
    return []


def is_thick_finish_entity(e) -> bool:
    """Thick-line test for an input DXF entity.

    Heavy explicit lineweight (>= 0.50 mm), heavy polyline width
    (const/vertex width >= 0.5 model units -- Ahmed's sheets use
    1.0), or our own GAFY-FINISH layer. A pen-named layer alone
    (e.g. "GAFY - 0.25") is NOT enough without the width, since
    layer naming is office-specific.
    """
    if e.dxftype() not in ("LINE", "LWPOLYLINE"):
        return False
    if e.dxf.hasattr("layer") and e.dxf.layer == FINISH_LAYER:
        return True
    lw = e.dxf.lineweight if e.dxf.hasattr("lineweight") else None
    if lw is not None and lw >= 50:
        return True
    if e.dxftype() == "LWPOLYLINE":
        if e.dxf.hasattr("const_width") and (e.dxf.const_width or 0) >= 0.5:
            return True
        for p in e.get_points("xyseb"):
            if max(p[2] or 0, p[3] or 0) >= 0.5:
                return True
    return False


def parse_section_finish_face(thick_polylines, profile_bbox,
                              orientation="horizontal", tol=None):
    """Which face(s) a section's thick line marks.

    thick_polylines: list of point lists (the thick lines, same
    coordinate system as profile_bbox=(xmin, ymin, xmax, ymax), the
    section profile through the thickness).
    orientation "horizontal": section axis across W, thickness
    vertical, front = bottom side, back = top (R6/R10 SEC.-A).
    orientation "vertical": thickness horizontal, front = right
    side, back = left (R14 SEC.-A).
    A bbox side counts as marked when a thick segment runs parallel
    beside it (within tol) and
    overlaps at least half that side's span -- chamfer segments of
    the wrapping line therefore do not create false faces. Default
    tol covers Ahmed's offset (2.5 sheet-mm beside a 10 sheet-mm
    thick profile, ~25% of thickness).
    Returns dict(finished_face, faces_marked, status): status "ok"
    with the primary face (front/back preferred over edge returns,
    then longest marked side), or "missing" / MISSING_FIELD when no
    thick line marks any side -- never assumed.
    """
    xmin, ymin, xmax, ymax = (float(v) for v in profile_bbox)
    pw, ph = xmax - xmin, ymax - ymin
    if pw <= 0 or ph <= 0:
        raise ValueError("Degenerate section profile bbox.")
    if tol is None:
        tol = 0.35 * min(pw, ph) + 0.5
    sides = {  # side -> (axis, fixed coord, span lo, span hi)
        "bottom": ("h", ymin, xmin, xmax), "top": ("h", ymax, xmin, xmax),
        "left": ("v", xmin, ymin, ymax), "right": ("v", xmax, ymin, ymax),
    }
    marked = {}
    for pts in thick_polylines or []:
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            seg_len = math.hypot(x2 - x1, y2 - y1)
            if seg_len <= 0:
                continue
            for side, (axis, fixed, lo, hi) in sides.items():
                if axis == "h" and abs(y2 - y1) <= 0.25 * seg_len:
                    if abs((y1 + y2) / 2 - fixed) > tol:
                        continue
                    overlap = min(max(x1, x2), hi) - max(min(x1, x2), lo)
                elif axis == "v" and abs(x2 - x1) <= 0.25 * seg_len:
                    if abs((x1 + x2) / 2 - fixed) > tol:
                        continue
                    overlap = min(max(y1, y2), hi) - max(min(y1, y2), lo)
                else:
                    continue
                if overlap >= 0.5 * (hi - lo):
                    marked[side] = max(marked.get(side, 0), overlap)
    if not marked:
        return {"finished_face": None, "faces_marked": [],
                "status": MISSING}
    face_of_side = ({"bottom": "front", "top": "back",
                     "left": "left", "right": "right"}
                    if orientation == "horizontal" else
                    {"right": "front", "left": "back",
                     "top": "top", "bottom": "bottom"})
    faces = [face_of_side[s] for s in marked]
    primary = None
    for cand in ("front", "back"):
        if cand in faces:
            primary = cand
            break
    if primary is None:
        primary = face_of_side[max(marked, key=marked.get)]
    return {"finished_face": primary,
            "faces_marked": sorted(set(faces)), "status": "ok"}


def parse_detail_sheet_finish(entities, profile_bbox,
                              orientation="horizontal", tol=None):
    """Finished face from raw input DXF entities + section bbox.

    Filters thick finish entities, then parse_section_finish_face.
    Absence of a thick line => MISSING_FIELD, not front-by-default:
    the front default is a GENERATION convention only.
    """
    thick = [_entity_points(e) for e in entities or []
             if is_thick_finish_entity(e)]
    thick = [p for p in thick if len(p) >= 2]
    result = parse_section_finish_face(thick, profile_bbox,
                                       orientation, tol)
    result["thick_lines"] = len(thick)
    return result
