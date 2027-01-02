"""Gafy AI Engine — wall pattern / waterjet extraction (Phase 13).

Generic planar-face extraction for wall patterns whose pieces are
partitioned by shared lines/arcs/curves (waterjet style): discover
panel boundaries and pattern layers, polygonize the linework into
closed faces, assign material codes by containment against the
drawing legend, group identical pieces under one tag, and produce
the three deliverables (tagged shop drawing, detail sheets for
special pieces with dashed ABB + full dimensions, cutting list).

Ahmed's confirmed rules for this mode (2 Jan 2027):
- exact cut on shared lines, zero joint width, NO COS allowances;
- thickness is a required job input (not read/guessed from the
  drawing): missing thickness blocks with MISSING_FIELD;
- a piece with no material code inside it is flagged; the nearest
  code is only a flagged suggestion, never silently assigned —
  the user may confirm it explicitly (confirmed_uncoded);
- a boundary drawn on a non-pattern layer inside a panel is used
  as a boundary and flagged, never silently dropped.

Nothing here is tuned to one drawing: no hardcoded layer names,
panel names, materials or sizes. Discovery is heuristic with
explicit config overrides, and every heuristic choice is audited.
"""
import collections
import math
import re
from dataclasses import dataclass, field

import ezdxf
from ezdxf import units

from gafy_format_outputs import (MISSING, CuttingGroup, CuttingRow,
                                 DetailPiece, _min_area_rect,
                                 export_cutting_list_excel,
                                 export_detail_sheets_dxf)

PATTERN_LAYER_HINTS = ("MARBLE", "STONE", "PATTERN", "WATERJET",
                       "GRANITE", "TILE", "CLADDING")


class PatternError(ValueError):
    """Raised when generation must block (never guess)."""


@dataclass
class PatternConfig:
    # Required job input. None / <=0 blocks with MISSING_FIELD.
    thickness_mm: float = None
    # User material map {code: "Material (Finish)" or "Material"};
    # overrides / supplements the drawing legend.
    material_code_map: dict = None
    # Explicit user confirmation for uncoded pieces, keyed by the
    # piece tag label (e.g. {"B10": "Example Stone"}) or by
    # "PANELLETTER:WxH" rounded size. Confirmed pieces are noted
    # as user-confirmed in the audit; unconfirmed stay MISSING_FIELD
    # with a flagged nearest-code suggestion.
    confirmed_uncoded: dict = None
    pattern_layers: tuple = None      # explicit override
    panel_layer: str = None           # explicit override
    min_face_area_mm2: float = 100.0
    snap_mm: float = 1.0              # drafting-gap snap at junctions
    arc_sagitta_mm: float = 0.25
    exact_cut_zero_joint: bool = True  # Ahmed: no COS in this mode


def parse_confirmed_uncoded(text):
    """'B10=Example Stone; C03=Other Stone (Polished)' -> dict."""
    out = {}
    for part in re.split(r"[;\n]", text or ""):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip() and v.strip():
                out[k.strip().upper()] = v.strip()
    return out


def _split_material_finish(text):
    text = (text or "").strip()
    if "(" in text and text.endswith(")"):
        m, f = text.split("(", 1)
        return m.strip().title(), f.strip(" )").title()
    return text.title(), ""


def _point_in_poly(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xin = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xin:
                inside = not inside
    return inside


def _flatten_entity(e, sagitta):
    """Entity -> list of (a, b) segments + arc info list."""
    segs, arcs = [], []
    t = e.dxftype()
    if t == "LINE":
        segs.append(((e.dxf.start.x, e.dxf.start.y),
                     (e.dxf.end.x, e.dxf.end.y)))
    elif t == "ARC":
        r = e.dxf.radius
        step = (2 * math.acos(max(-1.0, 1 - sagitta / r))
                if r > sagitta else math.pi / 8)
        a0 = math.radians(e.dxf.start_angle)
        a1 = math.radians(e.dxf.end_angle)
        if a1 <= a0:
            a1 += 2 * math.pi
        n = max(2, int(math.ceil((a1 - a0) / step)))
        pts = [(e.dxf.center.x + r * math.cos(a0 + (a1 - a0) * i / n),
                e.dxf.center.y + r * math.sin(a0 + (a1 - a0) * i / n))
               for i in range(n + 1)]
        arcs.append({"center": (e.dxf.center.x, e.dxf.center.y),
                     "radius": r})
        segs += list(zip(pts, pts[1:]))
    elif t == "CIRCLE":
        r = e.dxf.radius
        step = (2 * math.acos(max(-1.0, 1 - sagitta / r))
                if r > sagitta else math.pi / 8)
        n = max(12, int(math.ceil(2 * math.pi / step)))
        pts = [(e.dxf.center.x + r * math.cos(2 * math.pi * i / n),
                e.dxf.center.y + r * math.sin(2 * math.pi * i / n))
               for i in range(n + 1)]
        arcs.append({"center": (e.dxf.center.x, e.dxf.center.y),
                     "radius": r})
        segs += list(zip(pts, pts[1:]))
    elif t in ("LWPOLYLINE", "POLYLINE", "SPLINE", "ELLIPSE"):
        try:
            from ezdxf.path import make_path
            path = make_path(e)
            pts = [(float(p.x), float(p.y))
                   for p in path.flattening(distance=sagitta)]
        except Exception:
            pts = []
            if t == "LWPOLYLINE":
                pts = [(p[0], p[1]) for p in e.get_points("xy")]
        if len(pts) >= 2:
            segs += list(zip(pts, pts[1:]))
            closed = bool(getattr(e, "closed", False)) or \
                bool(getattr(e.dxf, "flags", 0) & 1)
            if closed and pts[0] != pts[-1]:
                segs.append((pts[-1], pts[0]))
    return segs, arcs


def _closed_rectangles(doc):
    """Closed 4-vertex axis-aligned LWPOLYLINEs -> panel candidates."""
    out = []
    for e in doc.modelspace().query("LWPOLYLINE"):
        if not e.closed:
            continue
        pts = [(p[0], p[1]) for p in e.get_points("xy")]
        if len(pts) != 4:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        if len(set(round(x, 1) for x in xs)) != 2 or \
                len(set(round(y, 1) for y in ys)) != 2:
            continue
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        if w < 100 or h < 100:
            continue
        out.append({"layer": e.dxf.layer,
                    "bbox": (min(xs), min(ys), max(xs), max(ys)),
                    "area": w * h})
    return out


def extract_pattern(dxf_path, cfg=None):
    cfg = cfg or PatternConfig()
    if not cfg.thickness_mm or float(cfg.thickness_mm) <= 0:
        raise PatternError(
            "MISSING_FIELD: thickness (mm) is required for wall "
            "pattern / waterjet mode and is never guessed.")
    try:
        from shapely.geometry import LineString, Polygon as ShPoly
        from shapely.ops import polygonize, snap, unary_union
    except ImportError as exc:  # pragma: no cover
        raise PatternError(
            "shapely is required for wall pattern mode "
            "(add shapely to requirements.txt).") from exc

    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    audit = []

    def flag(finding, detail=""):
        audit.append({"finding": finding, "detail": str(detail)})

    insunits = doc.header.get("$INSUNITS")
    if insunits != 4:
        flag("INSUNITS_NOT_MM",
             f"$INSUNITS={insunits}; geometry treated as mm and "
             "flagged — verify drawing units")

    texts = [(e.dxf.insert.x, e.dxf.insert.y, (e.dxf.text or "").strip())
             for e in msp.query("TEXT")]
    code_inserts = []
    for e in msp.query("INSERT"):
        vals = [a.dxf.text.strip() for a in e.attribs
                if a.dxf.text and a.dxf.text.strip()]
        if vals:
            code_inserts.append((e.dxf.insert.x, e.dxf.insert.y,
                                 vals[0]))

    # ---- panels: largest closed rectangles sharing one layer,
    # containing pattern geometry / codes; layer = pattern layer.
    rects = _closed_rectangles(doc)
    if cfg.panel_layer:
        rects = [r for r in rects if r["layer"] == cfg.panel_layer]
    if not rects:
        raise PatternError(
            "NO_PANELS: no closed panel boundary rectangles found; "
            "wall pattern mode needs panel outlines in the DXF.")
    by_layer = collections.defaultdict(list)
    for r in rects:
        by_layer[r["layer"]].append(r)
    # Prefer hint layers, then the layer whose rectangles contain
    # the most code inserts, then largest total area.
    def layer_score(layer):
        hint = any(h in layer.upper() for h in PATTERN_LAYER_HINTS)
        inside = sum(1 for x, y, _ in code_inserts
                     for r in by_layer[layer]
                     if r["bbox"][0] <= x <= r["bbox"][2]
                     and r["bbox"][1] <= y <= r["bbox"][3])
        return (hint, inside, sum(r["area"] for r in by_layer[layer]))
    panel_layer = max(by_layer, key=layer_score)
    panels = sorted(by_layer[panel_layer],
                    key=lambda r: (r["bbox"][0], r["bbox"][1]))
    # Drop rectangles nested inside another panel (frames/details).
    panels = [p for p in panels if not any(
        q is not p and q["bbox"][0] <= p["bbox"][0]
        and q["bbox"][1] <= p["bbox"][1]
        and q["bbox"][2] >= p["bbox"][2]
        and q["bbox"][3] >= p["bbox"][3] for q in panels)]
    pattern_layers = tuple(cfg.pattern_layers or (panel_layer,))
    flag("PATTERN_LAYERS_DISCOVERED",
         f"panel/pattern layer={panel_layer!r} panels={len(panels)}")

    # Panel names: nearest PANEL text to each panel (expanded bbox).
    for i, p in enumerate(panels):
        x0, y0, x1, y1 = p["bbox"]
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        cand = []
        for tx, ty, tt in texts:
            if "PANEL" in tt.upper() and x0 - 400 <= tx <= x1 + 400 \
                    and y0 - 600 <= ty <= y1 + 600:
                cand.append((math.hypot(tx - cx, ty - cy), tt))
        p["name"] = min(cand)[1] if cand else f"PANEL {chr(65 + i)}"
        m = re.search(r"([A-Za-z])\s*$", p["name"])
        p["letter"] = (m.group(1).upper() if m and len(panels) > 1
                       else chr(65 + i))
    # Duplicate letters (same suffix) -> fall back to sequence.
    if len({p["letter"] for p in panels}) != len(panels):
        for i, p in enumerate(panels):
            p["letter"] = chr(65 + i)

    def in_any_panel(x, y, pad=1.0):
        return any(p["bbox"][0] - pad <= x <= p["bbox"][2] + pad
                   and p["bbox"][1] - pad <= y <= p["bbox"][3] + pad
                   for p in panels)

    # ---- legend: code inserts outside panels paired with the
    # nearest legend text; plus "code - material (finish)" texts.
    legend = {}
    for x, y, val in code_inserts:
        if in_any_panel(x, y):
            continue
        cand = [(abs(ty - y), tt) for tx, ty, tt in texts
                if tx > x and tt.startswith("-")]
        if cand:
            legend[val] = min(cand)[1].lstrip("-").strip()
    for tx, ty, tt in texts:
        m = re.match(r"^([A-Za-z0-9]{1,3})\s*[-=]\s*(.+)$", tt)
        if m and not in_any_panel(tx, ty) and m.group(1) not in legend \
                and len(m.group(2)) > 3:
            legend[m.group(1)] = m.group(2).strip()
    materials = {k: _split_material_finish(v)
                 for k, v in legend.items()}
    for k, v in (cfg.material_code_map or {}).items():
        materials[str(k).strip()] = _split_material_finish(str(v))
    if materials:
        flag("MATERIAL_LEGEND_READ",
             "; ".join(f"{k}={v[0]} ({v[1]})"
                       for k, v in sorted(materials.items())))
    else:
        flag("MATERIAL_LEGEND_MISSING",
             "no legend in drawing and no user map; material "
             "stays MISSING_FIELD")

    # ---- segments: pattern layers everywhere; other-layer
    # linework fully inside a panel is used as boundary + flagged
    # (drafting layer error), except panel-border-coincident lines.
    raw_segs, arcs = [], []
    for e in msp:
        if e.dxftype() not in ("LINE", "ARC", "CIRCLE", "LWPOLYLINE",
                               "POLYLINE", "SPLINE", "ELLIPSE"):
            continue
        layer = e.dxf.layer
        segs, earcs = _flatten_entity(e, cfg.arc_sagitta_mm)
        if layer in pattern_layers:
            raw_segs += segs
            arcs += earcs
        elif segs:
            kept = []
            for a, b in segs:
                if math.hypot(b[0] - a[0], b[1] - a[1]) <= 50:
                    continue
                if not (in_any_panel(*a) and in_any_panel(*b)):
                    continue
                # skip segments lying on a panel border (frame)
                on_border = False
                for p in panels:
                    x0, y0, x1, y1 = p["bbox"]
                    if (abs(a[0] - b[0]) < 0.5 and
                            (abs(a[0] - x0) < 0.5 or abs(a[0] - x1) < 0.5)) or \
                       (abs(a[1] - b[1]) < 0.5 and
                            (abs(a[1] - y0) < 0.5 or abs(a[1] - y1) < 0.5)):
                        on_border = True
                if not on_border:
                    kept.append((a, b))
            if kept:
                raw_segs += kept
                arcs += earcs
                flag("BOUNDARY_ON_OTHER_LAYER",
                     f"layer={layer!r} segments={len(kept)} inside "
                     "panel used as boundary (flagged)")
    if not raw_segs:
        raise PatternError("NO_PATTERN_GEOMETRY: no linework found "
                           "on the pattern layer(s).")

    pieces = []
    panel_faces = []
    for pi, panel in enumerate(panels):
        x0, y0, x1, y1 = panel["bbox"]
        segs = [(a, b) for a, b in raw_segs
                if x0 - 1 <= (a[0] + b[0]) / 2 <= x1 + 1
                and y0 - 1 <= (a[1] + b[1]) / 2 <= y1 + 1
                and math.hypot(b[0] - a[0], b[1] - a[1]) > 0.01]
        lines = [LineString([a, b]) for a, b in segs]
        ref = unary_union(lines)
        lines = [snap(s, ref, cfg.snap_mm) for s in lines]
        merged = unary_union(lines)
        panel_poly = ShPoly([(x0, y0), (x1, y0), (x1, y1), (x0, y1)])
        faces = []
        for poly in polygonize(merged):
            inter = poly.intersection(panel_poly)
            geoms = [inter] if inter.geom_type == "Polygon" else \
                list(getattr(inter, "geoms", []))
            for g in geoms:
                if g.geom_type == "Polygon" and \
                        g.area > cfg.min_face_area_mm2:
                    faces.append(([(float(x), float(y))
                                    for x, y in g.exterior.coords[:-1]],
                                  float(g.area)))
        panel_codes = [(x, y, v) for x, y, v in code_inserts
                       if x0 <= x <= x1 and y0 <= y <= y1]
        panel_faces.append({
            "panel": panel["name"], "faces": len(faces),
            "codes_inside": len(panel_codes),
            "area_sum_m2": round(sum(a for _, a in faces) / 1e6, 4),
            "panel_area_m2": round((x1 - x0) * (y1 - y0) / 1e6, 4)})
        if not faces:
            flag("PANEL_NO_FACES", panel["name"])
        for path, area in faces:
            inside = [v for x, y, v in panel_codes
                      if _point_in_poly((x, y), path)]
            xs = [p[0] for p in path]
            ys = [p[1] for p in path]
            cx = cy = a2 = 0.0
            for i in range(len(path)):
                xa, ya = path[i]
                xb, yb = path[(i + 1) % len(path)]
                cr = xa * yb - xb * ya
                a2 += cr
                cx += (xa + xb) * cr
                cy += (ya + yb) * cr
            if abs(a2) > 1e-6:
                cx /= 3 * a2
                cy /= 3 * a2
            per = sum(math.hypot(path[(i + 1) % len(path)][0] - path[i][0],
                                 path[(i + 1) % len(path)][1] - path[i][1])
                      for i in range(len(path)))
            face_arcs = []
            for info in arcs:
                c, r = info["center"], info["radius"]
                if not (x0 - r <= c[0] <= x1 + r
                        and y0 - r <= c[1] <= y1 + r):
                    continue
                hits = sum(1 for p in path
                           if abs(math.hypot(p[0] - c[0],
                                             p[1] - c[1]) - r) < 1.5)
                if hits >= 3:
                    face_arcs.append(
                        {"center": [round(c[0], 1), round(c[1], 1)],
                         "radius": round(r, 1), "boundary_pts": hits})
            w, h = max(xs) - min(xs), max(ys) - min(ys)
            pieces.append({
                "panel": panel["name"], "panel_idx": pi,
                "letter": panel["letter"], "path": path, "area": area,
                "bbox": (min(xs), min(ys), max(xs), max(ys)),
                "w": w, "h": h, "centroid": (cx, cy),
                "perimeter": per, "codes": inside, "arcs": face_arcs,
                "is_rect": abs(area - w * h) < 2,
                "nverts": len(path)})
    if not pieces:
        raise PatternError("NO_PIECES: polygonize found no closed "
                           "faces inside the panels.")

    # Sort top-to-bottom, left-to-right per panel; tag per panel.
    pieces.sort(key=lambda p: (p["panel_idx"], -p["centroid"][1],
                               p["centroid"][0]))

    # Identical grouping (same panel): shape signature + code.
    def sig(p):
        return (p["panel_idx"], round(p["area"] / 10), round(p["w"]),
                round(p["h"]), round(p["perimeter"]),
                tuple(sorted(p["codes"])), p["is_rect"])
    seen = {}
    counters = collections.Counter()
    for p in pieces:
        key = sig(p)
        if key in seen:
            p["tag"] = seen[key]["tag"]
            p["group_rep"] = seen[key]
        else:
            counters[p["panel_idx"]] += 1
            p["tag"] = f"{counters[p['panel_idx']]:02d}"
            p["group_rep"] = p
            seen[key] = p
        p["label"] = f"{p['letter']}{p['tag']}"

    # Material resolution: containment code -> legend/map.
    # Multi-code face: the extra code may belong to an uncoded
    # neighbour -> flagged suggestion only. Uncoded: suggestion
    # from nearest code insert, assigned ONLY if user-confirmed.
    confirmed = {str(k).upper(): v for k, v in
                 (cfg.confirmed_uncoded or {}).items()}
    for p in pieces:
        p["code"] = ""
        p["material"] = p["finish"] = ""
        p["material_source"] = ""
        p["suggested_code"] = ""
    # Uncoded pieces first: nearest code insert is a flagged
    # suggestion; only an explicit user confirmation assigns it.
    # The suggested/confirmed code is removed from a multi-code
    # neighbour face that physically contains that insert, so the
    # neighbour can then resolve to its remaining single code.
    for p in pieces:
        if p["codes"]:
            continue
        panel = panels[p["panel_idx"]]["bbox"]
        cand = sorted(
            (math.hypot(x - p["centroid"][0], y - p["centroid"][1]), v)
            for x, y, v in code_inserts
            if panel[0] <= x <= panel[2] and panel[1] <= y <= panel[3])
        suggestion = cand[0][1] if cand else ""
        p["suggested_code"] = suggestion
        conf = confirmed.get(p["label"].upper()) or confirmed.get(
            f"{p['letter']}:{round(p['w'])}x{round(p['h'])}".upper())
        if conf:
            p["material"], p["finish"] = _split_material_finish(conf)
            if not p["finish"] and suggestion in materials:
                p["finish"] = materials[suggestion][1]
            p["code"] = suggestion
            p["material_source"] = "user_confirmed"
            flag("CODE_CONFIRMED_BY_USER",
                 f"{p['label']} material={p['material']} "
                 "(user-confirmed uncoded piece)")
            for q in pieces:
                if q is not p and q["panel_idx"] == p["panel_idx"] \
                        and len(q["codes"]) > 1 \
                        and suggestion in q["codes"]:
                    q["codes"].remove(suggestion)
                    break
        else:
            p["material"] = p["finish"] = MISSING
            p["material_source"] = "missing"
            flag("CODE_MISSING_SUGGESTED_NEAREST",
                 f"{p['label']} no code inside; nearest code "
                 f"{suggestion!r} is a flagged suggestion only — "
                 "confirm explicitly to assign")
    for p in pieces:
        if p["material"]:
            continue
        if len(p["codes"]) == 1:
            p["code"] = p["codes"][0]
            if p["code"] in materials:
                p["material"], p["finish"] = materials[p["code"]]
                p["material_source"] = "legend_containment"
            else:
                p["material"] = p["finish"] = MISSING
                p["material_source"] = "missing"
                flag("CODE_NOT_IN_LEGEND",
                     f"{p['label']} code={p['code']}")
        elif len(p["codes"]) > 1:
            p["material"] = p["finish"] = MISSING
            p["material_source"] = "missing"
            flag("FACE_MULTI_CODE",
                 f"{p['label']} codes={p['codes']} — material "
                 "MISSING_FIELD until resolved")

    # Detail refs for unique special shapes, in tag order.
    detail_no = 0
    for p in pieces:
        if p["group_rep"] is not p:
            continue
        if p["is_rect"]:
            p["detail_ref"] = "-"
        else:
            detail_no += 1
            p["detail_ref"] = f"R{detail_no}"
    for p in pieces:
        p["detail_ref"] = p["group_rep"]["detail_ref"]

    flag("EXACT_CUT_ZERO_JOINT",
         "pattern cut exact on shared lines; zero joint width; "
         "no COS allowances applied in this mode")
    return {
        "doc": doc, "source_path": str(dxf_path),
        "panels": panels, "pieces": pieces,
        "legend": legend, "materials": materials,
        "panel_faces": panel_faces, "audit": audit,
        "thickness_mm": float(cfg.thickness_mm),
        "special_pieces": detail_no,
        "net_area_m2": round(sum(p["area"] for p in pieces) / 1e6, 4),
        "pattern_layers": pattern_layers,
    }


def piece_abb(piece):
    """Canonical ABB (corners, w, h, angle) of the full piece path.

    Phase 15 (Ahmed): cutting-list W/H and detail-sheet overall
    dimensions are the ABB width/height, aligned to the ABB axes
    — not the axis-aligned bbox, which disagrees whenever the
    ABB rectangle is rotated.
    """
    if "abb" not in piece:
        piece["abb"] = _min_area_rect(piece["path"])
    return piece["abb"]


def pattern_cutting_groups(result):
    groups = []
    th = result["thickness_mm"]
    for pi, panel in enumerate(result["panels"]):
        rows, order = {}, []
        for p in result["pieces"]:
            if p["panel_idx"] != pi:
                continue
            if p["tag"] not in rows:
                _c, abb_w, abb_h, _a = piece_abb(p)
                rows[p["tag"]] = CuttingRow(
                    tag=p["tag"], pcs=0, w_mm=round(abb_w),
                    h_mm=round(abb_h), th_mm=th,
                    material=p["material"], finish=p["finish"],
                    details_sheet=p["detail_ref"], remarks="-")
                order.append(p["tag"])
            rows[p["tag"]].pcs += 1
        groups.append(CuttingGroup(
            letter=panel["letter"], name=panel["name"],
            rows=[rows[t] for t in order]))
    return groups


def _simplify(path, tol=1.5):
    def dp(pts):
        if len(pts) <= 2:
            return pts
        a, b = pts[0], pts[-1]
        dmax, idx = 0.0, 0
        denom = math.hypot(b[1] - a[1], b[0] - a[0]) or 1.0
        for i in range(1, len(pts) - 1):
            d = abs((b[1] - a[1]) * pts[i][0]
                    - (b[0] - a[0]) * pts[i][1]
                    + b[0] * a[1] - b[1] * a[0]) / denom
            if d > dmax:
                dmax, idx = d, i
        if dmax > tol:
            return dp(pts[:idx + 1])[:-1] + dp(pts[idx:])
        return [a, b]
    ring = path + [path[0]]
    simp = dp(ring)[:-1]
    return simp if len(simp) >= 3 else path


def pattern_detail_pieces(result):
    out = []
    th = result["thickness_mm"]
    for p in result["pieces"]:
        if p["group_rep"] is not p or p["is_rect"]:
            continue
        simp = _simplify(p["path"])
        edge_texts = []
        for j in range(len(simp)):
            q1, q2 = simp[j], simp[(j + 1) % len(simp)]
            edge_texts.append(
                "" if math.hypot(q2[0] - q1[0],
                                 q2[1] - q1[1]) >= 60 else None)
        local = [(q[0] - p["bbox"][0], q[1] - p["bbox"][1])
                 for q in simp]
        arc_dims = [((a["center"][0] - p["bbox"][0],
                      a["center"][1] - p["bbox"][1]), a["radius"])
                    for a in p["arcs"]]
        _c, abb_w, abb_h, abb_ang = piece_abb(p)
        out.append(DetailPiece(
            sheet_no=p["detail_ref"], tag_no=p["label"],
            points=local, material=p["material"],
            finish=p["finish"], th_mm=th,
            remarks=(f"PANEL {p['panel']}  CODE {p['code'] or '-'}  "
                     f"NET AREA {p['area'] / 1e6:.3f} M2  "
                     "EXACT CUT ZERO JOINT"),
            arcs=arc_dims, edge_dim_texts=tuple(edge_texts),
            abb_aligned=True, abb_w_mm=abb_w, abb_h_mm=abb_h,
            abb_angle_deg=abb_ang))
    return out


def _text_bbox(text, insert, height, rotation=0.0, halign=0,
               valign=0, width_factor=1.0):
    """Conservative axis-aligned bbox of a TEXT/ATTRIB entity."""
    h = float(height or 0) or 1.0
    w = max(len(str(text or "")), 1) * h * 0.78 * (width_factor or 1.0)
    x0 = {0: 0.0, 1: -w / 2, 2: -w}.get(halign, -w / 2)
    y0 = {0: -0.25 * h, 1: 0.0, 2: -h / 2, 3: -h}.get(valign,
                                                       -h / 2)
    rad = math.radians(rotation or 0.0)
    ca, sa = math.cos(rad), math.sin(rad)
    pts = [(insert[0] + x * ca - y * sa,
            insert[1] + x * sa + y * ca)
           for x, y in ((x0, y0), (x0 + w, y0), (x0 + w, y0 + h),
                        (x0, y0 + h))]
    return (min(p[0] for p in pts), min(p[1] for p in pts),
            max(p[0] for p in pts), max(p[1] for p in pts))


def _obstacle_bboxes(doc):
    """Bboxes a new tag must not overlap: all existing text
    (TEXT/MTEXT/ATTRIB), dimension text, and block inserts
    (e.g. material-code circles) in model space."""
    boxes = []
    for e in doc.modelspace():
        t = e.dxftype()
        try:
            if t in ("TEXT", "ATTRIB"):
                boxes.append(_text_bbox(
                    e.dxf.text, (e.dxf.insert.x, e.dxf.insert.y),
                    e.dxf.height, e.dxf.get("rotation", 0.0),
                    e.dxf.get("halign", 0), e.dxf.get("valign", 0),
                    e.dxf.get("width", 1.0)))
            elif t == "MTEXT":
                boxes.append(_text_bbox(
                    e.text, (e.dxf.insert.x, e.dxf.insert.y),
                    e.dxf.char_height, e.dxf.get("rotation", 0.0),
                    0, 3))
            elif t == "INSERT":
                for a in e.attribs:
                    boxes.append(_text_bbox(
                        a.dxf.text, (a.dxf.insert.x, a.dxf.insert.y),
                        a.dxf.height, a.dxf.get("rotation", 0.0),
                        a.dxf.get("halign", 0), a.dxf.get("valign", 0),
                        a.dxf.get("width", 1.0)))
                from ezdxf import bbox as _bbox
                ext = _bbox.extents([e])
                if ext.has_data:
                    boxes.append((ext.extmin.x, ext.extmin.y,
                                  ext.extmax.x, ext.extmax.y))
            elif t == "DIMENSION":
                mid = e.dxf.get("text_midpoint", None)
                if mid is not None:
                    txt = e.dxf.get("text", "") or "0000"
                    boxes.append(_text_bbox(
                        txt, (mid.x, mid.y), 30.0, 0.0, 1, 2))
        except Exception:
            continue
    return boxes


def _boxes_overlap(a, b, margin=3.0):
    return not (a[2] + margin <= b[0] or b[2] + margin <= a[0]
                or a[3] + margin <= b[1] or b[3] + margin <= a[1])


def _place_tag(piece, obstacles, height=None):
    """Plain tag number inside the piece, no text overlap.

    Phase 16 (Ahmed): when `height` is given it is THE unified
    tag text height for every piece -- no per-piece shrinking.
    Otherwise largest readable height first; candidate centres
    on a grid
    over the piece bbox plus the centroid, nearest-to-centroid
    first; the tag bbox (with margin) must lie inside the piece
    polygon and clear every existing text/insert bbox and every
    already-placed tag. Raises (flagged, never guessed/overlapped)
    if no placement exists.
    """
    from shapely.geometry import Polygon as ShPoly, box as sh_box
    poly = ShPoly(piece["path"])
    if not poly.is_valid:
        poly = poly.buffer(0)
    cx, cy = piece["centroid"]
    x0, y0, x1, y1 = piece["bbox"]
    cand = [(cx, cy)]
    n = 31
    for i in range(n):
        for j in range(n):
            cand.append((x0 + (x1 - x0) * i / (n - 1),
                         y0 + (y1 - y0) * j / (n - 1)))
    cand.sort(key=lambda q: math.hypot(q[0] - cx, q[1] - cy))
    label = piece["label"]
    heights = ((float(height),) if height else
               (42.0, 36.0, 30.0, 24.0, 18.0, 14.0))
    for height in heights:
        tw = len(label) * height * 0.85
        for qx, qy in cand:
            bb = (qx - tw / 2, qy - height / 2,
                  qx + tw / 2, qy + height / 2)
            if not poly.contains(sh_box(bb[0] - 3, bb[1] - 3,
                                        bb[2] + 3, bb[3] + 3)):
                continue
            if any(_boxes_overlap(bb, ob) for ob in obstacles):
                continue
            return qx, qy, height, bb
    raise PatternError(
        f"TAG_PLACEMENT: no non-overlapping position inside piece "
        f"{label} for its tag number; flagged, not overlapped.")


def _define_missing_tables(doc):
    """Define any referenced-but-undefined linetype/layer/style.

    Phase 15 shop mode preserves Ahmed's original file exactly;
    the Phase 14 AutoCAD refusal came from entities referencing
    a linetype with no LTYPE entry, so missing definitions are
    ADDED (entities/text untouched), never dropped.
    Returns the list of definitions added.
    """
    added = []
    lt_refs, layer_refs, style_refs = set(), set(), set()
    containers = list(doc.layouts) + list(doc.blocks)
    for cont in containers:
        for e in cont:
            if e.dxf.hasattr("linetype"):
                lt_refs.add(e.dxf.linetype)
            if e.dxf.hasattr("layer"):
                layer_refs.add(e.dxf.layer)
            if e.dxftype() in ("TEXT", "MTEXT", "ATTRIB", "ATTDEF"):
                style_refs.add(e.dxf.get("style", "Standard"))
    for layer in doc.layers:
        lt_refs.add(layer.dxf.get("linetype", "Continuous"))
    defined_lt = {lt.dxf.name for lt in doc.linetypes}
    for name in sorted(lt_refs - defined_lt
                       - {"ByLayer", "ByBlock"}):
        upper = name.upper()
        pattern = ([30.0, 15.0, -15.0]
                   if ("HIDDEN" in upper or "DASH" in upper)
                   else [0.0])
        doc.linetypes.add(name, pattern=pattern,
                          description="Defined by GAFY (was missing)")
        added.append(f"linetype:{name}")
    defined_layers = {l.dxf.name for l in doc.layers}
    for name in sorted(layer_refs - defined_layers):
        doc.layers.add(name)
        added.append(f"layer:{name}")
    defined_styles = {s.dxf.name for s in doc.styles}
    for name in sorted(style_refs - defined_styles):
        doc.styles.add(name)
        added.append(f"style:{name}")
    return added


def export_pattern_shop_dxf(result, path, job=None):
    """Shop drawing = Ahmed's original file, ONLY tag numbers added.

    Phase 15 (Ahmed, 2 Jan 2027): leave everything in the original
    exactly as it is (all entities, text, layers, legend, title);
    add only the plain tag number per piece — separate numbers,
    NO circles — placed inside each piece with no text-on-text
    overlap. Missing table definitions (linetype etc.) are added
    so AutoCAD opens the file; nothing is dropped or renamed.
    """
    import os
    src = result.get("source_path") or ""
    if not src or not os.path.exists(src):
        raise PatternError(
            "SHOP_SOURCE_MISSING: preserve-original shop export "
            "needs the source DXF path from extract_pattern().")
    doc = ezdxf.readfile(src)
    added_defs = _define_missing_tables(doc)
    result["shop_defined_tables"] = added_defs
    if "GAFY - Tag" not in doc.layers:
        doc.layers.add("GAFY - Tag", color=1)
    obstacles = _obstacle_bboxes(doc)
    msp = doc.modelspace()
    # Phase 16 (Ahmed): ONE unified tag text height for ALL tags.
    # Largest height (42 down to 10mm) at which every piece takes
    # its tag inside, clear of all existing text and other tags.
    # If no unified height fits every piece inside, that is
    # flagged loudly -- heights are never mixed silently.
    chosen = None
    for cand_h in [42.0 - 2.0 * i for i in range(17)]:  # 42..10
        trial_obstacles = list(obstacles)
        trial = []
        try:
            for p in result["pieces"]:
                qx, qy, _h, bb = _place_tag(p, trial_obstacles,
                                            height=cand_h)
                trial.append((p, qx, qy, bb))
                trial_obstacles.append(bb)
        except PatternError:
            continue
        chosen = (cand_h, trial)
        break
    if chosen is None:
        raise PatternError(
            "TAG_PLACEMENT: no single unified tag text height "
            "(42..10mm) fits every piece inside without text "
            "overlap; flagged for Ahmed (leader-outside exception "
            "needed), heights NOT mixed.")
    height, trial = chosen
    result["shop_tag_height"] = height
    placements = []
    for p, qx, qy, bb in trial:
        t = msp.add_text(p["label"], dxfattribs={
            "layer": "GAFY - Tag", "height": height})
        t.set_placement(
            (qx, qy),
            align=ezdxf.enums.TextEntityAlignment.MIDDLE_CENTER)
        obstacles.append(bb)
        placements.append({"tag": p["label"], "x": round(qx, 1),
                           "y": round(qy, 1), "height": height})
    result["shop_tag_placements"] = placements
    # Strict gate (Phase 14): audit FIXES count as failures.
    aud = doc.audit()
    if aud.errors or aud.fixes:
        raise PatternError(
            "SHOP_DXF_AUDIT: refusing to write shop drawing with "
            f"{len(aud.errors)} errors / {len(aud.fixes)} fixes: "
            + "; ".join(f.message for f in
                        (aud.errors + aud.fixes)[:5]))
    doc.saveas(path)
    return len(result["pieces"])


def pattern_audit_dict(result):
    return {
        "mode": "wall_pattern_waterjet",
        "thickness_mm": result["thickness_mm"],
        "exact_cut_zero_joint": True,
        "panels": [{"name": p["name"], "letter": p["letter"],
                    "bbox": [round(v, 2) for v in p["bbox"]],
                    "w": round(p["bbox"][2] - p["bbox"][0], 2),
                    "h": round(p["bbox"][3] - p["bbox"][1], 2)}
                   for p in result["panels"]],
        "panel_faces": result["panel_faces"],
        "legend": result["legend"],
        "pieces_total": len(result["pieces"]),
        "net_area_m2": result["net_area_m2"],
        "special_pieces": result["special_pieces"],
        "standard_rectangles": sum(
            1 for p in result["pieces"] if p["is_rect"]),
        "flags": result["audit"],
        "pieces": [{
            "panel": p["panel"], "tag": p["label"], "code": p["code"],
            "material": p["material"], "finish": p["finish"],
            "material_source": p["material_source"],
            "w": round(p["w"], 1), "h": round(p["h"], 1),
            "th_mm": result["thickness_mm"],
            "net_area_m2": round(p["area"] / 1e6, 4),
            "perimeter_mm": round(p["perimeter"]),
            "detail_ref": p["detail_ref"], "is_rect": p["is_rect"],
            "arcs": p["arcs"],
            "abb": [round(piece_abb(p)[1]), round(piece_abb(p)[2])],
            "abb_angle_deg": round(piece_abb(p)[3], 2),
            "bbox": [round(p["w"], 1), round(p["h"], 1)],
        } for p in result["pieces"]],
    }
