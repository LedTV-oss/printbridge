"""3MF geometry preview: extract downsampled meshes + colors for the 3D viewer.

Stdlib + numpy. Reads the CONVERTED file (what will actually print):
plate placement transforms are already recentered there.
Colors are indicative: paint_color base index mapped onto the file's
filament_colour list (modulo length).
"""
from __future__ import annotations

import io
import json
import re
import zipfile

import numpy as np

VERT_RE = re.compile(rb'<vertex\s+x="([^"]+)"\s+y="([^"]+)"\s+z="([^"]+)"\s*/>')
TRI_RE = re.compile(rb'<triangle\s+v1="(\d+)"\s+v2="(\d+)"\s+v3="(\d+)"(?:\s+paint_color="([^"]*)")?')
COMP_RE = re.compile(rb'<component\s+p:path="([^"]+)"\s+objectid="(\d+)"[^>]*?transform="([^"]+)"')
ITEM_RE = re.compile(rb'<item\s+objectid="(\d+)"[^>]*?transform="([^"]+)"')
OBJ_RE = re.compile(rb'<object\s+id="(\d+)"[^>]*>(.*?)</object>', re.S)
EXTR_RE = re.compile(r'<metadata\s+key="extruder"\s+value="(\d+)"')
OBJ_RE_S = re.compile(r'<object\s+id="(\d+)"[^>]*>(.*?)</object>', re.S)

MAX_TRIS = 200000


def _mat4(t: str) -> np.ndarray:
    """3MF 3x4 stored row-major, but Bambu writes it for the row-vector
    convention (v' = v*M); for column-vector math we transpose the 3x3.
    Verified: without transpose the goat plate renders head-down, with
    transpose it matches the embedded plate thumbnails (nose up)."""
    v = [float(x) for x in t.split()]
    if len(v) != 12:
        return np.eye(4)
    m = np.eye(4)
    m[:3, :3] = np.array(v[:9], dtype=np.float64).reshape(3, 3).T
    m[:3, 3] = v[9:12]
    return m


def _parse_printable_area(area) -> tuple[float, float] | None:
    try:
        pts = []
        items = area if isinstance(area, list) else [area]
        for p in items:
            x, y = str(p).lower().split("x")
            pts.append((float(x), float(y)))
        return (max(p[0] for p in pts) - min(p[0] for p in pts),
                max(p[1] for p in pts) - min(p[1] for p in pts))
    except (ValueError, AttributeError):
        return None


def _hexes(rgb: str) -> tuple[float, float, float]:
    rgb = rgb.strip().lstrip("#")
    if len(rgb) != 6:
        return (0.75, 0.75, 0.75)
    try:
        return tuple(int(rgb[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return (0.75, 0.75, 0.75)


def parse_3mf_preview(data: bytes, max_tris: int = MAX_TRIS,
                      plate_filter: list[int] | None = None,
                      binary: bool = False,
                      geometry_plates: list[int] | None = None,
                      file_blobs: dict[str, bytes] | None = None) -> dict:
    """plate_filter: only these plate indices. binary: base64 float32 + uint8
    palette indices instead of nested JSON lists (for full-res HD).
    geometry_plates: indices (of the filtered list) to include geometry for;
    others get objects:[] with tris counts (for lazy HD tab loading)."""
    import base64 as _b64
    from converter import _decode_paint_state  # same MMU decoder, no cycle
    z = zipfile.ZipFile(io.BytesIO(data))

    colours = ["#CCCCCC"]
    bed: tuple[float, float] | None = None
    try:
        proj = json.loads(z.read("Metadata/project_settings.config").decode("utf-8", "replace"))
        colours = proj.get("filament_colour") or colours
        if isinstance(colours, str):
            colours = [colours]
        bed = _parse_printable_area(proj.get("printable_area", []))
    except KeyError:
        pass
    palette = [_hexes(c) for c in colours]

    extruder_of: dict[str, int] = {}
    part_extruder: dict[str, dict[int, int]] = {}  # oid -> {face_count: extruder}
    try:
        ms = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
        for m in OBJ_RE_S.finditer(ms):
            oid, obody = m.group(1), m.group(2)
            em = EXTR_RE.search(obody)
            if em:
                extruder_of[oid] = int(em.group(1))
            pmap: dict[int, int] = {}
            for pb in re.finditer(r"<part\b[^>]*>(.*?)</part>", obody, re.S):
                pbody = pb.group(1)
                em2 = re.search(r'key="extruder"\s+value="(\d+)"', pbody)
                fm = re.search(r'face_count="(\d+)"', pbody)
                if em2 and fm:
                    pmap.setdefault(int(fm.group(1)), int(em2.group(1)))
            if pmap:
                part_extruder[oid] = pmap
    except KeyError:
        pass

    try:
        model = z.read("3D/3dmodel.model")
    except KeyError:
        return {"bed": list(bed) if bed else [220, 220], "objects": [], "stats": {"tris": 0, "shown": 0}}

    comps: dict[str, list] = {}
    for m in OBJ_RE.finditer(model):
        oid, body = m.group(1).decode(), m.group(2)
        for c in COMP_RE.finditer(body):
            path = c.group(1).decode().lstrip("/")
            comps.setdefault(oid, []).append(
                (path, c.group(2).decode(), _mat4(c.group(3).decode())))

    items = [(m.group(1).decode(), _mat4(m.group(2).decode()))
             for m in ITEM_RE.finditer(model)]
    # Placement rule (verified against plate thumbnails): the 3D BUILD
    # transforms put models on the plate (min z == 0); assemble transforms
    # live in a different frame and bury or float the model. Assemble /
    # model_instances are used only to GROUP objects per plate.
    build_by_oid: dict[str, object] = {}
    for oid, mat in items:
        build_by_oid.setdefault(oid, mat)

    # per-plate arrangement (Bambu multi-plate) from model_settings;
    # fallback: single plate from 3D build items (Prusa/bare/Orca)
    plates: list[tuple[str, list]] = []  # (name, [(oid, matrix)])
    try:
        ms_full = z.read("Metadata/model_settings.config").decode("utf-8", "replace")
    except (KeyError, UnicodeDecodeError):
        ms_full = ""
    if ms_full and "<plate>" in ms_full:
        asm_by_oid: dict[str, list] = {}
        for am in re.finditer(
                r'<assemble_item\s+object_id="(\d+)"\s+instance_id="(\d+)"\s+transform="([^"]+)"',
                ms_full):
            try:
                asm_by_oid.setdefault(am.group(1), []).append(_mat4(am.group(3)))
            except ValueError:
                continue
        for pi_, pm in enumerate(re.finditer(r"<plate>(.*?)</plate>", ms_full, re.S)):
            body = pm.group(1)
            nm = re.search(r'key="plater_name"\s+value="([^"]*)"', body)
            name = (nm.group(1).strip() if nm and nm.group(1).strip()
                    else f"Плита {pi_ + 1}")
            insts = re.findall(r'key="object_id"\s+value="(\d+)"', body)
            entries = []
            # NOTE: repeated instances of one object on a plate collapse to
            # a single entry (per-instance assemble offsets live in an
            # unverified frame); distinct objects — the common case — are exact.
            for oid in insts:
                mat = build_by_oid.get(oid)
                if mat is None:  # fallback: assemble frame
                    mats = asm_by_oid.get(oid, [])
                    mat = mats[0] if mats else np.eye(4)
                if not any(e[0] == oid for e in entries):
                    entries.append((oid, mat))
            if entries:
                plates.append((name, entries))
    if not plates:
        plates = [("Плита 1", items)]
    if plate_filter is not None:
        plates = [plates[i] for i in plate_filter if 0 <= i < len(plates)]
        if not plates:
            return {"bed": list(bed) if bed else [220, 220], "plates": [],
                    "stats": {"tris": 0, "shown": 0, "plates": 0}}

    sub_counts: dict[str, dict[str, int]] = {}  # file -> {sub_id: tri count}

    def _sub_counts(path: str, blob: bytes) -> dict[str, int]:
        if path not in sub_counts:
            d: dict[str, int] = {}
            for om in re.finditer(rb'<object\s+id="(\d+)"[^>]*>(.*?)</object>', blob, re.S):
                d[om.group(1).decode()] = om.group(2).count(b"<triangle ")
            sub_counts[path] = d
        return sub_counts[path]

    # collect (positions, colors) per part, then stride-sample globally
    # stored per part: verts, idx, final filament indices, matrix
    parts: list[tuple[np.ndarray, np.ndarray]] = []
    total = 0
    counts: list[int] = []
    plate_of_part: list[int] = []
    blobs: dict[str, bytes] = dict(file_blobs) if file_blobs else {}  # read+decompress each object file once
    def _blob(path: str) -> bytes | None:
        if path not in blobs:
            try:
                blobs[path] = z.read(path)
            except KeyError:
                return None
        return blobs[path]
    for pli, (_pname, entries) in enumerate(plates):
        for oid, item_mat in entries:
            for path, sub_id, comp_mat in comps.get(oid, []):
                blob = _blob(path)
                if blob is None:
                    continue
                om = re.search(rb'<object\s+id="%s"[^>]*>(.*?)</object>' % sub_id.encode(), blob, re.S)
                mesh_blob = om.group(1) if om else blob
                verts = np.array(
                    [(float(x), float(y), float(z_)) for x, y, z_ in VERT_RE.findall(mesh_blob)],
                    dtype=np.float64)
                if len(verts) == 0:
                    continue
                raw = [(int(a), int(b), int(c), p) for a, b, c, p in TRI_RE.findall(mesh_blob)]
                if not raw:
                    continue
                M = item_mat @ comp_mat
                nv = len(verts)
                valid = [(a, b, c, p) for a, b, c, p in raw if a < nv and b < nv and c < nv]
                if not valid:
                    continue
                # inherit color: part extruder (by mesh size) -> object extruder -> slot 0
                n_tris_here = _sub_counts(path, blob).get(sub_id, len(valid))
                inherit = part_extruder.get(oid, {}).get(n_tris_here, extruder_of.get(oid, 1)) - 1
                paints = [p for _, _, _, p in valid]
                if any(p is not None for p in paints):
                    states = {v: _decode_paint_state(v) for v in set(p for p in paints if p is not None)}
                    fi = np.array([(states[p] - 1 if p is not None and states[p] > 0 else inherit)
                                   for p in paints], dtype=np.int64)
                else:
                    fi = np.full(len(valid), inherit, dtype=np.int64)
                fi = np.mod(fi, max(len(palette), 1))
                idx = np.array([(a, b, c) for a, b, c, _ in valid], dtype=np.int64)
                counts.append(len(valid))
                total += len(valid)
                parts.append((verts, idx, fi, M))
                plate_of_part.append(pli)

    if total == 0:
        return {"bed": list(bed) if bed else [220, 220], "plates": [],
                "stats": {"tris": 0, "shown": 0, "plates": 0}}

    stride = None  # per-plate below: each plate gets its own stride
    plate_tris = [0] * len(plates)
    for n, pli in zip(counts, plate_of_part):
        plate_tris[pli] += n
    # first pass: world coords per plate (to center each plate on the bed)
    plate_worlds: list[list] = [[[], []] for _ in plates]  # per plate: [positions list, colors list]
    shown = 0
    geo = set(range(len(plates))) if geometry_plates is None else set(geometry_plates)
    per_plate_budget = max(8000, max_tris // max(1, len(plates)))
    rng = np.random.default_rng(7)  # deterministic preview
    for (verts, idx, fi, M), pli in zip(parts, plate_of_part):
        if pli not in geo:
            continue  # geometry lazy-loads on tab switch
        if binary:
            sel = np.arange(len(idx))  # full resolution for HD
        else:
            plate_total = max(plate_tris[pli], 1)
            # each part keeps its proportional share of the plate budget
            keep = min(len(idx), max(64, round(len(idx) * per_plate_budget / plate_total)))
            # random subset (seeded): regular stride aliases with mesh triangle
            # order and looks like a sieve; random looks solid
            sel = np.sort(rng.choice(len(idx), size=keep, replace=False)) if keep < len(idx) \
                else np.arange(len(idx))
        pts = verts[idx[sel]].reshape(-1, 3)          # (k*3, 3)
        homo = np.concatenate([pts, np.ones((len(pts), 1))], axis=1)
        world = (M @ homo.T).T[:, :3]
        vidx = np.repeat(fi[sel], 3).astype(np.uint8)  # palette indices per vertex
        if binary:
            plate_worlds[pli][0].append(world.astype(np.float32))
            plate_worlds[pli][1].append(vidx)
        else:
            face_cols = np.array(palette, dtype=np.float64)[fi[sel]]
            plate_worlds[pli][0].append(world)
            plate_worlds[pli][1].append(np.repeat(face_cols, 3, axis=0))
        if pli in geo:
            shown += len(sel)
    bed_xy = (bed if bed else [220, 220])
    out_plates = []
    for pli, ((pname, _), (wlist, clist)) in enumerate(zip(plates, plate_worlds)):
        if pli not in geo or not wlist:
            out_plates.append({"name": pname, "objects": [],
                               "tris": plate_tris[pli] if pli < len(plate_tris) else 0,
                               "shown": 0, "centered": True, "binary": binary,
                               "loaded": False})
            continue
        allp = np.concatenate([w.astype(np.float64) for w in wlist], axis=0)
        lo, hi = allp.min(axis=0), allp.max(axis=0)
        shift = np.array([(bed_xy[0] - (hi[0] - lo[0])) / 2 - lo[0],
                          (bed_xy[1] - (hi[1] - lo[1])) / 2 - lo[1], 0.0])
        objs = []
        for w, c in zip(wlist, clist):
            pos = np.round(w.astype(np.float64) + shift, 2)
            if binary:
                objs.append({"positions_b64": _b64.b64encode(np.ascontiguousarray(pos, dtype=np.float32).tobytes()).decode(),
                             "colors_b64": _b64.b64encode(np.ascontiguousarray(c, dtype=np.uint8).tobytes()).decode(),
                             "count": len(pos)})
            else:
                col = np.round(c, 3)
                objs.append({"positions": pos.tolist(), "colors": col.tolist()})
        out_plates.append({"name": pname, "objects": objs,
                           "tris": plate_tris[pli],
                           "shown": sum(o["count"] if "count" in o else len(o["positions"]) // 3 for o in objs),
                           "centered": True, "binary": binary, "loaded": True})

    rep = {"bed": list(bed) if bed else [220, 220],
           "plates": out_plates,
           "stats": {"tris": total, "shown": shown, "plates": len(out_plates)}}
    if binary:
        rep["palette"] = [[round(v, 3) for v in c] for c in palette]
    return rep
