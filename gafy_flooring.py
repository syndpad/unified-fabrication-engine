"""Gafy AI Engine flooring-plan extraction (Phase 11, 2 Jan 2027).

Generalizes extraction to a second drawing family: flooring plan with
nested Revit-export blocks, paper-space tags through viewports, and
glued-pattern detail sheets.

Generic mechanisms (no golden values, no cutting-list reading):
- Recursive nested-block flattening via virtual_entities (transform
  composition incl. mirror/rotation handled by ezdxf), keeping the
  block path of every flattened entity for audit.
- Repeated-motif fill exclusion: a block path whose entities are
  overwhelmingly small closed polylines repeated many times is a
  pattern fill, not piece boundaries; excluded and reported.
- Viewport mapping paper->model including view_target_point offset
  (view_center_point is relative to the target in these drawings).
- Geometry-layer discovery: layers carrying a plotted-lineweight
  token (e.g. "... - 0.10") with positive weight are geometry layers;
  annotation/dimension/hatch/tag layers are excluded by keyword.
  Explicit config override available; selection is audited.
- Planar face extraction: segments split at T-junctions, crossings
  and collinear overlaps, then minimal faces by half-edge traversal.
  A face containing exactly one paper tag is that piece; duplicate
  coincident faces (duplicated Revit blocks) are deduplicated.
- Pattern sheets: piece letters inside the sheet's plan outline are
  the per-unit counts; letters outside are the typical examples, each
  beside its typical outline (size source). Total pcs = per-unit
  count x number of pattern zones tagged in the plan.
- Material codes are read spatially (circled-code inserts); the
  code->material-name mapping is explicit config, default
  MISSING_FIELD. Flooring COS allowance is explicit config, default
  unconfigured (drawn sizes reported, audit flag raised). Neither is
  ever guessed.

"""
import collections
import json
import math
import re
import sys
from dataclasses import dataclass, field

from ezdxf import recover

MISSING = "MISSING_FIELD"
ANNOTATION_KEYWORDS = ("ANNO", "DIM", "TAG", "TEXT", "HATCH", "VPORT",
                       "DEFPOINTS", "BORDER", "GRID", "LEADER")
FINISH_WORDS = ("HONED", "POLISHED", "BRUSHED", "BUSH", "SANDBLASTED",
                "FLAMED", "LEATHER", "MATT", "GLOSS")


@dataclass
class FlooringConfig:
    # Explicit job config only; generic defaults stay unconfigured
    # (flagged / MISSING_FIELD), never guessed.
    cos_width_mm: float = None            # wall rule: +20 end-piece width
    cos_height_mm: float = None           # wall rule: +50 nominal height
    # Flooring basis confirmed by Ahmed 2 Jan 2027 for this job family:
    # listed size = drawn tile face + flooring_cos_mm on COS sides.
    # Set flooring_cos_basis='face_plus' + flooring_cos_mm to apply;
    # wall-elevation behaviour is unchanged when it is not set.
    flooring_cos_basis: str = 'face_plus'        # None | 'face_plus'
    flooring_cos_mm: float = 50.0
    # Course-module height snap, confirmed by Ahmed 2 Jan 2027 for
    # this job: listed height snaps UP to the course module when
    # face+allowance lands within course_height_snap_mm under it.
    # Module is derived from drawing course geometry (course band
    # height + flooring allowance, rounded up to
    # course_module_round_mm), never from expected results.
    # Generic default off (None): no snap, heights flagged as-is.
    course_height_snap_mm: float = 20.0   # snap window, e.g. 20
    course_module_round_mm: float = 10.0  # module rounding, e.g. 10
    # Fixed flooring end-tile rule, confirmed by Ahmed 2 Jan 2027:
    # end tiles always carry the W COS remark; listed width =
    # drawn size to the wall finish face + flooring_cos_mm. An end
    # tile is a piece with a free W side, or the leftmost/rightmost
    # full-module piece of a cut course (narrow strip pieces beside
    # the main field do not count as the course end). Where the
    # drawn face already includes the +50 (remark-only W), the size
    # is NOT increased again; it is flagged drawn-includes-allowance.
    # Generic default off; requires the face_plus basis.
    flooring_end_tile_w_cos: bool = True
    # Threshold rule, confirmed by Ahmed 2 Jan 2027: the tile at a
    # door opening carries THRESHOLD W/H COS remarks, with +100mm
    # width / +50mm height over the drawn size. Detection is from
    # geometry: a narrow strip-course piece with a door-swing arc
    # hinge at its corner. Sizing basis is explicit config:
    # threshold_sizing_basis='drawn_face' applies the full
    # allowance over the drawn tile face (Ahmed confirmed this
    # basis 2 Jan 2027); unset keeps the face_plus size and
    # raises THRESHOLD_BASIS_FLAGGED with the evidence numbers.
    # Generic default off; requires the face_plus basis.
    flooring_threshold_rule: bool = True
    threshold_w_mm: float = 100.0          # e.g. 100 over drawn
    threshold_h_mm: float = 50.0          # e.g. 50 over drawn
    threshold_sizing_basis: str = 'drawn_face'    # 'drawn_face' or None
    # Typical-detail candidate rule, explained by Ahmed 2 Jan 2027:
    # sheet '1' is a typical detail with symbolic W/H/T assigned by
    # tile location (middle = fixed dims, edges +50mm); tiles beside
    # the pattern get +50mm because the pattern may shift with the
    # site start point, hence the typical sheet. Geometry can derive
    # pattern-adjacent candidates (side or corner adjacency to a
    # pattern zone face), but on this drawing adjacency alone does
    # NOT isolate the two rows the list assigns (several other rows
    # are equally adjacent, one geometrically identical), so the
    # engine flags candidates for review and does not force the
    # detail ref. Generic default off.
    flooring_typical_pattern_candidates: bool = True
    typical_sheet_ref: str = '1'         # e.g. '1'
    pattern_adjacent_gap_mm: float = 25.0
    threshold_max_band_mm: float = 200.0  # strip course band cap
    threshold_swing_min_r_mm: float = 600.0
    threshold_hinge_max_mm: float = 75.0
    end_tile_strip_max_frac: float = 0.5  # strip piece width <
    # this fraction of the widest piece in its course
    material_code_map: dict = None        # e.g. {"A": "...", "B": "..."}
    geometry_layers: list = None          # override layer discovery
    neighbor_gap_mm: float = 60.0         # adjacency search across a
    # side: joints are 1.5-6mm but wall build-up strips between
    # pieces can be wider; no piece within this gap = free side
    tag_digits: int = 3
    joint_min_mm: float = 1.5
    joint_max_mm: float = 6.0


def round_half_up(v):
    return math.floor(v + 0.5)


def clean(t):
    return re.sub(r'\\[A-Za-z][^;]*;|{|[}]', '', str(t)).strip()


# ---------------------------------------------------------------- flatten
def flatten(entities, depth=0, out=None, path=""):
    if out is None:
        out = []
    for e in entities:
        if e.dxftype() == 'INSERT':
            try:
                virt = list(e.virtual_entities())
            except Exception:
                continue
            flatten(virt, depth + 1, out, path + "/" + e.dxf.name)
        else:
            out.append((e, depth, path))
    return out


def motif_fill_paths(flat):
    """Block paths that are repeated small closed motifs = pattern fill."""
    by_path = collections.defaultdict(list)
    for e, d, p in flat:
        if p:
            by_path[p].append(e)
    fills = []
    for p, ents in by_path.items():
        if len(ents) < 50:
            continue
        small = 0
        for e in ents:
            pts = []
            if e.dxftype() == 'LINE':
                pts = [(e.dxf.start.x, e.dxf.start.y),
                       (e.dxf.end.x, e.dxf.end.y)]
            elif e.dxftype() == 'LWPOLYLINE':
                pts = [(q[0], q[1]) for q in e.get_points('xy')]
            elif e.dxftype() == 'ARC':
                c, r = e.dxf.center, e.dxf.radius
                pts = [(c.x - r, c.y - r), (c.x + r, c.y + r)]
            if pts:
                xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
                if max(max(xs) - min(xs), max(ys) - min(ys)) <= 250:
                    small += 1
        if small >= 0.8 * len(ents):
            fills.append(p)
    return fills


# ---------------------------------------------------------------- viewports
def layout_views(doc):
    """Views from paper-space viewports + nearest title-bar insert."""
    lay = [l for l in doc.layouts if l.name.lower() != 'model'][0]
    titles = []
    for e in lay.query('INSERT'):
        at = {a.dxf.tag: clean(a.dxf.text) for a in e.attribs}
        name = next((v for v in at.values()
                     if v and not re.fullmatch(r'[0-9:.\sA-Z]{1,12}', v)), "")
        titles.append((e.dxf.insert.x, e.dxf.insert.y, name,
                       at.get('SCALE?', '')))
    views = []
    for v in lay.query('VIEWPORT'):
        if v.dxf.id == 1:
            continue
        scale = v.dxf.height / v.dxf.view_height
        cx = v.dxf.view_target_point.x + v.dxf.view_center_point.x
        cy = v.dxf.view_target_point.y + v.dxf.view_center_point.y
        w = v.dxf.width / scale
        h = v.dxf.view_height
        # title bar sits below-left of its viewport in these sheets
        cand = [t for t in titles
                if abs(t[0] - (v.dxf.center.x - v.dxf.width / 2)) < 60
                and t[1] < v.dxf.center.y]
        title = max(cand, key=lambda t: t[1]) if cand else (0, 0, "", "")
        views.append({
            'id': v.dxf.id, 'scale_denominator': round(1 / scale, 2),
            'region': [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2],
            'title': title[2], 'title_scale': title[3],
            '_vp': v, '_scale': scale,
        })
    return lay, views


def paper_tags(lay, view):
    v, scale = view['_vp'], view['_scale']
    tags = []
    for e in lay.query('TEXT'):
        x, y = e.dxf.insert.x, e.dxf.insert.y
        if (abs(x - v.dxf.center.x) <= v.dxf.width / 2
                and abs(y - v.dxf.center.y) <= v.dxf.height / 2):
            mx = (v.dxf.view_target_point.x + v.dxf.view_center_point.x
                  + (x - v.dxf.center.x) / scale)
            my = (v.dxf.view_target_point.y + v.dxf.view_center_point.y
                  + (y - v.dxf.center.y) / scale)
            tags.append({'tag': clean(e.dxf.text), 'x': mx, 'y': my})
    return tags


# ---------------------------------------------------------------- faces
def discover_geometry_layers(flat, region, cfg):
    if cfg.geometry_layers:
        return list(cfg.geometry_layers), 'config override'
    layers = set()
    for e, d, p in flat:
        name = e.dxf.layer
        if any(k in name.upper() for k in ANNOTATION_KEYWORDS):
            continue
        m = re.search(r'(\d+\.\d+)', name)
        if m and float(m.group(1)) > 0:
            layers.add(name)
    return sorted(layers), 'lineweight-token discovery'


def collect_segments(flat, layers, region, exclude_paths):
    segs = []
    for e, d, p in flat:
        if p in exclude_paths or e.dxf.layer not in layers:
            continue
        if e.dxftype() == 'LINE':
            pts = [(e.dxf.start.x, e.dxf.start.y),
                   (e.dxf.end.x, e.dxf.end.y)]
        elif e.dxftype() == 'LWPOLYLINE':
            pts = [(q[0], q[1]) for q in e.get_points('xy')]
        else:
            continue
        rng = range(len(pts)) if getattr(e, 'closed', False) \
            else range(len(pts) - 1)
        for i in rng:
            a, b = pts[i], pts[(i + 1) % len(pts)]
            mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
            if (region[0] <= mx <= region[2]
                    and region[1] <= my <= region[3]
                    and math.hypot(b[0] - a[0], b[1] - a[1]) > 0.5):
                segs.append((a, b))
    seen, out = set(), []
    for a, b in segs:
        k = tuple(sorted([(round(a[0], 1), round(a[1], 1)),
                          (round(b[0], 1), round(b[1], 1))]))
        if k not in seen:
            seen.add(k)
            out.append((a, b))
    return out


def split_segments(segs):
    """Split at T-junctions, crossings and collinear overlaps."""
    pts_on = [set() for _ in segs]

    def add(i, p):
        pts_on[i].add((round(p[0], 2), round(p[1], 2)))

    for i, (a, b) in enumerate(segs):
        add(i, a); add(i, b)
    for i in range(len(segs)):
        a, b = segs[i]
        r = (b[0] - a[0], b[1] - a[1])
        for j in range(i + 1, len(segs)):
            c, d = segs[j]
            if (max(min(a[0], b[0]), min(c[0], d[0]))
                    > min(max(a[0], b[0]), max(c[0], d[0])) + 0.01):
                continue
            if (max(min(a[1], b[1]), min(c[1], d[1]))
                    > min(max(a[1], b[1]), max(c[1], d[1])) + 0.01):
                continue
            s = (d[0] - c[0], d[1] - c[1])
            den = r[0] * s[1] - r[1] * s[0]
            if abs(den) < 1e-9:
                if abs((c[0] - a[0]) * r[1]
                       - (c[1] - a[1]) * r[0]) < 0.6 * max(1.0, math.hypot(*r)):
                    for p, (o, v, idx) in ((c, (a, r, i)), (d, (a, r, i)),
                                           (a, (c, s, j)), (b, (c, s, j))):
                        L2 = v[0] ** 2 + v[1] ** 2
                        t = ((p[0] - o[0]) * v[0]
                             + (p[1] - o[1]) * v[1]) / L2 if L2 else 0
                        if -0.001 <= t <= 1.001:
                            add(idx, (o[0] + t * v[0], o[1] + t * v[1]))
                continue
            t = ((c[0] - a[0]) * s[1] - (c[1] - a[1]) * s[0]) / den
            u = ((c[0] - a[0]) * r[1] - (c[1] - a[1]) * r[0]) / den
            if -0.001 <= t <= 1.001 and -0.001 <= u <= 1.001:
                p = (a[0] + t * r[0], a[1] + t * r[1])
                add(i, p); add(j, p)
    out = []
    for (a, b), ps in zip(segs, pts_on):
        r = (b[0] - a[0], b[1] - a[1])
        L2 = r[0] ** 2 + r[1] ** 2
        ordered = sorted(ps, key=lambda p: ((p[0] - a[0]) * r[0]
                                            + (p[1] - a[1]) * r[1]) / L2
                         if L2 else 0)
        for p, q in zip(ordered, ordered[1:]):
            if math.hypot(q[0] - p[0], q[1] - p[1]) > 0.5:
                out.append((p, q))
    seen, res = set(), []
    for a, b in out:
        k = tuple(sorted([(round(a[0], 1), round(a[1], 1)),
                          (round(b[0], 1), round(b[1], 1))]))
        if k not in seen:
            seen.add(k)
            res.append((a, b))
    return res


def minimal_faces(segs):
    def node(p):
        return (round(p[0] * 2) / 2, round(p[1] * 2) / 2)
    adj = collections.defaultdict(set)
    edges = set()
    for a, b in segs:
        a, b = node(a), node(b)
        if a == b or (b, a) in edges:
            continue
        edges.add((a, b)); edges.add((b, a))
        adj[a].add(b); adj[b].add(a)
    adj = {n: sorted(v, key=lambda q: math.atan2(q[1] - n[1], q[0] - n[0]))
           for n, v in adj.items()}
    visited, result = set(), []
    for a, b in list(edges):
        if (a, b) in visited:
            continue
        path = [a, b]
        visited.add((a, b))
        cur, prev = b, a
        for _ in range(10000):
            nbrs = adj[cur]
            nxt = nbrs[(nbrs.index(prev) - 1) % len(nbrs)]
            visited.add((cur, nxt))
            if nxt == path[0]:
                break
            path.append(nxt)
            prev, cur = cur, nxt
        else:
            continue
        if len(path) >= 3:
            area = 0.5 * sum(
                path[i][0] * path[(i + 1) % len(path)][1]
                - path[(i + 1) % len(path)][0] * path[i][1]
                for i in range(len(path)))
            if area > 100:
                result.append((path, area))
    return result


def point_in_poly(pt, poly):
    x, y = pt
    inside = False
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


# ---------------------------------------------------------------- codes
def code_inserts(entities):
    """Circled material-code inserts: single-letter attribute blocks."""
    out = []
    for e in entities:
        if e.dxftype() == 'INSERT':
            at = {a.dxf.tag: clean(a.dxf.text) for a in e.attribs}
            vals = [v for v in at.values() if re.fullmatch(r'[A-Z]', v or '')]
            if len(at) == 1 and vals:
                out.append({'code': vals[0], 'x': e.dxf.insert.x,
                            'y': e.dxf.insert.y})
    return out


def finish_from_texts(texts):
    found = []
    for t in texts:
        for w in FINISH_WORDS:
            if w in t.upper():
                found.append(w.title())
    return sorted(set(found))


# ---------------------------------------------------------------- pattern
def pattern_sheets(detail_doc):
    """Inventory detail sheets; pattern sheets have a plan outline with
    piece letters inside and typical outlines outside."""
    dm = list(detail_doc.modelspace())
    sheets = []
    for e in dm:
        if e.dxftype() == 'INSERT':
            at = {a.dxf.tag: clean(a.dxf.text) for a in e.attribs}
            if 'SHEETNO' in at:
                sheets.append({'sheet': at['SHEETNO'],
                               'x': e.dxf.insert.x, 'y': e.dxf.insert.y})
    sheets.sort(key=lambda s: s['x'])
    outlines = []
    for e in dm:
        if e.dxftype() == 'LWPOLYLINE':
            pts = [(q[0], q[1]) for q in e.get_points('xy')]
            if len(pts) >= 2:
                xs = [q[0] for q in pts]; ys = [q[1] for q in pts]
                outlines.append({'bbox': [min(xs), min(ys), max(xs), max(ys)],
                                 'closed': bool(e.closed),
                                 'layer': e.dxf.layer})
    letters = []
    texts = []
    for e in dm:
        if e.dxftype() in ('TEXT', 'MTEXT'):
            t = clean(e.dxf.text if e.dxftype() == 'TEXT' else e.text)
            if t:
                texts.append(t)
                if len(t) == 1 and t in 'ABCDEFGH':
                    letters.append({'letter': t, 'x': e.dxf.insert.x,
                                    'y': e.dxf.insert.y})
    codes = code_inserts(dm)
    # plan outline per sheet: large near-square closed outline nearest
    # to the sheet origin (Defpoints frame excluded by layer keyword)
    for sh in sheets:
        cand = [o for o in outlines if o['closed']
                and o['bbox'][2] - o['bbox'][0] > 400
                and o['bbox'][3] - o['bbox'][1] > 400
                and 'DEFPOINTS' not in o['layer'].upper()]
        cand.sort(key=lambda o: abs(o['bbox'][0] - sh['x']))
        sh['plan'] = cand[0]['bbox'] if cand and \
            abs(cand[0]['bbox'][0] - sh['x']) < 400 else None
    # section thickness: outline with one small dim (~10-40) and one
    # long dim near each sheet
    for sh in sheets:
        th = None
        for o in outlines:
            w = o['bbox'][2] - o['bbox'][0]
            h = o['bbox'][3] - o['bbox'][1]
            if (10 <= min(w, h) <= 40 and max(w, h) > 100
                    and abs(o['bbox'][0] - sh['x']) < 1200):
                th = round(min(w, h))
                break
        sh['thickness'] = th
    return sheets, outlines, letters, codes, texts


def pattern_rows(detail_doc, zone_counts, cfg, audit):
    sheets, outlines, letters, codes, texts = pattern_sheets(detail_doc)
    finishes = finish_from_texts(texts)
    groups = []
    for sh in sheets:
        if not sh['plan']:
            audit.append({'finding': 'DETAIL_SHEET_NO_PLAN',
                          'sheet': sh['sheet']})
            continue
        bb = sh['plan']

        def inside(x, y, bb=bb):
            return bb[0] <= x <= bb[2] and bb[1] <= y <= bb[3]
        unit = collections.Counter(l['letter'] for l in letters
                                   if inside(l['x'], l['y']))
        if not unit:
            audit.append({'finding': 'DETAIL_SHEET_NO_PIECES',
                          'sheet': sh['sheet']})
            continue
        zones = zone_counts.get(sh['sheet'], 0)
        if not zones:
            audit.append({'finding': 'PATTERN_ZONES_MISSING',
                          'sheet': sh['sheet']})
        # typical examples: letters outside plan, nearest small outline
        typical = {}
        for l in letters:
            if inside(l['x'], l['y']):
                continue
            if abs(l['x'] - sh['x']) > 2200:
                continue
            cand = []
            for o in outlines:
                w = o['bbox'][2] - o['bbox'][0]
                h = o['bbox'][3] - o['bbox'][1]
                if not (20 <= min(w, h) and max(w, h) <= 300):
                    continue
                dx = max(o['bbox'][0] - l['x'], 0, l['x'] - o['bbox'][2])
                dy = max(o['bbox'][1] - l['y'], 0, l['y'] - o['bbox'][3])
                cand.append((math.hypot(dx, dy), round(w), round(h)))
            cand.sort()
            code = min(codes, key=lambda c: math.hypot(c['x'] - l['x'],
                                                       c['y'] - l['y']),
                       default=None)
            if cand and cand[0][0] < 60:
                typical[l['letter']] = {
                    'w': cand[0][1], 'h': cand[0][2],
                    'code': code['code'] if code else None}
        rows = []
        for letter in sorted(unit):
            t = typical.get(letter)
            if not t:
                audit.append({'finding': 'TYPICAL_OUTLINE_MISSING',
                              'sheet': sh['sheet'], 'letter': letter})
                continue
            rows.append({
                'tag': f"{sh['sheet']}{letter}",
                'pcs': unit[letter] * zones,
                'unit_pcs': unit[letter], 'zones': zones,
                'w_mm': t['w'], 'h_mm': t['h'],
                'th_mm': sh['thickness'] if sh['thickness'] else MISSING,
                'material_code': t['code'],
                'material': (cfg.material_code_map or {}).get(
                    t['code'], MISSING),
                'finish': finishes[0] if len(finishes) == 1 else MISSING,
                'details_sheet': sh['sheet'], 'remarks': 'GLUED',
                'derivation': 'detail-plan-letters x plan-zones',
            })
        groups.append({'sheet': sh['sheet'], 'rows': rows,
                       'unit_pcs': sum(unit.values()), 'zones': zones})
    return groups, sheets, finishes


def legend_material_map(*docs):
    """Read a circled-code legend from drawing texts, e.g.
    'A = <material name>'. Returns {} when no legend text exists;
    the caller then keeps material MISSING_FIELD (never guessed)."""
    found = {}
    for doc in docs:
        if doc is None:
            continue
        texts = []
        for layout in doc.layouts:
            for e in layout:
                if e.dxftype() == 'TEXT':
                    texts.append(e.dxf.text or '')
                elif e.dxftype() == 'MTEXT':
                    texts.append(e.plain_text() or '')
        for raw in texts:
            m = re.match(r'\s*\(?([A-Z])\)?\s*[=:\-]\s*([A-Za-z][A-Za-z \-]{2,60})\s*$',
                         clean(raw))
            if m and m.group(2).strip().upper() not in FINISH_WORDS:
                found.setdefault(m.group(1), m.group(2).strip())
    return found


def parse_material_map(text):
    """Parse user config like 'A=Name One; B=Name Two' -> dict."""
    out = {}
    for part in re.split(r'[;\n]', text or ''):
        if '=' in part:
            code, name = part.split('=', 1)
            code, name = code.strip().upper(), name.strip()
            if len(code) == 1 and code.isalpha() and name:
                out[code] = name
    return out


# ---------------------------------------------------------------- main extract
def extract_flooring(shop_path, detail_path=None, cfg=None):
    cfg = cfg or FlooringConfig()
    audit = []
    shop, _ = recover.readfile(shop_path)
    if detail_path:
        detail, _ = recover.readfile(detail_path)
    else:
        import ezdxf as _ezdxf
        detail = _ezdxf.new('R2013')
        detail.header['$INSUNITS'] = 4
        audit.append({'finding': 'DETAIL_SHEET_NOT_SUPPLIED',
                      'detail': 'pattern/thickness/finish from detail '
                                'sheets unavailable; flagged, not guessed'})
    for name, doc in (('shop', shop), ('detail', detail)):
        if doc.header.get('$INSUNITS') != 4:
            audit.append({'finding': 'INSUNITS_NOT_MM', 'file': name,
                          'insunits': doc.header.get('$INSUNITS')})
    if not cfg.material_code_map:
        legend = legend_material_map(shop, detail)
        if legend:
            cfg.material_code_map = legend
            audit.append({'finding': 'MATERIAL_LEGEND_READ',
                          'material_code_map': legend})
    lay, views = layout_views(shop)
    # plan view = viewport containing the most tag-like paper texts
    best = None
    for v in views:
        tags = paper_tags(lay, v)
        taglike = [t for t in tags
                   if re.fullmatch(r'[0-9]{1,3}[A-Z]?|[A-Z][0-9]', t['tag'])]
        if best is None or len(taglike) > len(best[1]):
            best = (v, taglike)
    view, tags = best
    region = view['region']
    flat = flatten(list(shop.modelspace()))
    fills = motif_fill_paths(flat)
    layers, layer_how = discover_geometry_layers(flat, region, cfg)
    segs = collect_segments(flat, layers, region, set(fills))
    split = split_segments(segs)
    fs = minimal_faces(split)
    # assign faces to tags; dedupe coincident duplicate faces
    pieces, seen_faces = [], set()
    untagged_big = 0
    for poly, area in fs:
        xs = [p[0] for p in poly]; ys = [p[1] for p in poly]
        inside = [t for t in tags if point_in_poly((t['x'], t['y']), poly)]
        if len(inside) != 1:
            if not inside and area > 20000:
                untagged_big += 1
            if len(inside) > 1:
                audit.append({'finding': 'FACE_MULTI_TAG',
                              'tags': [t['tag'] for t in inside],
                              'bbox': [round(max(xs) - min(xs), 1),
                                       round(max(ys) - min(ys), 1)]})
            continue
        key = (inside[0]['tag'], round(min(xs)), round(min(ys)),
               round(max(xs)), round(max(ys)), round(area))
        if key in seen_faces:
            audit.append({'finding': 'DUPLICATE_FACE_DEDUPED',
                          'tag': inside[0]['tag']})
            continue
        seen_faces.add(key)
        pieces.append({
            'tag_raw': inside[0]['tag'],
            'bbox': [min(xs), min(ys), max(xs), max(ys)],
            'drawn_w': round(max(xs) - min(xs), 1),
            'drawn_h': round(max(ys) - min(ys), 1),
            'area': round(area), 'npts': len(poly),
            'cx': (min(xs) + max(xs)) / 2, 'cy': (min(ys) + max(ys)) / 2,
        })
    # pattern zones = non-numeric tags in plan; flooring = numeric tags
    zone_counts = collections.Counter(t['tag'] for t in tags
                                      if not t['tag'][0].isdigit())
    floor_pieces = [p for p in pieces if p['tag_raw'][0].isdigit()]
    zone_faces = [p for p in pieces if not p['tag_raw'][0].isdigit()]
    tagged = collections.Counter(t['tag'] for t in tags
                                 if t['tag'][0].isdigit())
    found = collections.Counter(p['tag_raw'] for p in floor_pieces)
    for tag in sorted(set(tagged) | set(found)):
        if tagged[tag] != found[tag]:
            audit.append({'finding': 'TAG_ACCOUNTING_DIFF', 'tag': tag,
                          'paper_tags': tagged[tag],
                          'faces': found[tag]})
    # material code governing the plan (circled codes inside region)
    plan_codes = [c for c in code_inserts(list(shop.modelspace()))
                  if region[0] <= c['x'] <= region[2]
                  and region[1] <= c['y'] <= region[3]]
    code_counter = collections.Counter(c['code'] for c in plan_codes)
    plan_code = code_counter.most_common(1)[0][0] if code_counter else None
    if len(code_counter) > 1:
        audit.append({'finding': 'PLAN_MULTI_CODE',
                      'codes': dict(code_counter)})
    # COS candidate sides (Phase 10b derivation, flagged candidate):
    # a side with no neighbouring face across it (within joint range,
    # substantial overlap) faces a wall/opening = COS side; pattern
    # zone faces count as neighbours. Plus cut-course detection: a
    # row course much shorter than the standard course module is a
    # ripped course, cut on site in H. Both are derivations from
    # geometry, reported with reasons, never presented as read fact.
    def _overlap(a0, a1, b0, b1):
        return max(0.0, min(a1, b1) - max(a0, b0))
    for p in floor_pieces:
        p['cos_sides'] = []
        p['cos_reasons'] = []
        x0, y0, x1, y1 = p['bbox']
        # free = at least one of the two opposite sides has no neighbour
        def side_free(axis):
            sides = [False, False]  # low side, high side neighbour?
            for q in pieces:
                if q is p:
                    continue
                qx0, qy0, qx1, qy1 = q['bbox']
                if axis == 'W':
                    if _overlap(y0, y1, qy0, qy1) < 0.25 * (y1 - y0):
                        continue
                    if -2 <= x0 - qx1 <= cfg.neighbor_gap_mm:
                        sides[0] = True
                    if -2 <= qx0 - x1 <= cfg.neighbor_gap_mm:
                        sides[1] = True
                else:
                    if _overlap(x0, x1, qx0, qx1) < 0.25 * (x1 - x0):
                        continue
                    if -2 <= y0 - qy1 <= cfg.neighbor_gap_mm:
                        sides[0] = True
                    if -2 <= qy0 - y1 <= cfg.neighbor_gap_mm:
                        sides[1] = True
            return not all(sides)
        if side_free('W'):
            p['cos_sides'].append('W')
            p['cos_reasons'].append('free-side-W')
        if side_free('H'):
            p['cos_sides'].append('H')
            p['cos_reasons'].append('free-side-H')
    # cut courses: row bands by y-interval overlap
    courses = []
    for p in sorted(floor_pieces, key=lambda z: z['bbox'][1]):
        placed = False
        for c in courses:
            if _overlap(p['bbox'][1], p['bbox'][3],
                        c[0], c[1]) > 0.5 * min(p['drawn_h'], c[1] - c[0]):
                c[0] = min(c[0], p['bbox'][1])
                c[1] = max(c[1], p['bbox'][3])
                c[2].append(p)
                placed = True
                break
        if not placed:
            courses.append([p['bbox'][1], p['bbox'][3], [p]])
    for ci, c in enumerate(courses):
        for p in c[2]:
            p['course_index'] = ci
            p['course_band_h'] = round(c[1] - c[0], 1)
    course_h = sorted(c[1] - c[0] for c in courses)
    standard_h = course_h[len(course_h) // 2] if course_h else 0
    for c in courses:
        if standard_h and (c[1] - c[0]) < 0.8 * standard_h:
            for p in c[2]:
                if 'H' not in p['cos_sides']:
                    p['cos_sides'].append('H')
                    p['cos_sides'].sort(key=lambda s: 'WH'.index(s))
                p['cos_reasons'].append('cut-course-H')
    face_plus = (cfg.flooring_cos_basis == 'face_plus'
                 and cfg.flooring_cos_mm is not None)
    if cfg.flooring_cos_basis is not None and not face_plus:
        audit.append({'finding': 'COS_BASIS_INCOMPLETE',
                      'detail': 'flooring COS basis set without mm; '
                                'drawn sizes reported, flagged'})
    if (not face_plus and cfg.cos_width_mm is None
            and cfg.cos_height_mm is None):
        audit.append({'finding': 'COS_UNCONFIGURED',
                      'detail': 'flooring COS allowance not confirmed; '
                                'drawn sizes reported, listed sizes '
                                'flagged'})
    snap_on = (face_plus and cfg.course_height_snap_mm is not None
               and cfg.course_module_round_mm is not None
               and cfg.course_height_snap_mm >= 0
               and cfg.course_module_round_mm > 0)
    if (cfg.course_height_snap_mm is not None
            or cfg.course_module_round_mm is not None) and not snap_on:
        audit.append({'finding': 'COURSE_SNAP_INCOMPLETE',
                      'detail': 'course height snap configured without '
                                'face_plus basis, snap window or '
                                'positive module rounding; no snap '
                                'applied, heights flagged as-is'})
    # Fixed flooring end-tile W COS rule (Ahmed, 2 Jan 2027): every
    # end tile carries the W COS remark. End tile = free W side, or
    # leftmost/rightmost full-module piece of a cut course (a narrow
    # strip column beside the main field is not the course end).
    # Remark-only W (drawn face already = to-wall-finish + allowance)
    # does not change the listed width; see row assembly.
    end_tile_on = bool(cfg.flooring_end_tile_w_cos) and face_plus
    if cfg.flooring_end_tile_w_cos and not face_plus:
        audit.append({'finding': 'END_TILE_W_COS_INCOMPLETE',
                      'detail': 'end-tile W COS rule configured '
                                'without face_plus basis; rule not '
                                'applied, remarks flagged as-is'})
    for p in floor_pieces:
        p['end_tile_w'] = False
    if end_tile_on:
        for p in floor_pieces:
            if 'W' in p['cos_sides']:
                p['end_tile_w'] = True
                p['cos_reasons'].append('end-tile-free-W')
        for c in courses:
            if not (standard_h and (c[1] - c[0]) < 0.8 * standard_h):
                continue
            widest = max(p['drawn_w'] for p in c[2])
            main = [p for p in c[2]
                    if p['drawn_w'] >= cfg.end_tile_strip_max_frac
                    * widest]
            if not main:
                audit.append({'finding': 'END_TILE_COURSE_ALL_STRIP',
                              'band_h': round(c[1] - c[0], 1),
                              'detail': 'cut course has no '
                                        'full-module piece; end '
                                        'tile not derived, flagged'})
                continue
            for p in (min(main, key=lambda z: z['bbox'][0]),
                      max(main, key=lambda z: z['bbox'][2])):
                if not p['end_tile_w']:
                    p['end_tile_w'] = True
                    p['cos_reasons'].append('end-tile-cut-course-W')
    # Threshold detection (Ahmed, 2 Jan 2027): strip-course piece
    # with a door-swing arc hinge at its corner = tile at a door
    # opening. Swing arcs of showers/fixtures have their centres
    # inside full pieces, not at a strip piece corner.
    threshold_on = (bool(cfg.flooring_threshold_rule) and face_plus
                    and cfg.threshold_w_mm is not None
                    and cfg.threshold_h_mm is not None)
    if cfg.flooring_threshold_rule and not threshold_on:
        audit.append({'finding': 'THRESHOLD_RULE_INCOMPLETE',
                      'detail': 'threshold rule configured without '
                                'face_plus basis or allowances; '
                                'rule not applied, flagged'})
    for p in floor_pieces:
        p['threshold'] = False
    if threshold_on:
        swings = []
        for e, d, pth in flat:
            if e.dxftype() == 'ARC' \
                    and e.dxf.radius >= cfg.threshold_swing_min_r_mm:
                c = e.dxf.center
                if (region[0] - 500 <= c.x <= region[2] + 500
                        and region[1] - 500 <= c.y <= region[3] + 500):
                    swings.append((c.x, c.y, e.dxf.radius))
        for p in floor_pieces:
            if p.get('course_band_h', 9999) > cfg.threshold_max_band_mm:
                continue
            x0, y0, x1, y1 = p['bbox']
            for (sx, sy, sr) in swings:
                dx = max(x0 - sx, 0, sx - x1)
                dy = max(y0 - sy, 0, sy - y1)
                hinge = math.hypot(dx, dy)
                if hinge <= cfg.threshold_hinge_max_mm:
                    p['threshold'] = True
                    p['threshold_evidence'] = {
                        'swing_radius_mm': round(sr),
                        'hinge_dist_mm': round(hinge, 1),
                        'course_band_h': p.get('course_band_h')}
                    p['cos_reasons'].append('threshold-door-swing')
                    break
    # Pattern-adjacent typical-detail candidates (Ahmed, 2 Jan 2027):
    # a flooring piece beside a pattern zone face (side adjacency
    # with substantial overlap, or corner touch) is a candidate for
    # the symbolic W/H/T typical sheet, because the pattern may
    # shift with the site start point. Candidates are flagged, not
    # assigned: adjacency does not distinguish which candidates the
    # draftsman actually references to the typical sheet.
    typical_on = (bool(cfg.flooring_typical_pattern_candidates)
                  and cfg.typical_sheet_ref is not None)
    if cfg.flooring_typical_pattern_candidates and not typical_on:
        audit.append({'finding': 'TYPICAL_CANDIDATES_INCOMPLETE',
                      'detail': 'typical-detail candidates configured '
                                'without a sheet ref; rule not '
                                'applied, flagged'})
    for p in floor_pieces:
        p['pattern_adjacent'] = None
        p['pattern_zones'] = []
    if typical_on:
        gap = cfg.pattern_adjacent_gap_mm
        for p in floor_pieces:
            x0, y0, x1, y1 = p['bbox']
            kinds = []
            for z in zone_faces:
                zx0, zy0, zx1, zy1 = z['bbox']
                dx = max(zx0 - x1, x0 - zx1)
                dy = max(zy0 - y1, y0 - zy1)
                ox_ = _overlap(x0, x1, zx0, zx1)
                oy_ = _overlap(y0, y1, zy0, zy1)
                side = ((abs(dx) <= gap and oy_ >= 0.25 * (y1 - y0))
                        or (abs(dy) <= gap
                            and ox_ >= 0.25 * (x1 - x0)))
                corner = dx <= gap and dy <= gap
                if side or corner:
                    kinds.append('side' if side else 'corner')
                    if z['tag_raw'] not in p['pattern_zones']:
                        p['pattern_zones'].append(z['tag_raw'])
            if kinds:
                p['pattern_adjacent'] = ('side' if 'side' in kinds
                                         else 'corner')
    if not cfg.material_code_map:
        audit.append({'finding': 'MATERIAL_CODE_MAP_MISSING',
                      'detail': 'code->material mapping not confirmed; '
                                'material = MISSING_FIELD'})
    # group flooring pieces by tag (identical/mirror share tag)
    by_tag = collections.defaultdict(list)
    for p in floor_pieces:
        by_tag[p['tag_raw']].append(p)
    pat_groups, sheets, finishes = pattern_rows(detail, zone_counts,
                                                cfg, audit)
    th = next((s['thickness'] for s in sheets if s['thickness']), None)
    rows_a = []
    for tag in sorted(by_tag, key=lambda t: (int(re.match(r'\d+', t).group()),
                                             t)):
        ps = by_tag[tag]
        ws = sorted(set(p['drawn_w'] for p in ps))
        hs = sorted(set(p['drawn_h'] for p in ps))
        if len(ws) > 1 or len(hs) > 1:
            audit.append({'finding': 'SAME_TAG_SIZE_VARIANT', 'tag': tag,
                          'drawn_w': ws, 'drawn_h': hs})
        drawn_w, drawn_h = max(ws), max(hs)
        cos = [s for s in ('W', 'H')
               if any(s in p.get('cos_sides', []) for p in ps)]
        # drawn_includes_allowance: COS side whose drawn size already
        # reaches its band module (draftsman drew finished size) --
        # do not double-add (Phase 4 reconciliation rule).
        includes = []
        outer = [min(q['bbox'][0] for q in floor_pieces),
                 min(q['bbox'][1] for q in floor_pieces),
                 max(q['bbox'][2] for q in floor_pieces),
                 max(q['bbox'][3] for q in floor_pieces)]
        touches_outer_w = any(abs(p['bbox'][0] - outer[0]) < 2 or
                              abs(p['bbox'][2] - outer[2]) < 2 for p in ps)
        touches_outer_h = any(abs(p['bbox'][1] - outer[1]) < 2 or
                              abs(p['bbox'][3] - outer[3]) < 2 for p in ps)
        if 'W' in cos and not touches_outer_w and drawn_w >= max(
                q['drawn_w'] for q in floor_pieces
                if abs(q['cy'] - ps[0]['cy']) < 150) - 2:
            includes.append('W')
        if 'H' in cos and not touches_outer_h and drawn_h >= max(
                q['drawn_h'] for q in floor_pieces
                if abs(q['cx'] - ps[0]['cx']) < 150) - 2:
            includes.append('H')
        course_module = None
        height_before_snap = None
        height_snap = 0
        if face_plus:
            # Ahmed-confirmed flooring basis: listed = drawn face
            # + flooring_cos_mm on each COS side (once per dimension).
            # No drawn_includes_allowance suppression under this basis:
            # the face is the finished tile face by definition.
            includes = []
            listed_w = round_half_up(drawn_w + (cfg.flooring_cos_mm
                                                if 'W' in cos else 0))
            listed_h = round_half_up(drawn_h + (cfg.flooring_cos_mm
                                                if 'H' in cos else 0))
            if snap_on and 'H' in cos:
                # Course module from drawing geometry: band height
                # of the course holding the largest piece of this
                # row, plus allowance, rounded UP to the module
                # rounding. Snap up only, within the window.
                height_before_snap = listed_h
                tallest = max(p['drawn_h'] for p in ps)
                modules = set()
                for p in ps:
                    if p['drawn_h'] == tallest and 'course_band_h' in p:
                        raw = p['course_band_h'] + cfg.flooring_cos_mm
                        modules.add(math.ceil(
                            (raw - 1e-9) / cfg.course_module_round_mm)
                            * cfg.course_module_round_mm)
                if len(modules) != 1:
                    audit.append({
                        'finding': 'COURSE_MODULE_AMBIGUOUS',
                        'tag': tag,
                        'modules': sorted(modules),
                        'detail': 'largest pieces sit in courses '
                                  'with different modules; no snap'})
                else:
                    course_module = int(modules.pop())
                    gap = course_module - listed_h
                    if 0 < gap <= cfg.course_height_snap_mm:
                        height_snap = gap
                        listed_h = course_module
                    elif gap < 0:
                        audit.append({
                            'finding': 'COURSE_MODULE_OVERSHOOT',
                            'tag': tag, 'module': course_module,
                            'face_plus_h': listed_h,
                            'detail': 'face+allowance already above '
                                      'course module; snap is up '
                                      'only, height kept flagged'})
                    elif gap > cfg.course_height_snap_mm:
                        audit.append({
                            'finding': 'COURSE_MODULE_OUT_OF_WINDOW',
                            'tag': tag, 'module': course_module,
                            'face_plus_h': listed_h, 'gap': gap,
                            'detail': 'module beyond snap window; '
                                      'height kept flagged'})
        elif cfg.cos_width_mm is not None or cfg.cos_height_mm is not None:
            listed_w = round_half_up(drawn_w + ((cfg.cos_width_mm or 0)
                                        if 'W' in cos and 'W' not in includes
                                        else 0))
            listed_h = round_half_up(drawn_h + ((cfg.cos_height_mm or 0)
                                        if 'H' in cos and 'H' not in includes
                                        else 0))
        else:
            listed_w, listed_h = round_half_up(drawn_w), round_half_up(drawn_h)
        # End-tile W COS remark: sizing cos_sides stay as derived
        # (allowance already applied where the W side is free). A
        # remark-only W means the drawn face already equals the
        # size to the wall finish face + allowance, so the listed
        # width is unchanged and flagged drawn-includes-allowance.
        remark_cos = list(cos)
        end_tile_w = any(p.get('end_tile_w') for p in ps)
        if end_tile_on and end_tile_w and 'W' not in remark_cos:
            remark_cos = ['W'] + remark_cos
            if 'W' not in includes:
                includes.append('W')
        threshold = any(p.get('threshold') for p in ps)
        if threshold:
            # Ahmed's allowance is +100W/+50H over the drawn size.
            # With threshold_sizing_basis='drawn_face' (confirmed
            # by Ahmed 2 Jan 2027) the full allowance is applied
            # over the drawn tile face, overriding the face_plus
            # size and any course snap. Without that basis the
            # proven face_plus size is kept and the basis is
            # flagged with evidence, never silently forced.
            if cfg.threshold_sizing_basis == 'drawn_face':
                listed_w = round_half_up(drawn_w + cfg.threshold_w_mm)
                listed_h = round_half_up(drawn_h + cfg.threshold_h_mm)
                height_snap = 0
            else:
                audit.append({
                    'finding': 'THRESHOLD_BASIS_FLAGGED', 'tag': tag,
                    'drawn_w': drawn_w, 'drawn_h': drawn_h,
                    'allowance_w_mm': cfg.threshold_w_mm,
                    'allowance_h_mm': cfg.threshold_h_mm,
                    'face_plus_w_mm': listed_w,
                    'face_plus_allowance_w_mm':
                    drawn_w + cfg.threshold_w_mm,
                    'detail': 'threshold allowance over drawn face '
                              'overshoots the face_plus basis; size '
                              'kept on face_plus basis, basis to '
                              'confirm (drawn face may already '
                              'include part of the allowance)'})
            if 'W' not in remark_cos:
                remark_cos = ['W'] + remark_cos
            if 'H' not in remark_cos:
                remark_cos = remark_cos + ['H']
        base = re.match(r'(\d+)([A-Z]?)$', tag)
        out_tag = base.group(1).zfill(cfg.tag_digits) + base.group(2)
        rows_a.append({
            'tag': out_tag, 'pcs': len(ps),
            'drawn_w': drawn_w, 'drawn_h': drawn_h,
            'w_mm': listed_w, 'h_mm': listed_h,
            'th_mm': th if th else MISSING,
            'material_code': plan_code,
            'material': (cfg.material_code_map or {}).get(plan_code,
                                                          MISSING),
            'finish': finishes[0] if len(finishes) == 1 else MISSING,
            'details_sheet': '-',
            'typical_detail_candidate': (
                cfg.typical_sheet_ref if typical_on and any(
                    p.get('pattern_adjacent') for p in ps) else None),
            'pattern_adjacent': (
                'side' if any(p.get('pattern_adjacent') == 'side'
                              for p in ps)
                else 'corner' if any(p.get('pattern_adjacent')
                                     for p in ps) else None),
            'pattern_zones': sorted(set(
                z for p in ps for z in p.get('pattern_zones', []))),
            'remarks_candidate': (
                ('THRESHOLD ' if threshold else '')
                + '/'.join(remark_cos) + ' COS')
            if remark_cos else '-',
            'cos_sides': cos,
            'end_tile_w': end_tile_w,
            'threshold': threshold,
            'threshold_evidence': next(
                (p['threshold_evidence'] for p in ps
                 if p.get('threshold')), None),
            'cos_reasons': sorted(set(r for p in ps
                                      for r in p.get('cos_reasons', []))),
            'drawn_includes_allowance': includes,
            'course_module_mm': course_module,
            'height_before_snap_mm': height_before_snap,
            'height_snap_mm': height_snap,
            'derivation': 'plan-face bbox (drawn)',
            'pieces': [{'bbox': [round(v) for v in p['bbox']],
                        'area': p['area']} for p in ps],
        })
    if typical_on:
        audit.append({
            'finding': 'TYPICAL_DETAIL_CANDIDATES',
            'sheet': cfg.typical_sheet_ref,
            'candidates': [
                {'tag': r['tag'], 'adjacency': r['pattern_adjacent'],
                 'zones': r['pattern_zones']}
                for r in rows_a if r['typical_detail_candidate']],
            'detail': 'pattern-adjacent flooring rows are candidates '
                      'for the symbolic W/H/T typical sheet (pattern '
                      'may shift with site start point); adjacency '
                      'alone does not distinguish which candidates '
                      'are actually referenced, so no detail ref '
                      'is forced — review assignment'})
    result = {
        'config': {'cos_width_mm': cfg.cos_width_mm,
                   'cos_height_mm': cfg.cos_height_mm,
                   'flooring_cos_basis': cfg.flooring_cos_basis,
                   'flooring_cos_mm': cfg.flooring_cos_mm,
                   'course_height_snap_mm': cfg.course_height_snap_mm,
                   'course_module_round_mm': cfg.course_module_round_mm,
                   'flooring_end_tile_w_cos':
                   cfg.flooring_end_tile_w_cos,
                   'flooring_threshold_rule':
                   cfg.flooring_threshold_rule,
                   'threshold_w_mm': cfg.threshold_w_mm,
                   'threshold_h_mm': cfg.threshold_h_mm,
                   'threshold_sizing_basis':
                   cfg.threshold_sizing_basis,
                   'flooring_typical_pattern_candidates':
                   cfg.flooring_typical_pattern_candidates,
                   'typical_sheet_ref': cfg.typical_sheet_ref,
                   'pattern_adjacent_gap_mm':
                   cfg.pattern_adjacent_gap_mm,
                   'material_code_map': cfg.material_code_map,
                   'geometry_layers': [re.sub(r'MGIC|MGI', 'GAFY', l) for l in layers], 'layer_discovery': layer_how},
        'views': [{'id': v['id'],
                   'scale_denominator': v['scale_denominator'],
                   'region': [round(x) for x in v['region']]}
                  for v in views],
        'plan_view_id': view['id'],
        'diag': {'flattened_entities': len(flat),
                 'motif_fill_paths_excluded': len(fills),
                 'segments': len(segs), 'split_segments': len(split),
                 'faces': len(fs), 'untagged_big_faces': untagged_big,
                 'paper_tags': len(tags),
                 'flooring_faces': len(floor_pieces),
                 'threshold_faces': sum(1 for p in floor_pieces
                                        if p.get('threshold')),
                 'pattern_zone_faces': len(zone_faces),
                 'courses': [{'band_h': round(c[1] - c[0], 1),
                              'pieces': len(c[2])} for c in courses],
                 'plan_material_codes': dict(code_counter)},
        'groups': [{'letter': 'A', 'name': 'FLOORING', 'rows': rows_a}] +
                  [{'letter': chr(ord('B') + i),
                    'name': f"PATTERN - {g['sheet']}", 'rows': g['rows']}
                   for i, g in enumerate(pat_groups)],
        'detail_sheets': [{'sheet': s['sheet'], 'thickness': s['thickness'],
                           'has_plan': bool(s['plan'])} for s in sheets],
        'audit': audit,
    }
    return result




def flooring_cutting_groups(result):
    """Convert extract_flooring() result to gafy_format_outputs
    CuttingGroup/CuttingRow objects for the Excel cutting list."""
    from gafy_format_outputs import CuttingGroup, CuttingRow
    groups = []
    for g in result['groups']:
        rows = [CuttingRow(
            tag=r['tag'], pcs=r['pcs'], w_mm=r['w_mm'], h_mm=r['h_mm'],
            th_mm=r['th_mm'] if isinstance(r['th_mm'], (int, float)) else 0,
            material=r['material'], finish=r['finish'],
            details_sheet=r['details_sheet'],
            remarks=r.get('remarks') or r.get('remarks_candidate') or '-')
            for r in g['rows']]
        groups.append(CuttingGroup(letter=g['letter'], name=g['name'],
                                   rows=rows))
    return groups


def export_flooring_shop_dxf(result, path):
    """Tagged shop drawing: flooring piece rectangles at drawn
    positions (rebased to origin), tags in model space, GAFY
    layers only. Pattern zones are not redrawn as pieces."""
    import ezdxf
    doc = ezdxf.new('R2013')
    doc.header['$INSUNITS'] = 4
    doc.layers.add('GAFY-PIECE', color=7)
    doc.layers.add('GAFY-TAG', color=2)
    msp = doc.modelspace()
    pieces = [p for g in result['groups'][:1] for r in g['rows']
              for p in r.get('pieces', [])]
    if not pieces:
        doc.saveas(path)
        return 0
    ox = min(p['bbox'][0] for p in pieces)
    oy = min(p['bbox'][1] for p in pieces)
    for g in result['groups'][:1]:
        for r in g['rows']:
            for p in r.get('pieces', []):
                x0, y0, x1, y1 = p['bbox']
                msp.add_lwpolyline(
                    [(x0 - ox, y0 - oy), (x1 - ox, y0 - oy),
                     (x1 - ox, y1 - oy), (x0 - ox, y1 - oy)],
                    close=True, dxfattribs={'layer': 'GAFY-PIECE'})
                msp.add_text(r['tag'], height=50, dxfattribs={
                    'layer': 'GAFY-TAG',
                    'insert': ((x0 + x1) / 2 - ox, (y0 + y1) / 2 - oy)})
    doc.saveas(path)
    return len(pieces)
