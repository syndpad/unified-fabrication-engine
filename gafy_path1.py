"""Gafy AI Engine Path 1: dimensioned 2D -> 3D (Phase 12, v1).

Honest scope: prismatic extrusion of closed 2D profiles.
Inputs are either
  * a DXF whose model space holds closed profiles (LWPOLYLINE /
    POLYLINE closed, CIRCLE; bulge arcs flattened), or
  * explicit manual profile dimensions (rectangle / L-shape / circle).
Image / sketch / photo uploads are reference only: geometry is NEVER
inferred from image pixels. Without a DXF profile or explicit entered
dimensions the job blocks with NEEDS_PROFILE. Missing required fields
block with MISSING_FIELD; nothing is guessed.

Outputs per job: assembled binary STL, per-piece binary STL, assembled
3D DXF (MESH entities, opens in AutoCAD; Save-As DWG there -- true DWG
writing is not available in the deployed Streamlit cloud, and DXF
content is never disguised with a .dwg extension), per-piece 3D DXF,
detail-sheets DXF (assembled sheet + per-piece dimensioned sheets),
cutting-list XLSX in the same format as Path 2, audit JSON, ZIP bundle.

Sculptural / lofted / freeform shapes are out of v1 scope and are
flagged for the manual route, never approximated silently.
"""
from __future__ import annotations

import io
import json
import math
import os
import struct
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass, field

import ezdxf
from ezdxf import units

from gafy_format_outputs import (CuttingGroup, CuttingRow, DetailPiece,
                                 JobData, export_cutting_list_excel,
                                 export_detail_sheets_dxf)

MISSING = "MISSING_FIELD"
ARC_TOL_MM = 0.5          # max sagitta when flattening arcs/bulges
LAYOUT_GAP_MM = 50.0      # gap between laid-out manual/copied pieces
REQUIRED_JOB_FIELDS = ("workshop_name", "project", "client", "list_no",
                       "date")
UNIT_SCALE_TO_MM = {1: 25.4, 2: 304.8, 4: 1.0, 5: 10.0, 6: 1000.0,
                    7: 1e6, 8: 2.54e-5, 9: 0.0254, 10: 914.4,
                    11: 1e-7, 12: 1e-6, 13: 0.001, 14: 100.0,
                    15: 10000.0, 16: 100000.0, 17: 1e9, 18: 1.496e14,
                    19: 3.086e19, 20: 3.086e22, 21: 63360.0}


class Path1Error(ValueError):
    """Generation blocked; message is shown to the user as-is."""


class MissingFieldError(Path1Error):
    def __init__(self, fields):
        self.fields = list(fields)
        super().__init__(
            f"{MISSING}: required field(s) missing: "
            + ", ".join(self.fields)
            + ". Fill them in; nothing was guessed.")


class NeedsProfileError(Path1Error):
    def __init__(self, detail=""):
        super().__init__(
            "NEEDS_PROFILE: no DXF closed profile and no explicit "
            "entered profile dimensions. Geometry is never inferred "
            "from image/sketch pixels. " + detail)


@dataclass
class Profile:
    points: tuple          # ((x, y), ...) mm, CCW, no repeated last pt
    source: str = "manual"
    qty: int = 1

    @property
    def bbox(self):
        xs = [p[0] for p in self.points]
        ys = [p[1] for p in self.points]
        return min(xs), min(ys), max(xs), max(ys)

    @property
    def w_mm(self):
        x0, _, x1, _ = self.bbox
        return x1 - x0

    @property
    def h_mm(self):
        _, y0, _, y1 = self.bbox
        return y1 - y0

    @property
    def area_mm2(self):
        return abs(_signed_area(self.points))


# ----------------------------------------------------------------------
# Polygon helpers
# ----------------------------------------------------------------------

def _signed_area(pts):
    return 0.5 * sum(pts[i][0] * pts[(i + 1) % len(pts)][1]
                     - pts[(i + 1) % len(pts)][0] * pts[i][1]
                     for i in range(len(pts)))


def _clean_points(pts, source):
    out = []
    for p in pts:
        q = (float(p[0]), float(p[1]))
        if not out or math.hypot(q[0] - out[-1][0],
                                 q[1] - out[-1][1]) > 1e-9:
            out.append(q)
    if len(out) > 1 and math.hypot(out[0][0] - out[-1][0],
                                   out[0][1] - out[-1][1]) <= 1e-9:
        out.pop()
    if len(out) < 3:
        raise Path1Error(f"OPEN_PROFILE/DEGENERATE: {source} has "
                         f"{len(out)} distinct point(s); a closed "
                         "profile needs at least 3.")
    if abs(_signed_area(out)) < 1e-6:
        raise Path1Error(f"DEGENERATE_PROFILE: {source} encloses "
                         "zero area.")
    _assert_simple(out, source)
    if _signed_area(out) < 0:
        out.reverse()
    return tuple(out)


def _seg_intersect(a, b, c, d):
    def orient(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)
    o1, o2, o3, o4 = (orient(a, b, c), orient(a, b, d),
                      orient(c, d, a), orient(c, d, b))
    return o1 != o2 and o3 != o4 and 0 not in (o1, o2, o3, o4)


def _assert_simple(pts, source):
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        for j in range(i + 1, n):
            if abs(i - j) <= 1 or (i == 0 and j == n - 1):
                continue
            c, d = pts[j], pts[(j + 1) % n]
            if _seg_intersect(a, b, c, d):
                raise Path1Error(
                    f"SELF_INTERSECTING_PROFILE: {source} edges {i} "
                    f"and {j} cross; fix the profile, nothing guessed.")


def _canonical_key(pts):
    """Shape identity up to translation/rotation/reflection/start pt."""
    x0 = min(p[0] for p in pts)
    y0 = min(p[1] for p in pts)
    base = [(round(x - x0, 2), round(y - y0, 2)) for x, y in pts]
    variants = []
    for flip in (False, True):
        seq = [(-x, y) if flip else (x, y) for x, y in base]
        for _ in range(4):
            mx = min(p[0] for p in seq)
            my = min(p[1] for p in seq)
            norm = [(round(x - mx, 2), round(y - my, 2)) for x, y in seq]
            for rev in (norm, list(reversed(norm))):
                for s in range(len(rev)):
                    variants.append(tuple(rev[s:] + rev[:s]))
            seq = [(-y, x) for x, y in seq]
    return min(variants)


def _triangulate(pts):
    """Ear clipping for a simple CCW polygon -> index triples."""
    n = len(pts)
    idx = list(range(n))
    tris = []

    def cross(a, b, c):
        return ((b[0] - a[0]) * (c[1] - a[1])
                - (b[1] - a[1]) * (c[0] - a[0]))

    def in_tri(p, a, b, c):
        return (cross(a, b, p) > 1e-12 and cross(b, c, p) > 1e-12
                and cross(c, a, p) > 1e-12)

    guard = 0
    while len(idx) > 3:
        guard += 1
        if guard > 100 * n:
            raise Path1Error("TRIANGULATION_FAILED: profile could not "
                             "be triangulated; flagged, not approximated.")
        clipped = False
        for k in range(len(idx)):
            i0, i1, i2 = idx[k - 1], idx[k], idx[(k + 1) % len(idx)]
            a, b, c = pts[i0], pts[i1], pts[i2]
            if cross(a, b, c) <= 1e-12:
                continue
            if any(in_tri(pts[j], a, b, c) for j in idx
                   if j not in (i0, i1, i2)):
                continue
            tris.append((i0, i1, i2))
            idx.pop(k)
            clipped = True
            break
        if not clipped:
            raise Path1Error("TRIANGULATION_FAILED: no ear found; "
                             "profile flagged, not approximated.")
    tris.append((idx[0], idx[1], idx[2]))
    return tris


# ----------------------------------------------------------------------
# Manual profiles (explicit entered dimensions only)
# ----------------------------------------------------------------------

def _pos(name, value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise MissingFieldError([name])
    if not math.isfinite(v) or v <= 0:
        raise MissingFieldError([name])
    return v


def _qty(value):
    try:
        q = int(value)
    except (TypeError, ValueError):
        raise MissingFieldError(["qty"])
    if q < 1:
        raise MissingFieldError(["qty"])
    return q


def manual_profile(kind, dims, qty=1):
    kind = str(kind or "").strip().lower()
    dims = dims or {}
    q = _qty(qty)
    if kind == "rectangle":
        w = _pos("width_mm", dims.get("width_mm"))
        h = _pos("height_mm", dims.get("height_mm"))
        pts = [(0, 0), (w, 0), (w, h), (0, h)]
    elif kind in ("l_shape", "l-shape", "l"):
        w = _pos("width_mm", dims.get("width_mm"))
        h = _pos("height_mm", dims.get("height_mm"))
        nw = _pos("notch_width_mm", dims.get("notch_width_mm"))
        nh = _pos("notch_height_mm", dims.get("notch_height_mm"))
        if nw >= w or nh >= h:
            raise Path1Error(
                "INVALID_L_SHAPE: notch must be smaller than overall "
                f"W/H (notch {nw}x{nh} vs overall {w}x{h}).")
        pts = [(0, 0), (w, 0), (w, h - nh), (w - nw, h - nh),
               (w - nw, h), (0, h)]
    elif kind == "circle":
        d = _pos("diameter_mm", dims.get("diameter_mm"))
        seg = int(dims.get("segments") or 72)
        if seg < 12 or seg % 4:
            raise Path1Error("INVALID_CIRCLE: segments must be a "
                             "multiple of 4 and >= 12 so the bbox is "
                             "exact.")
        r = d / 2.0
        pts = [(r + r * math.cos(2 * math.pi * i / seg),
                r + r * math.sin(2 * math.pi * i / seg))
               for i in range(seg)]
    else:
        raise NeedsProfileError(
            f"Unknown manual profile kind {kind!r}; v1 supports "
            "rectangle / l_shape / circle, or a DXF closed profile. "
            "Sculptural/lofted shapes go to the manual route.")
    return Profile(_clean_points(pts, f"manual {kind}"),
                   source=f"manual:{kind}", qty=q)


# ----------------------------------------------------------------------
# DXF profile extraction
# ----------------------------------------------------------------------

def _flatten_bulge(p1, p2, bulge, tol=ARC_TOL_MM):
    """Intermediate points (excluding p1, including p2) for a bulge arc."""
    if abs(bulge) < 1e-12:
        return [p2]
    chord = math.hypot(p2[0] - p1[0], p2[1] - p1[1])
    if chord < 1e-12:
        return [p2]
    theta = 4 * math.atan(abs(bulge))          # included angle
    radius = chord / (2 * math.sin(theta / 2))
    sagitta = radius * (1 - math.cos(theta / 2))
    if sagitta <= tol:
        seg = 1
    else:
        seg = max(1, math.ceil(
            theta / (2 * math.acos(max(-1.0, 1 - tol / radius)))))
    # Centre: midpoint + perpendicular offset.
    mx, my = (p1[0] + p2[0]) / 2, (p1[1] + p2[1]) / 2
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    dist = math.sqrt(max(radius ** 2 - (chord / 2) ** 2, 0.0))
    sign = 1 if bulge > 0 else -1
    # For bulge>0 arc is CCW from p1 to p2; centre is left of chord
    # when theta<180 (bulge<1) and right when theta>180.
    side = sign if abs(bulge) < 1 else -sign
    cx = mx - side * dy / chord * dist
    cy = my + side * dx / chord * dist
    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    sweep = theta if bulge > 0 else -theta
    return [(cx + radius * math.cos(a1 + sweep * i / seg),
             cy + radius * math.sin(a1 + sweep * i / seg))
            for i in range(1, seg + 1)]


def _circle_points(center, radius, tol=ARC_TOL_MM):
    if radius <= 0:
        raise Path1Error("DEGENERATE_PROFILE: CIRCLE radius <= 0.")
    seg = max(16, math.ceil(math.pi / math.acos(
        max(-1.0, 1 - tol / radius))))
    seg = int(math.ceil(seg / 4.0)) * 4
    return [(center[0] + radius * math.cos(2 * math.pi * i / seg),
             center[1] + radius * math.sin(2 * math.pi * i / seg))
            for i in range(seg)]


def profiles_from_dxf(path, qty_multiplier=1):
    """Closed profiles from DXF model space. Open polylines fail loudly."""
    q = _qty(qty_multiplier)
    try:
        doc = ezdxf.readfile(path)
    except Exception as exc:
        raise Path1Error(f"DXF_READ_FAILED: {exc}")
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    scale = UNIT_SCALE_TO_MM.get(insunits, 1.0)
    profiles = []
    open_count = 0
    for ent in doc.modelspace():
        kind = ent.dxftype()
        if kind == "LWPOLYLINE":
            verts = list(ent.get_points("xyb"))
            if len(verts) < 2:
                continue
            if not ent.closed:
                open_count += 1
                continue
            pts = []
            for i, (x, y, bulge) in enumerate(verts):
                nxt = verts[(i + 1) % len(verts)]
                if not pts:
                    pts.append((x * scale, y * scale))
                for px, py in _flatten_bulge(
                        (x, y), (nxt[0], nxt[1]), bulge):
                    pts.append((px * scale, py * scale))
            profiles.append(Profile(
                _clean_points(pts, "DXF LWPOLYLINE"),
                source="dxf:lwpolyline", qty=q))
        elif kind == "POLYLINE":
            verts = [(v.dxf.location.x, v.dxf.location.y,
                      float(getattr(v.dxf, "bulge", 0.0) or 0.0))
                     for v in ent.vertices]
            if len(verts) < 2:
                continue
            if not ent.is_closed:
                open_count += 1
                continue
            pts = []
            for i, (x, y, bulge) in enumerate(verts):
                nxt = verts[(i + 1) % len(verts)]
                if not pts:
                    pts.append((x * scale, y * scale))
                for px, py in _flatten_bulge(
                        (x, y), (nxt[0], nxt[1]), bulge):
                    pts.append((px * scale, py * scale))
            profiles.append(Profile(
                _clean_points(pts, "DXF POLYLINE"),
                source="dxf:polyline", qty=q))
        elif kind == "CIRCLE":
            c = ent.dxf.center
            pts = _circle_points((c.x * scale, c.y * scale),
                                 float(ent.dxf.radius) * scale)
            profiles.append(Profile(
                _clean_points(pts, "DXF CIRCLE"),
                source="dxf:circle", qty=q))
    if open_count:
        raise Path1Error(
            f"OPEN_PROFILE: {open_count} open polyline(s) in model "
            "space. Path 1 v1 extrudes closed profiles only; close "
            "them or remove construction polylines. Nothing guessed.")
    if not profiles:
        raise NeedsProfileError(
            "DXF contains no closed LWPOLYLINE/POLYLINE/CIRCLE "
            "profile in model space.")
    return profiles


# ----------------------------------------------------------------------
# Extrusion mesh + validation
# ----------------------------------------------------------------------

@dataclass
class Mesh:
    triangles: list = field(default_factory=list)  # ((x,y,z),)*3

    @property
    def bbox(self):
        xs = [v[0] for t in self.triangles for v in t]
        ys = [v[1] for t in self.triangles for v in t]
        zs = [v[2] for t in self.triangles for v in t]
        return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))

    @property
    def volume_mm3(self):
        total = 0.0
        for a, b, c in self.triangles:
            total += (a[0] * (b[1] * c[2] - b[2] * c[1])
                      - a[1] * (b[0] * c[2] - b[2] * c[0])
                      + a[2] * (b[0] * c[1] - b[1] * c[0])) / 6.0
        return total

    def watertight(self):
        edges = Counter()
        for a, b, c in self.triangles:
            for e in ((a, b), (b, c), (c, a)):
                edges[tuple(sorted(e))] += 1
        return bool(edges) and all(v == 2 for v in edges.values())


def extrude_profile(points, thickness_mm, offset=(0.0, 0.0)):
    """Prismatic solid: profile in XY extruded +Z by thickness."""
    t = _pos("thickness_mm", thickness_mm)
    ox, oy = offset
    pts = [(x + ox, y + oy) for x, y in points]
    tris_idx = _triangulate(pts)
    mesh = Mesh()
    for i0, i1, i2 in tris_idx:
        a, b, c = pts[i0], pts[i1], pts[i2]
        mesh.triangles.append(((a[0], a[1], t), (b[0], b[1], t),
                               (c[0], c[1], t)))          # top +Z
        mesh.triangles.append(((a[0], a[1], 0.0), (c[0], c[1], 0.0),
                               (b[0], b[1], 0.0)))        # bottom -Z
    n = len(pts)
    for i in range(n):
        a = pts[i]
        b = pts[(i + 1) % n]
        a0, b0 = (a[0], a[1], 0.0), (b[0], b[1], 0.0)
        a1, b1 = (a[0], a[1], t), (b[0], b[1], t)
        mesh.triangles.append((a0, b0, b1))
        mesh.triangles.append((a0, b1, a1))
    return mesh


def _validate_mesh(mesh, profile, thickness_mm, label):
    if not mesh.watertight():
        raise Path1Error(f"NOT_WATERTIGHT: {label} mesh failed the "
                         "edge-pair check; refusing to ship it.")
    vol = mesh.volume_mm3
    expect = profile.area_mm2 * thickness_mm
    if vol <= 0 or abs(vol - expect) > max(1.0, expect * 1e-6):
        raise Path1Error(
            f"VOLUME_MISMATCH: {label} mesh volume {vol:.3f} mm3 vs "
            f"profile area x thickness {expect:.3f} mm3.")
    x0, y0, z0, x1, y1, z1 = mesh.bbox
    if abs((x1 - x0) - profile.w_mm) > 1e-6 or \
            abs((y1 - y0) - profile.h_mm) > 1e-6 or \
            abs(z0) > 1e-9 or abs(z1 - thickness_mm) > 1e-9:
        raise Path1Error(f"BBOX_MISMATCH: {label} mesh bbox "
                         f"{mesh.bbox} vs profile "
                         f"{profile.w_mm}x{profile.h_mm}x{thickness_mm}.")
    return {"triangles": len(mesh.triangles),
            "volume_mm3": round(vol, 3),
            "bbox_mm": [round(v, 3) for v in mesh.bbox],
            "watertight": True}


# ----------------------------------------------------------------------
# Writers: STL / 3D DXF
# ----------------------------------------------------------------------

def stl_bytes(mesh, name="GAFY"):
    out = io.BytesIO()
    header = f"GAFY AI Engine Path 1 - {name} - units mm".encode()
    out.write(header[:80].ljust(80, b" "))
    out.write(struct.pack("<I", len(mesh.triangles)))
    for a, b, c in mesh.triangles:
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, \
            ux * vy - uy * vx
        norm = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        out.write(struct.pack(
            "<12fH", nx / norm, ny / norm, nz / norm,
            a[0], a[1], a[2], b[0], b[1], b[2], c[0], c[1], c[2], 0))
    return out.getvalue()


def dxf3d_bytes(pieces):
    """pieces: [(tag, mesh)] -> DXF bytes with one MESH per piece.

    3D DXF (MESH) opens in AutoCAD; Save-As DWG there. No fake .dwg.
    """
    doc = ezdxf.new("R2013", setup=True)
    doc.units = units.MM
    doc.header["$INSUNITS"] = 4
    for layer in ("GAFY-3D", "GAFY-TAG"):
        if layer not in doc.layers:
            doc.layers.add(layer)
    msp = doc.modelspace()
    for tag, mesh in pieces:
        layer = f"GAFY-3D-{tag}"
        if layer not in doc.layers:
            doc.layers.add(layer)
        ent = msp.add_mesh(dxfattribs={"layer": layer})
        with ent.edit_data() as data:
            for tri in mesh.triangles:
                data.add_face([tuple(v) for v in tri])
        x0, y0, _z0, x1, y1, z1 = mesh.bbox
        msp.add_text(tag, dxfattribs={
            "layer": "GAFY-TAG", "height": max(10.0, (x1 - x0) * 0.05),
        }).set_placement(((x0 + x1) / 2, (y0 + y1) / 2, z1 + 5.0))
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")


def _assembled_detail_sheet(path, job, physical, overall, thickness_mm):
    """Append the assembled sheet after the per-piece detail sheets."""
    doc = ezdxf.readfile(path)
    msp = doc.modelspace()
    ox = len({p['tag'] for p in physical}) * 230.0
    for layer in ("GAFY - 0.40", "GAFY - Dim", "GAFY - Anno - Text",
                  "GAFY - Border"):
        if layer not in doc.layers:
            doc.layers.add(layer)
    # A4 sheet frame (210 x 297 mm) + title block lines.
    msp.add_lwpolyline(
        [(ox, 0), (ox + 210, 0), (ox + 210, 297), (ox, 297)],
        close=True, dxfattribs={"layer": "GAFY - Border"})
    msp.add_line((ox, 40), (ox + 210, 40),
                 dxfattribs={"layer": "GAFY - Border"})
    texts = [
        ("GAFY AI ENGINE - PATH 1 ASSEMBLED MODEL", 285),
        (f"Project: {job.v('project')}   Client: {job.v('client')}", 276),
        (f"Cutting List No: {job.v('list_no')}   Date: {job.v('date')}",
         268),
        ("Sheet: A (ASSEMBLED)   Tag: ASSEMBLED", 52),
        (f"Overall W x H x T: {overall[0]:.1f} x {overall[1]:.1f} x "
         f"{thickness_mm:.1f} mm", 44),
        (f"Workshop: {job.v('workshop_name')}", 34),
        ("Prismatic extrusion v1 - verify before fabrication", 26),
    ]
    for text, y in texts:
        msp.add_text(text, dxfattribs={
            "layer": "GAFY - Anno - Text", "height": 4.0,
        }).set_placement((ox + 8, y))
    # Scaled assembled footprints with tags.
    x0 = min(p["bbox"][0] for p in physical)
    y0 = min(p["bbox"][1] for p in physical)
    x1 = max(p["bbox"][2] for p in physical)
    y1 = max(p["bbox"][3] for p in physical)
    w, h = max(x1 - x0, 1e-9), max(y1 - y0, 1e-9)
    scale = min(180.0 / w, 190.0 / h)
    cx, cy = ox + 105, 165

    def tx(px, py):
        return (cx + (px - (x0 + x1) / 2) * scale,
                cy + (py - (y0 + y1) / 2) * scale)

    for piece in physical:
        drawn = [tx(px, py) for px, py in piece["placed_points"]]
        msp.add_lwpolyline(drawn, close=True,
                           dxfattribs={"layer": "GAFY - 0.40"})
        bx0, by0, bx1, by1 = piece["bbox"]
        lx, ly = tx((bx0 + bx1) / 2, (by0 + by1) / 2)
        msp.add_text(piece["tag"], dxfattribs={
            "layer": "GAFY - Anno - Text", "height": 5.0,
        }).set_placement((lx, ly))
    doc.saveas(path)


# ----------------------------------------------------------------------
# Job generation
# ----------------------------------------------------------------------

def generate_path1(profiles, *, thickness_mm, material, finish, job,
                   notes="", reference_files=None, view_letter="A",
                   view_name="PATH 1 - 3D MODEL"):
    """Build all Path 1 deliverables. Returns dict with files/audit/rows.

    profiles: list[Profile]. job: JobData. Raises MissingFieldError /
    NeedsProfileError / Path1Error -- generation blocks, never guesses.
    """
    missing = []
    try:
        thickness = _pos("thickness_mm", thickness_mm)
    except MissingFieldError:
        missing.append("thickness_mm")
        thickness = 0.0
    if not str(material or "").strip():
        missing.append("material")
    if not str(finish or "").strip():
        missing.append("finish")
    if job is None:
        missing += list(REQUIRED_JOB_FIELDS)
        job = JobData()
    else:
        missing += [f for f in REQUIRED_JOB_FIELDS
                    if not str(getattr(job, f, "") or "").strip()]
    if missing:
        raise MissingFieldError(missing)
    if not profiles:
        raise NeedsProfileError()
    for p in profiles:
        _qty(p.qty)

    # Group identical shapes -> one tag/row; keep every physical copy.
    groups = {}          # canonical key -> dict
    order = []
    physical = []        # placed copies for the assembled model
    layout_x = 0.0
    for prof in profiles:
        key = _canonical_key(prof.points)
        if key not in groups:
            tag = f"{len(order) + 1:02d}"
            groups[key] = {"tag": tag, "profile": prof, "pcs": 0,
                           "sheet": str(len(order) + 1)}
            order.append(key)
        grp = groups[key]
        grp["pcs"] += prof.qty
        for copy_i in range(prof.qty):
            if prof.source.startswith("dxf:"):
                # Keep drawn position; extra copies offset in +X.
                step = prof.w_mm + LAYOUT_GAP_MM
                offset = (copy_i * step, 0.0)
                placed = tuple((x + offset[0], y + offset[1])
                               for x, y in prof.points)
            else:
                x0, y0, _x1, _y1 = prof.bbox
                offset = (layout_x - x0, -y0)
                placed = tuple((x + offset[0], y + offset[1])
                               for x, y in prof.points)
                layout_x += prof.w_mm + LAYOUT_GAP_MM
            mesh = extrude_profile(prof.points, thickness, offset)
            physical.append({
                "tag": grp["tag"], "profile": prof, "mesh": mesh,
                "placed_points": placed,
                "bbox": (min(p[0] for p in placed),
                         min(p[1] for p in placed),
                         max(p[0] for p in placed),
                         max(p[1] for p in placed)),
            })

    audit_pieces = []
    rows = []
    detail_pieces = []
    files = {}
    for key in order:
        grp = groups[key]
        prof = grp["profile"]
        x0, y0, _x1, _y1 = prof.bbox
        local = tuple((x - x0, y - y0) for x, y in prof.points)
        local_prof = Profile(local, source=prof.source)
        mesh = extrude_profile(local, thickness)
        stats = _validate_mesh(mesh, local_prof, thickness,
                               f"tag {grp['tag']}")
        audit_pieces.append({
            "tag": grp["tag"], "pcs": grp["pcs"],
            "source": prof.source,
            "w_mm": round(prof.w_mm, 3), "h_mm": round(prof.h_mm, 3),
            "th_mm": thickness,
            "profile_area_mm2": round(prof.area_mm2, 3),
            "detail_sheet": grp["sheet"], **stats})
        rows.append(CuttingRow(
            tag=grp["tag"], pcs=grp["pcs"],
            w_mm=round(prof.w_mm, 1), h_mm=round(prof.h_mm, 1),
            th_mm=thickness, material=str(material).strip(),
            finish=str(finish).strip(), details_sheet=grp["sheet"],
            remarks=str(notes or "").strip() or "-"))
        detail_pieces.append(DetailPiece(
            sheet_no=grp["sheet"], tag_no=grp["tag"],
            points=list(local), material=str(material).strip(),
            finish=str(finish).strip(), th_mm=thickness,
            remarks=str(notes or "").strip()))
        files[f"piece-{grp['tag']}.stl"] = stl_bytes(
            mesh, f"piece {grp['tag']}")
        files[f"piece-{grp['tag']}-3d.dxf"] = dxf3d_bytes(
            [(grp["tag"], mesh)])

    assembled = Mesh()
    for piece in physical:
        assembled.triangles.extend(piece["mesh"].triangles)
    # Assembled validation: watertight per solid (edge pairs), volume
    # = sum of piece volumes, bbox = placed footprint x thickness.
    if not assembled.watertight():
        raise Path1Error("NOT_WATERTIGHT: assembled mesh failed the "
                         "edge-pair check; refusing to ship it.")
    expect_vol = sum(p["profile"].area_mm2 * thickness
                     for p in physical)
    if abs(assembled.volume_mm3 - expect_vol) > max(1.0,
                                                    expect_vol * 1e-6):
        raise Path1Error("VOLUME_MISMATCH: assembled volume "
                         f"{assembled.volume_mm3:.3f} vs expected "
                         f"{expect_vol:.3f} mm3.")
    ax0, ay0, az0, ax1, ay1, az1 = assembled.bbox
    overall = (ax1 - ax0, ay1 - ay0)

    prefix = str(job.list_no).strip() or "path1"
    files[f"{prefix}-assembled.stl"] = stl_bytes(assembled, "assembled")
    files[f"{prefix}-assembled-3d.dxf"] = dxf3d_bytes(
        [(p["tag"], p["mesh"]) for p in physical])

    with tempfile.TemporaryDirectory() as td:
        xl = os.path.join(td, "cutting-list.xlsx")
        export_cutting_list_excel(
            xl, job, [CuttingGroup(view_letter or "A",
                                   view_name or "PATH 1 - 3D MODEL",
                                   rows)])
        with open(xl, "rb") as f:
            files[f"{prefix}-cutting-list.xlsx"] = f.read()
        det = os.path.join(td, "detail-sheets.dxf")
        export_detail_sheets_dxf(det, job, detail_pieces)
        _assembled_detail_sheet(det, job, physical, overall, thickness)
        with open(det, "rb") as f:
            files[f"{prefix}-detail-sheets.dxf"] = f.read()

    audit = {
        "path": "Path 1 - 2D to 3D (prismatic extrusion v1)",
        "dwg_note": ("3D deliverable is DXF with MESH entities "
                     "(opens in AutoCAD, Save-As DWG there); true DWG "
                     "writing is not available in the deployed app "
                     "and DXF content is never renamed .dwg."),
        "reference_files": list(reference_files or []),
        "reference_note": ("Image/sketch/photo inputs are reference "
                           "only; geometry came from DXF profiles or "
                           "explicit entered dimensions."),
        "thickness_mm": thickness,
        "material": str(material).strip(),
        "finish": str(finish).strip(),
        "unique_tags": len(order),
        "total_pieces": sum(g["pcs"] for g in groups.values()),
        "overall_w_mm": round(overall[0], 3),
        "overall_h_mm": round(overall[1], 3),
        "assembled": {
            "triangles": len(assembled.triangles),
            "volume_mm3": round(assembled.volume_mm3, 3),
            "bbox_mm": [round(v, 3) for v in assembled.bbox],
            "watertight": True},
        "pieces": audit_pieces,
        "limits": ("Prismatic extrusion only; sculptural/lofted/"
                   "freeform shapes are flagged for the manual route. "
                   "Verify in AutoCAD/CAM before fabrication."),
    }
    files[f"{prefix}-audit.json"] = json.dumps(
        audit, ensure_ascii=False, indent=1).encode("utf-8")
    bundle = io.BytesIO()
    with zipfile.ZipFile(bundle, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(files):
            zf.writestr(name, files[name])
    files[f"{prefix}-path1-bundle.zip"] = bundle.getvalue()
    return {"files": files, "audit": audit, "rows": rows,
            "prefix": prefix}
