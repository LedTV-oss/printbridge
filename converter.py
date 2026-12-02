"""3MF conversion engine: Bambu/Orca/Prusa project -> Flashforge project.

Clean-room implementation of the publicly documented three-fate rule:
KEEP author quality intent, RENAME cross-dialect keys, REPLACE the machine
block with the target printer's official profile names/geometry, DROP
kinematics-tuned speeds and source-only hardware keys, FIX known invalid
values, NOTICES for everything needing user attention.

Geometry (3D/*) and hand painting are copied byte-for-byte, never touched.
Only Metadata/*.config (settings + plate placement) is rewritten.

Stdlib only.
"""
from __future__ import annotations

import copy
import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET

from profiles import DEFAULT_SOURCE_BED, SOURCE_BEDS, get as get_printer

PROJECT_SETTINGS = "Metadata/project_settings.config"
MODEL_SETTINGS = "Metadata/model_settings.config"

# ---------------------------------------------------------------- keys

# Bambu -> Orca renames (same meaning, different key).
RENAMES = {
    "prime_tower_width": "wipe_tower_width",
    "prime_tower_brim_width": "wipe_tower_brim_width",
    "prime_tower_protection": "wipe_tower_protection",
}

# Exact keys that belong to source hardware / Bambu-only features: dropped.
DROP_EXACT = {
    # AMS / multi-material hardware
    "ams_humidity", "ams_temp", "enable_ams_temperature_control",
    "filament_change_skip_flush",
    # Camera / timelapse hardware
    "timelapse_type",
    # Bambu machine services
    "activate_air_filtration",  # handled per-machine by target profile
    "machine_air_filtration_type",
    "machine_chamber_temperature_type",
    # Bambu-only kinematics smoothing
    "smooth_coefficient",
    # Cosmetic metadata that references source machine
    "printer_notes",
    # H2D dual-nozzle purge matrix overflow (rebuilt for single block)
    "flush_volume_matrix",
    "flush_volumes_vector",
}

# Prefixes / substrings of kinematics-tuned values: speeds, accelerations.
DROP_SUBSTRINGS = (
    "acceleration",
    "accel_",
    " jerk",
    "jerk_",
)

SPEED_KEY_RE = re.compile(
    r"(^|_)speed(_|$)|_speeds?$|_feedrate|^feedrate|_travel$|_retract",
)


def _is_dropped(key: str) -> bool:
    if key in DROP_EXACT:
        return True
    kl = key.lower()
    for sub in DROP_SUBSTRINGS:
        if sub.strip("_") and sub.strip() in kl and ("accel" in kl or "jerk" in kl):
            return True
    # speeds: any *speed* key except fan speeds (cooling = material intent, kept)
    if "speed" in kl and "fan" not in kl:
        return True
    return False


# Machine-block keys replaced from the target printer definition.
MACHINE_KEYS = {
    "printer_model",
    "printer_settings_id",
    "print_settings_id",
    "printable_area",
    "printable_height",
    "nozzle_diameter",
    "printer_variant",
    "print_compatible_printers",
    "upward_compatible_machine",
    "machine_start_gcode",
    "machine_end_gcode",
    "machine_pause_gcode",
    "before_layer_change_gcode",
    "layer_change_gcode",
    "change_filament_gcode",
    "machine_load_filament_time",
    "machine_unload_filament_time",
    "machine_switch_extruder_time",
    "printer_structure",
}

# filament_settings_id remap: "@BBL ..." / "@Creality ..." -> generic system preset
# of the same material type (printer-agnostic parent survives printer switch).
VENDOR_SUFFIX_RE = re.compile(r"\s*@\S+.*$")


def generic_filament_id(filament_type: str) -> str:
    t = (filament_type or "PLA").strip() or "PLA"
    return f"Generic {t} @System"


# -1 means "automatic" in Bambu; Flash Studio rejects it: clamp to profile sane.
MINUS_ONE_FIXES = {
    "raft_first_layer_expansion": "2",
    "support_wall_count": "1",
    "tree_support_wall_count": "1",
}

# PrusaSlicer -> Orca/Bambu key translation (core quality subset).
PRUSA_MAP = {
    "layer_height": "layer_height",
    "first_layer_height": "initial_layer_print_height",
    "perimeters": "wall_loops",
    "perimeter_extrusion_width": None,
    "top_solid_layers": "top_shell_layers",
    "bottom_solid_layers": "bottom_shell_layers",
    "fill_density": "sparse_infill_density",   # "15%" -> "15%"
    "fill_pattern": "sparse_infill_pattern",
    "top_fill_pattern": "top_surface_pattern",
    "bottom_fill_pattern": "bottom_surface_pattern",
    "support_material": "enable_support",
    "support_material_pattern": "support_base_pattern",
    "support_material_threshold": "support_threshold_angle",
    "support_material_enforce_layers": None,
    "seam_position": "seam_position",
    "elefant_foot_compensation": "elefant_foot_compensation",
    "elefantfoot_compensation": "elefant_foot_compensation",
    "nozzle_temperature": "nozzle_temperature",
    "bed_temperature": "bed_temperature",
    "filament_colour": "filament_colour",
    "extrusion_width": None,
    "bridge_angle": "bridge_angle",
    "brim_width": "brim_width",
    "skirts": None,
    "skirt_distance": None,
}

PRUSA_FILL_PATTERNS = {
    "grid": "grid", "lines": "lines", "triangles": "triangles",
    "trihexagon": "trihexagon", "cubic": "cubic", "adaptivecubic": "adaptivecubic",
    "supportcubic": "supportcubic", "gyroid": "gyroid", "honeycomb": "honeycomb",
    "hilbertcurve": "hilbertcurve", "archimedeanchords": "archimedeanchords",
    "octagramspiral": "octagramspiral", "rectilinear": "rectilinear",
    "monotonic": "monotonic", "alignedrectilinear": "alignedrectilinear",
    "concentric": "concentric",
}

# ---------------------------------------------------------------- helpers

def _as_list(v) -> list:
    return v if isinstance(v, list) else [v]


def _num(v) -> float | None:
    try:
        return float(str(v).strip().rstrip("%"))
    except (ValueError, AttributeError):
        return None


def _parse_printable_area(area) -> tuple[float, float] | None:
    """['0x0','256x0','256x256','0x256'] -> (256, 256)."""
    try:
        pts = []
        for p in _as_list(area):
            x, y = str(p).lower().split("x")
            pts.append((float(x), float(y)))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        return (max(xs) - min(xs), max(ys) - min(ys))
    except (ValueError, AttributeError):
        return None


def _target_printable_area(printer: dict) -> list[str]:
    x, y = printer["bed_x"], printer["bed_y"]
    xi = int(x) if x == int(x) else x
    yi = int(y) if y == int(y) else y
    return ["0x0", f"{xi}x0", f"{xi}x{yi}", f"0x{yi}"]


def detect_source(names: list[str]) -> str:
    has_project = PROJECT_SETTINGS in names
    if has_project:
        return "bambu"
    low = [n.lower() for n in names]
    if any("slic3r" in n or "prusa" in n for n in low):
        return "prusa"
    if any(n.lower().endswith(".ini") and "metadata/" in n for n in low):
        return "prusa"
    # bare geometry-only 3MF
    return "bare"


def _parse_prusa_ini(text: str) -> dict:
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


# ---------------------------------------------------------------- conversion

def convert_bambu_settings(src: dict, printer: dict, notices: list,
                         spools: list | None = None,
                         allow_extra_pauses: bool = False,
                         paint_used: set[int] | None = None) -> dict:
    """Apply the three-fate rule to a Bambu/Orca project_settings dict."""
    dst: dict = {}
    dropped_speeds = 0
    renamed: list[str] = []

    for key, val in src.items():
        if key in MACHINE_KEYS:
            continue  # replaced below from target printer
        new_key = RENAMES.get(key, key)
        if new_key != key:
            renamed.append(key)
        if _is_dropped(key):
            if "speed" in key.lower() or "accel" in key.lower() or "jerk" in key.lower():
                dropped_speeds += 1
            continue
        dst[new_key] = copy.deepcopy(val)

    if dropped_speeds:
        notices.append({
            "code": "speeds_dropped",
            "text": f"Dropped {dropped_speeds} speed/acceleration values tuned for "
                    f"{src.get('printer_model', 'the source printer')}: your "
                    f"{printer['name']} profile already ships speeds tuned for its kinematics.",
        })
    if renamed:
        notices.append({
            "code": "keys_renamed",
            "text": f"Translated {len(renamed)} setting(s) to OrcaSlicer vocabulary "
                    f"({', '.join(sorted(set(renamed))[:5])}).",
        })

    # --- machine block from target printer ---
    dst["printer_model"] = printer["machine_name"].rsplit(" ", 2)[0]
    # machine_name like "Flashforge AD5X 0.4 nozzle" -> model "Flashforge AD5X"
    model = printer["machine_name"]
    m = re.match(r"^(.*) \d+\.\d+ [Nn]ozzle.*$", model)
    dst["printer_model"] = m.group(1) if m else printer["name"]
    dst["printer_settings_id"] = printer["machine_name"]
    dst["print_settings_id"] = printer["process_name"]
    dst["printable_area"] = _target_printable_area(printer)
    dst["printable_height"] = str(int(printer["bed_z"]) if printer["bed_z"] == int(printer["bed_z"]) else printer["bed_z"])
    dst["nozzle_diameter"] = [printer["nozzle"]]
    dst["printer_variant"] = printer["nozzle"]
    dst["print_compatible_printers"] = [printer["machine_name"]]
    dst.pop("upward_compatible_machine", None)
    for gcode_key in ("machine_start_gcode", "machine_end_gcode",
                      "machine_pause_gcode", "before_layer_change_gcode",
                      "layer_change_gcode", "change_filament_gcode"):
        dst.pop(gcode_key, None)
    notices.append({
        "code": "machine_replaced",
        "text": f"Machine settings replaced with the official {printer['machine_name']} profile "
                f"(bed {printer['bed_x']:.0f}x{printer['bed_y']:.0f}, nozzle {printer['nozzle']}). "
                f"Start/end G-code now comes from your printer profile.",
    })

    # --- temperatures: keep, clamp to plausible FFF limits ---
    for tkey in ("nozzle_temperature", "nozzle_temperature_initial_layer"):
        if tkey in dst:
            vals = _as_list(dst[tkey])
            clamped = []
            hit = False
            for v in vals:
                n = _num(v)
                if n is not None and n > 320:
                    clamped.append("320")
                    hit = True
                else:
                    clamped.append(v)
            dst[tkey] = clamped if isinstance(dst[tkey], list) else clamped[0]
            if hit:
                notices.append({"code": "temp_clamped",
                                "text": f"{tkey} clamped to 320C (target hotend limit)."})

    # --- -1 "automatic" fixes for Flash Studio ---
    for key, fix in MINUS_ONE_FIXES.items():
        if key in dst:
            vals = _as_list(dst[key])
            if any(str(v).strip() == "-1" for v in vals):
                dst[key] = [fix if str(v).strip() == "-1" else v for v in vals] \
                    if isinstance(dst[key], list) else fix
                notices.append({"code": "minus_one_fixed",
                                "text": f"{key} was -1 (automatic): set to {fix} so Flash Studio "
                                        f"accepts the file."})

    # --- filaments: trim unused, remap vendor presets to generic, slot count ---
    _convert_filaments(dst, src, printer, notices, spools=spools,
                       allow_extra_pauses=allow_extra_pauses,
                       paint_used=paint_used)

    # --- support: painted supports with generation off -> turn on ---
    if str(dst.get("enable_support", "0")).strip() in ("0", "false", "None"):
        if dst.pop("_manual_supports", False):
            dst["enable_support"] = "1"
            notices.append({"code": "support_enabled",
                            "text": "Painted supports found but support generation was off: "
                                    "turned on so the author's manual work is not lost."})

    # --- wipe tower off when a single color remains ---
    filament_count = len(_as_list(dst.get("filament_colour", ["#FFFFFF"])))
    if filament_count <= 1:
        if str(dst.get("enable_prime_tower", "0")).strip() not in ("0", "false"):
            dst["enable_prime_tower"] = "0"
            notices.append({"code": "tower_off",
                            "text": "Single color remains: purge tower disabled."})
    return dst


def _zip_has_manual_supports(zin: zipfile.ZipFile, names: list[str]) -> bool:
    """True if the project carries manual support work: enforcer/blocker
    modifier parts, per-object support overrides, or painted support data."""
    try:
        if MODEL_SETTINGS in names:
            text = zin.read(MODEL_SETTINGS).decode("utf-8", errors="replace")
            low = text.lower()
            if ("support_enforcer" in low or "support_blocker" in low
                    or "support_paint" in low):
                return True
            # per-object support overrides while global generation may be off
            if "<object" in low and "support_type" in low:
                return True
    except KeyError:
        pass
    for n in names:
        if "/Objects/" in n:
            try:
                head = zin.read(n)[:2000000]
            except KeyError:
                continue
            if b"paint_support" in head or b"support_paint" in head:
                return True
    return False


# paint_color decoding (Bambu proprietary MMU segmentation, verified against
# BambuStudio bbs_3mf.cpp format + independent research): hex string read
# RIGHT-TO-LEFT, each char one 4-bit token. token&0b11 = split sides
# (0 = leaf); leaf value = token>>2, with 3 = escape (3 + next nibble,
# 0xF-continued). State 0 = inherit part/object extruder; state s>=1 =
# filament index s-1.
def _decode_paint_state(h: bytes) -> int:
    try:
        s = h.decode("ascii")
    except (UnicodeDecodeError, AttributeError):
        return 0
    nib = []
    for ch in reversed(s):
        v = "0123456789abcdef".find(ch.lower())
        if v < 0:
            return 0
        nib.append(v)
    nib += [0, 0, 0, 0]
    pos = 0

    def rec(depth: int) -> int:
        nonlocal pos
        if depth > 64 or pos >= len(nib):
            return 0
        code = nib[pos]
        pos += 1
        if code & 0b11:
            kids = [rec(depth + 1) for _ in range((code & 0b11) + 1)]
            return max(set(kids), key=kids.count) if kids else 0
        s2 = code >> 2
        if s2 == 3:
            nxt = nib[pos]
            pos += 1
            num = 0
            while nxt == 0xF and pos < len(nib):
                num += 1
                nxt = nib[pos]
                pos += 1
            return nxt + 15 * num + 3
        return s2

    try:
        return rec(0)
    except (IndexError, ValueError):
        return 0


def _paint_used_indices(zin: zipfile.ZipFile, names: list[str]) -> set[int] | None:
    """Filament indices referenced by triangle painting. None = no painting."""
    found = False
    used: set[int] = set()
    for n in names:
        if "/Objects/" not in n:
            continue
        try:
            blob = zin.read(n)
        except KeyError:
            continue
        if b"paint_color=" not in blob:
            continue
        found = True
        seen: set[bytes] = set()
        for m in re.finditer(rb'paint_color="([^"]*)"', blob):
            v = m.group(1)
            if v in seen:
                continue
            seen.add(v)
            st = _decode_paint_state(v)
            if st > 0:
                used.add(st - 1)
    if not found:
        return None
    return used


def _convert_filaments(dst: dict, src: dict, printer: dict, notices: list,
                     spools: list | None = None,
                     allow_extra_pauses: bool = False,
                     paint_used: set[int] | None = None) -> None:
    colours = _as_list(dst.get("filament_colour", _as_list(src.get("filament_colour", ["#FFFFFF"]))))
    types = _as_list(dst.get("filament_type", _as_list(src.get("filament_type", ["PLA"]))))
    n = max(len(colours), len(types))
    colours += [colours[-1]] * (n - len(colours))
    types += [types[-1]] * (n - len(types))

    # used filaments: painting is authoritative for painted models
    # (filament_map may list a single slot while painting uses many)
    used_idx = _used_filament_indices(src)
    if paint_used is not None:
        if paint_used:
            used_idx = {i for i in paint_used if 0 <= i < n}
        else:
            used_idx = set(range(n))  # painted but undecodable: keep all
    if used_idx:
        # trailing-only trim: paint_color/extruder indices stay valid,
        # no geometry rewrite needed. Middle gaps are kept (harmless).
        keep_n = max(i for i in used_idx if i < n) + 1
        if keep_n < n:
            notices.append({
                "code": "filaments_trimmed",
                "text": f"Filament slots trimmed: {n} defined, {keep_n} kept "
                        f"({n - keep_n} trailing unused dropped).",
            })
            colours = colours[:keep_n]
            types = types[:keep_n]
            n = keep_n

    fm = dst.get("filament_map")
    if isinstance(fm, list) and len(fm) > 1:
        identity = [str(i + 1) for i in range(n)]
        if [str(x) for x in fm[:n]] != identity or len(fm) != n:
            dst["filament_map"] = identity
            notices.append({
                "code": "maps_normalized",
                "text": "Project filament_map normalized to 1:1 "
                        "(extruder N prints with filament N).",
            })
    max_slots = max(printer["slots"], 1)
    if n > max_slots:
        if allow_extra_pauses:
            # Orca-native single-extruder multi-material: slicer inserts
            # pauses so the user swaps filament by hand.
            dst["single_extruder_multi_material"] = "1"
            notices.append({
                "code": "pauses_ready",
                "text": f"Model uses {n} colors but {printer['name']} has {max_slots} slot(s): "
                        f"pause mode enabled — the slicer will pause for manual filament changes.",
            })
        else:
            notices.append({
                "code": "colors_over_slots",
                "text": f"Model uses {n} colors but {printer['name']} has {max_slots} slot(s): "
                        f"colors are kept, assign filament changes in the slicer. "
                        f"(Pro adds automatic pause mode for this.)",
            })

    dst["filament_colour"] = colours
    dst["filament_type"] = types
    dst["filament_settings_id"] = [generic_filament_id(t) for t in types]
    # wipe vendor-specific filament options that reference BBL tachometers etc.
    for fk in ("filament_printable", "required_nozzle_HRC"):
        dst.pop(fk, None)

    # --- My Spools: user's own filaments per slot ---
    if spools:
        applied = 0
        for i, sp in enumerate(spools[:n]):
            if not sp:
                continue
            if sp.get("colour"):
                dst["filament_colour"][i] = sp["colour"]
            if sp.get("type"):
                dst["filament_type"][i] = sp["type"]
                dst["filament_settings_id"][i] = generic_filament_id(sp["type"])
            applied += 1
        if applied:
            notices.append({"code": "my_spools",
                            "text": f"Converted with your spools: {applied} slot(s) filled "
                                    f"from My Filaments."})


def _used_filament_indices(src: dict) -> set[int]:
    """Best-effort from settings-level hints; plate maps refined at zip level."""
    used: set[int] = set()
    for key in ("filament_map", "filament_maps", "extruder"):
        if key in src:
            for tok in re.findall(r"\d+", str(src[key])):
                used.add(int(tok) - 1 if key != "extruder" else int(tok) - 1)
    return {i for i in used if i >= 0}


# ---------------------------------------------------------------- zip level

# only plate-placement transforms shift: <item> in 3D/3dmodel.model (build)
# and <assemble_item> in Metadata/model_settings.config. Component/part
# transforms are relative offsets inside the object and must NOT move.
ITEM_TRANSFORM_RE = re.compile(r'(<item\b[^>]*?\btransform=")([^"]+)(")')
ASSEMBLE_TRANSFORM_RE = re.compile(r'(<assemble_item\b[^>]*?\btransform=")([^"]+)(")')


def _shift_transform_str(t: str, dx: float, dy: float) -> tuple[str, bool]:
    parts = t.split()
    if len(parts) != 12:
        return t, False
    try:
        vals = [float(p) for p in parts]
    except ValueError:
        return t, False
    vals[9] += dx
    vals[10] += dy
    def fmt(v: float) -> str:
        return str(int(v)) if v == int(v) else repr(v)
    return " ".join(fmt(v) for v in vals), True


def _shift_scoped(text: str, rx: re.Pattern, dx: float, dy: float) -> tuple[str, bool]:
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return text, False
    changed = False

    def rep(m: re.Match) -> str:
        nonlocal changed
        new_t, ok = _shift_transform_str(m.group(2), dx, dy)
        changed = changed or ok
        return m.group(1) + new_t + m.group(3)

    return rx.sub(rep, text), changed


def _shift_assemble(xml_text: str, dx: float, dy: float) -> tuple[str, bool]:
    """Shift assemble_item transforms by (dx, dy), byte-identical otherwise."""
    return _shift_scoped(xml_text, ASSEMBLE_TRANSFORM_RE, dx, dy)


def _shift_3dmodel_build(xml_bytes: bytes, dx: float, dy: float) -> tuple[bytes, bool]:
    try:
        text = xml_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return xml_bytes, False
    new_text, changed = _shift_scoped(text, ITEM_TRANSFORM_RE, dx, dy)
    if not changed:
        return xml_bytes, False
    return new_text.encode("utf-8"), True


def _plate_warnings(zin: zipfile.ZipFile, names: list[str], printer: dict,
                    dx: float, dy: float) -> list:
    """Warn about objects landing outside the target plate."""
    if "3D/3dmodel.model" not in names:
        return []
    try:
        text = zin.read("3D/3dmodel.model").decode("utf-8", "replace")
    except (KeyError, UnicodeDecodeError):
        return []
    outside = []
    for m in ITEM_TRANSFORM_RE.finditer(text):
        parts = m.group(2).split()
        if len(parts) != 12:
            continue
        try:
            tx, ty = float(parts[9]) + dx, float(parts[10]) + dy
        except ValueError:
            continue
        if not (0 <= tx <= printer["bed_x"] and 0 <= ty <= printer["bed_y"]):
            oid = re.search(r'objectid="(\d+)"', m.group(1))
            outside.append(oid.group(1) if oid else "?")
    if not outside:
        return []
    return [{"code": "check_plate",
             "text": f"{len(outside)} объект(а) вне плиты {printer['name']} "
                     f"({printer['bed_x']:.0f}x{printer['bed_y']:.0f}): глобальный сдвиг не помещается — "
                     f"подвиньте их в слайсере."}]


def _normalize_filament_maps(xml_text: str) -> tuple[str, list[str]]:
    """Rewrite plate filament_maps to identity (extruder N -> filament N).

    Authors often save with all slots pointing at the loaded spool
    (e.g. "1 1 1 1"); Bambu Studio shows part colors anyway, but Orca
    honors the mapping literally and collapses everything to one color.
    Identity restores the authored per-extruder separation. Arity kept.
    Returns (xml, notes)."""
    notes: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return xml_text, notes
    for meta in root.iter("metadata"):
        if meta.get("key") == "filament_maps":
            ids = re.findall(r"\d+", meta.get("value", ""))
            if not ids:
                continue
            identity = " ".join(str(i + 1) for i in range(len(ids)))
            if meta.get("value", "").strip() != identity:
                meta.set("value", identity)
                notes.append(f"filament_maps normalized to {identity}")
    out = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    return out, notes


def _remap_filament_maps(xml_text: str, remap: dict[int, int], slots: int) -> tuple[str, list[str]]:
    """Remap plate filament_maps/model extruders after trimming. Returns (xml, notes)."""
    notes: list[str] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return xml_text, notes
    for meta in root.iter("metadata"):
        if meta.get("key") == "filament_maps":
            ids = [int(t) for t in re.findall(r"\d+", meta.get("value", ""))]
            new_ids = [remap.get(i - 1, 0) + 1 for i in ids]
            # clamp to slot count (1-based)
            new_ids = [min(max(i, 1), max(slots, 1)) for i in new_ids]
            meta.set("value", " ".join(map(str, new_ids)))
            notes.append(f"filament_maps remapped to {meta.get('value')}")
    for meta in root.iter("metadata"):
        if meta.get("key") == "extruder" and remap:
            try:
                old = int(meta.get("value", "1")) - 1
                meta.set("value", str(remap.get(old, 0) + 1))
            except ValueError:
                pass
    out = '<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="unicode")
    return out, notes


def convert_3mf(data: bytes, printer_id: str, spools: list | None = None,
                allow_extra_pauses: bool = False) -> tuple[bytes, dict]:
    """Convert any supported 3MF for the target printer.

    spools: optional [{colour, type}] per slot — user's own filaments.
    allow_extra_pauses: Pro — single-extruder pause mode when colors > slots.
    Returns (converted_bytes, report).
    """
    printer = get_printer(printer_id)
    notices: list[str | dict] = []
    zin = zipfile.ZipFile(io.BytesIO(data))
    names = zin.namelist()
    source_format = detect_source(names)

    if source_format == "bare":
        notices.append({"code": "no_profile",
                        "text": "File carries geometry only (no author profile): wrapped for "
                                f"{printer['name']} with its official profile. Nothing to translate."})

    # source bed for recentering
    src_bed = DEFAULT_SOURCE_BED
    project = None
    if source_format == "bambu":
        raw = zin.read(PROJECT_SETTINGS).decode("utf-8", errors="replace")
        project = json.loads(raw)
        area = _parse_printable_area(project.get("printable_area", []))
        if area:
            src_bed = area
        else:
            pm = str(project.get("printer_model", ""))
            src_bed = SOURCE_BEDS.get(pm, DEFAULT_SOURCE_BED)
    elif source_format == "prusa":
        project, prusa_notes = _prusa_to_project(zin, names, printer)
        notices.extend(prusa_notes)
        src_bed = DEFAULT_SOURCE_BED

    if project is not None:
        if source_format == "bambu" and _zip_has_manual_supports(zin, names):
            project["_manual_supports"] = True
        paint_used = _paint_used_indices(zin, names) if source_format == "bambu" else None
        if paint_used:
            notices.append({"code": "paint_kept",
                            "text": f"Hand-painted model: {len(paint_used)} color(s) referenced by painting, "
                                    f"all kept."})
        project = convert_bambu_settings(project, printer, notices,
                                         spools=spools,
                                         allow_extra_pauses=allow_extra_pauses,
                                         paint_used=paint_used)
        remap = project.pop("_filament_remap", {})
    else:
        # bare: minimal project pointing at target printer
        project = _bare_project(printer)
        remap = {}

    dx = (printer["bed_x"] - src_bed[0]) / 2.0
    dy = (printer["bed_y"] - src_bed[1]) / 2.0
    moved = False

    zout = io.BytesIO()
    with zipfile.ZipFile(zout, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for name in names:
            blob = zin.read(name)
            # geometry is large: fast compression; metadata: max compression
            level = 1 if (name.startswith("3D/") or name.startswith("Auxiliaries/")
                          or name.startswith("Metadata/plate_") or name.startswith("Metadata/top_")
                          or name.startswith("Metadata/pick_")) else 9
            if name == PROJECT_SETTINGS:
                text = json.dumps(project, indent=4, ensure_ascii=False)
                z.writestr(name, text.replace("\n", "\r\n"), compresslevel=level)
            elif name == MODEL_SETTINGS and isinstance(blob, bytes):
                try:
                    text = blob.decode("utf-8")
                except UnicodeDecodeError:
                    z.writestr(name, blob, compresslevel=level)
                    continue
                if abs(dx) > 1e-9 or abs(dy) > 1e-9:
                    text, changed = _shift_assemble(text, dx, dy)
                    moved = changed or moved
                if source_format == "bambu":
                    text, map_notes = _normalize_filament_maps(text)
                    for n in map_notes:
                        if not any(x.get("code") == "maps_normalized" for x in notices):
                            notices.append({"code": "maps_normalized", "text": n})
                z.writestr(name, text, compresslevel=level)
            elif name == "3D/3dmodel.model" and (abs(dx) > 1e-9 or abs(dy) > 1e-9):
                new_blob, changed = _shift_3dmodel_build(blob, dx, dy)
                z.writestr(name, new_blob, compresslevel=level)
                moved = changed or moved
            else:
                z.writestr(name, blob, compresslevel=level)  # geometry, painting, thumbnails: untouched
        # bare files may lack settings entirely
        if PROJECT_SETTINGS not in names:
            z.writestr(PROJECT_SETTINGS,
                       json.dumps(project, indent=4, ensure_ascii=False).replace("\n", "\r\n"),
                       compresslevel=9)

    if moved:
        notices.append({"code": "recentered",
                        "text": f"Objects moved by ({dx:+.1f}, {dy:+.1f}) mm into the "
                                f"{printer['name']} plate system, layout preserved."})
    else:
        notices.append({"code": "layout_kept",
                        "text": "Object layout already fits the target plate: kept as is."})
    notices.extend(_plate_warnings(zin, names, printer, dx, dy))

    report = {
        "source_format": source_format,
        "printer": {"id": printer["id"], "name": printer["name"]},
        "notices": notices,
    }
    return zout.getvalue(), report


def _bare_project(printer: dict) -> dict:
    return {
        "printer_model": printer["machine_name"].rsplit(" ", 2)[0],
        "printer_settings_id": printer["machine_name"],
        "print_settings_id": printer["process_name"],
        "printable_area": _target_printable_area(printer),
        "printable_height": str(printer["bed_z"]),
        "nozzle_diameter": [printer["nozzle"]],
        "printer_variant": printer["nozzle"],
        "print_compatible_printers": [printer["machine_name"]],
        "filament_colour": ["#FFFFFF"],
        "filament_type": ["PLA"],
        "filament_settings_id": ["Generic PLA @System"],
        "layer_height": "0.2",
    }


def _prusa_to_project(zin: zipfile.ZipFile, names: list[str], printer: dict) -> tuple[dict, list]:
    """Translate a PrusaSlicer project into Orca/Bambu settings vocabulary."""
    notes: list = []
    ini_text = ""
    for n in names:
        ln = n.lower()
        if (ln.endswith(".ini") or "slic3r" in ln or "prusa" in ln) and n.startswith("Metadata/"):
            try:
                ini_text += zin.read(n).decode("utf-8", errors="replace") + "\n"
            except KeyError:
                continue
    raw = _parse_prusa_ini(ini_text)
    if not raw:
        notes.append({"code": "prusa_empty",
                      "text": "PrusaSlicer project found but no readable profile inside: geometry kept, "
                              "author settings could not be recovered."})
        return _bare_project(printer), notes
    proj = _bare_project(printer)
    translated = 0
    for pkey, okey in PRUSA_MAP.items():
        if okey is None or pkey not in raw:
            continue
        val = raw[pkey].strip()
        if pkey == "fill_density":
            val = val.rstrip("%") + "%"
            okey2 = "sparse_infill_density"
            proj[okey2] = val
            translated += 1
            continue
        if pkey == "support_material":
            proj[okey] = "1" if val != "0" else "0"
            translated += 1
            continue
        if pkey in ("top_solid_layers", "bottom_solid_layers", "perimeters"):
            proj[okey] = val
            translated += 1
            continue
        proj[okey] = val
        translated += 1
    # temperatures
    for tkey in ("nozzle_temperature", "bed_temperature"):
        if tkey in raw:
            proj[tkey] = [v.strip() for v in re.split(r"[,;]", raw[tkey]) if v.strip()] or ["0"]
    notes.append({"code": "prusa_translated",
                  "text": f"PrusaSlicer profile translated key-by-key into OrcaSlicer vocabulary "
                          f"({translated} settings kept: layers, walls, infill, supports, temperatures)."})
    return proj, notes


# ---------------------------------------------------------------- process preset

# Keys that belong to machine/filament profiles — excluded from process presets.
PRESET_EXCLUDE_SUBSTRINGS = (
    "printer_", "printable_", "machine_", "nozzle_diameter", "nozzle_type",
    "nozzle_volume", "nozzle_height", "nozzle_hrc", "filament_", "extruder_",
    "print_compatible", "compatible_printers", "inherits", "from", "version",
    "curr_bed_type", "bed_custom", "bed_exclude", "bed_temperature_formula",
    "default_print_profile", "default_filament", "default_nozzle",
)


def build_process_preset(project: dict, name: str) -> dict:
    """Author quality settings as a flat OrcaSlicer user process preset.

    Flat (no inherits) + SemVer version: user presets with bare inherits are
    silently dropped by the slicer, flat ones load.
    """
    preset: dict = {}
    for key, val in project.items():
        if key.startswith("_"):
            continue
        if key in ("name", "from", "version"):
            continue
        kl = key.lower()
        if any(s in kl for s in PRESET_EXCLUDE_SUBSTRINGS):
            continue
        if _is_dropped(key):
            continue
        preset[key] = copy.deepcopy(val)
    preset["name"] = name
    preset["version"] = "2.5.2"
    preset["from"] = "User"
    return preset
