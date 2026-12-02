"""Converter verification on real Bambu-format 3MF samples (stdlib unittest)."""
import io
import json
import sys
import unittest
import zipfile

sys.path.insert(0, "/home/alexey/project/forgebridge-clone")

from converter import convert_3mf, detect_source
from profiles import PRINTERS

SAMPLE = "/home/alexey/Загрузки/Amazing_Support_Settings.3mf"


class TestConvert(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(SAMPLE, "rb") as f:
            cls.src = f.read()

    def test_detect_bambu(self):
        names = zipfile.ZipFile(io.BytesIO(self.src)).namelist()
        self.assertEqual(detect_source(names), "bambu")

    def test_convert_ad5x(self):
        out, report = convert_3mf(self.src, "ad5x")
        self.assertGreater(len(out), 10000)
        self.assertEqual(report["source_format"], "bambu")
        z = zipfile.ZipFile(io.BytesIO(out))
        proj = json.loads(z.read("Metadata/project_settings.config").decode("utf-8"))
        # machine replaced
        self.assertEqual(proj["printer_settings_id"], "Flashforge AD5X 0.4 nozzle")
        self.assertEqual(proj["printer_model"], "Flashforge AD5X")
        self.assertEqual(proj["printable_area"], ["0x0", "220x0", "220x220", "0x220"])
        self.assertEqual(proj["nozzle_diameter"], ["0.4"])
        # quality kept
        self.assertIn("layer_height", proj)
        self.assertIn("wall_loops", proj)
        self.assertIn("sparse_infill_density", proj)
        # speeds dropped
        speed_keys = [k for k in proj if "speed" in k.lower() and "fan" not in k.lower()]
        self.assertEqual(speed_keys, [], f"speeds leaked: {speed_keys}")
        accel_keys = [k for k in proj if "accel" in k.lower() or "jerk" in k.lower()]
        self.assertEqual(accel_keys, [], f"kinematics leaked: {accel_keys}")
        # gcode dropped (comes from target profile)
        self.assertNotIn("machine_start_gcode", proj)
        # filament vendor remapped
        for fid in proj["filament_settings_id"]:
            self.assertNotIn("@BBL", fid)
        # geometry untouched: object meshes byte-identical; only plate
        # placement transforms in 3dmodel.model may shift to target bed
        zin = zipfile.ZipFile(io.BytesIO(self.src))
        import re as _re
        for n in zin.namelist():
            if n.startswith("3D/Objects/") or "/Model Pictures/" in n or n.startswith("Auxiliaries/"):
                self.assertEqual(z.read(n), zin.read(n), f"geometry changed: {n}")
        if "3D/3dmodel.model" in zin.namelist():
            a = zin.read("3D/3dmodel.model")
            b = z.read("3D/3dmodel.model")
            strip = lambda d: _re.sub(rb'transform="[^"]*"', b'transform=""', d)
            self.assertEqual(strip(a), strip(b), "3dmodel.model changed beyond transforms")
        # notices present
        codes = [n["code"] for n in report["notices"]]
        self.assertIn("machine_replaced", codes)

    def test_all_printers(self):
        for pid, p in PRINTERS.items():
            out, report = convert_3mf(self.src, pid)
            z = zipfile.ZipFile(io.BytesIO(out))
            proj = json.loads(z.read("Metadata/project_settings.config").decode("utf-8"))
            self.assertEqual(proj["printer_settings_id"], p["machine_name"], pid)

    def test_unknown_printer(self):
        with self.assertRaises(ValueError):
            convert_3mf(self.src, "nope")

    def test_color_maps_identity(self):
        """Extruder N -> filament N: no one-color collapse in the slicer."""
        import re as _re
        with open("/home/alexey/Загрузки/FUZZY SKIN Masterskaya Lumi - articulated goat (2 versions) от 21..3mf", "rb") as f:
            gsrc = f.read()
        out, rep = convert_3mf(gsrc, "ad5x")
        z = zipfile.ZipFile(io.BytesIO(out))
        proj = json.loads(z.read("Metadata/project_settings.config").decode("utf-8"))
        n = len(proj["filament_colour"])
        self.assertEqual([str(x) for x in proj["filament_map"]],
                         [str(i + 1) for i in range(n)])
        ms = z.read("Metadata/model_settings.config").decode("utf-8")
        found = False
        for m in _re.finditer(r'filament_maps" value="([^"]*)"', ms):
            found = True
            ids = m.group(1).split()
            self.assertEqual(ids, [str(i + 1) for i in range(len(ids))])
        self.assertTrue(found)
        self.assertIn("maps_normalized", [x["code"] for x in rep["notices"]])

    def test_orientation_goat_nose_up(self):
        """Plate 'goat' (obj 21, rotated item matrix): pink nose must sit
        above the model mean, matching the embedded plate thumbnail."""
        from preview import parse_3mf_preview
        with open("/home/alexey/Загрузки/FUZZY SKIN Masterskaya Lumi - articulated goat (2 versions) от 21..3mf", "rb") as f:
            gsrc = f.read()
        pv = parse_3mf_preview(gsrc, geometry_plates=[1])
        plate = pv["plates"][1]
        self.assertTrue(plate["loaded"])
        allz, nosez = [], []
        for o in plate["objects"]:
            for (x, y, z), (r, g, b) in zip(o["positions"], o["colors"]):
                allz.append(z)
                if abs(r - 0.961) < 0.02 and abs(g - 0.353) < 0.02 and abs(b - 0.455) < 0.02:
                    nosez.append(z)
        self.assertTrue(nosez, "no pink nose verts found")
        mean_all = sum(allz) / len(allz)
        mean_nose = sum(nosez) / len(nosez)
        self.assertGreater(mean_nose, mean_all,
                           f"nose z {mean_nose:.1f} not above mean {mean_all:.1f}: upside down")

    def test_paint_trim_keeps_used(self):
        """Painted models: keep exactly the painted colors, indices stay valid."""
        from converter import _decode_paint_state, _paint_used_indices
        with open("/home/alexey/Загрузки/model_bambu_hybrid_plate.3mf", "rb") as f:
            src = f.read()
        import io as _io
        used = _paint_used_indices(zipfile.ZipFile(_io.BytesIO(src)),
                                   zipfile.ZipFile(_io.BytesIO(src)).namelist())
        self.assertTrue(used)
        out, rep = convert_3mf(src, "ad5x")
        proj = json.loads(zipfile.ZipFile(_io.BytesIO(out))
                          .read("Metadata/project_settings.config").decode("utf-8"))
        self.assertEqual(len(proj["filament_colour"]), max(used) + 1)
        self.assertIn("paint_kept", [n["code"] for n in rep["notices"]])

    def _six_color_src(self):
        zin = zipfile.ZipFile(io.BytesIO(self.src))
        proj = json.loads(zin.read("Metadata/project_settings.config").decode("utf-8"))
        cols = ["#FF0000", "#00FF00", "#0000FF", "#FFFF00", "#FF00FF", "#00FFFF"]
        proj["filament_colour"] = cols
        proj["filament_type"] = ["PLA"] * 6
        proj["filament_settings_id"] = ["Generic PLA @System"] * 6
        proj["filament_map"] = "1 2 3 4 5 6"
        proj.pop("single_extruder_multi_material", None)  # P2S source carries it; fixture must not
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for n in zin.namelist():
                blob = zin.read(n)
                if n == "Metadata/project_settings.config":
                    blob = json.dumps(proj).replace("\n", "\r\n").encode()
                z.writestr(n, blob)
        return buf.getvalue()

    def test_extra_colors_free_vs_pro(self):
        six = self._six_color_src()
        out, rep = convert_3mf(six, "ad5x")  # 6 colors, 4 slots, no pauses
        codes = [n["code"] for n in rep["notices"]]
        self.assertIn("colors_over_slots", codes)
        proj = json.loads(zipfile.ZipFile(io.BytesIO(out))
                          .read("Metadata/project_settings.config").decode("utf-8"))
        self.assertNotIn("single_extruder_multi_material", proj)
        out, rep = convert_3mf(six, "ad5x", allow_extra_pauses=True)
        codes = [n["code"] for n in rep["notices"]]
        self.assertIn("pauses_ready", codes)
        proj = json.loads(zipfile.ZipFile(io.BytesIO(out))
                          .read("Metadata/project_settings.config").decode("utf-8"))
        self.assertEqual(proj.get("single_extruder_multi_material"), "1")

    def test_my_spools(self):
        spools = [{"type": "PETG", "colour": "#123456"}, {"type": "ABS", "colour": "#654321"}]
        out, rep = convert_3mf(self.src, "ad5x", spools=spools)
        proj = json.loads(zipfile.ZipFile(io.BytesIO(out))
                          .read("Metadata/project_settings.config").decode("utf-8"))
        self.assertEqual(proj["filament_colour"][0], "#123456")
        self.assertEqual(proj["filament_type"][0], "PETG")
        self.assertEqual(proj["filament_settings_id"][0], "Generic PETG @System")
        self.assertIn("my_spools", [n["code"] for n in rep["notices"]])

    def test_build_process_preset(self):
        from converter import build_process_preset
        out, _ = convert_3mf(self.src, "ad5x")
        proj = json.loads(zipfile.ZipFile(io.BytesIO(out))
                          .read("Metadata/project_settings.config").decode("utf-8"))
        preset = build_process_preset(proj, "Test @PrintBridge")
        self.assertEqual(preset["name"], "Test @PrintBridge")
        self.assertEqual(preset["from"], "User")
        self.assertIn("version", preset)
        self.assertIn("layer_height", preset)
        self.assertNotIn("printer_settings_id", preset)
        self.assertNotIn("machine_start_gcode", preset)
        self.assertFalse(any(k.startswith("_") for k in preset))

    def test_preview_geometry(self):
        from preview import parse_3mf_preview
        out, _ = convert_3mf(self.src, "ad5x")
        pv = parse_3mf_preview(out)
        self.assertEqual(pv["bed"], [220.0, 220.0])
        self.assertTrue(pv["plates"], "no plates extracted")
        p0 = pv["plates"][0]
        self.assertTrue(p0["objects"], "no meshes extracted")
        self.assertGreater(pv["stats"]["tris"], 0)
        for o in p0["objects"]:
            self.assertEqual(len(o["positions"]), len(o["colors"]))
            for p in o["positions"][::997]:
                self.assertEqual(len(p), 3)
                self.assertTrue(all(-500 < v < 1500 for v in p), p)
            for c in o["colors"][::997]:
                self.assertTrue(all(0.0 <= v <= 1.0 for v in c), c)
        # every position must sit on/above the bed area after centering
        xs = [p[0] for o in p0["objects"] for p in o["positions"][::199]]
        self.assertGreaterEqual(min(xs), -1)
        self.assertLessEqual(max(xs), 221)

    def test_presets_exist_in_orca(self):
        """Every referenced preset must exist in the installed OrcaSlicer."""
        import json as _json
        import os as _os
        cache = _os.path.expanduser("~/.config/OrcaSlicer/cache/wizard_profile_data.json")
        if not _os.path.isfile(cache):
            self.skipTest("no OrcaSlicer cache on this machine")
        d = _json.load(open(cache))
        machines = d["profile"]["machine"]
        filaments = d["profile"]["filament"]
        for pid, p in PRINTERS.items():
            self.assertIn(p["machine_name"], machines, pid)
        for t in ("PLA", "PETG", "ABS", "ASA", "TPU"):
            self.assertIn(f"Generic {t} @System", filaments, t)


if __name__ == "__main__":
    unittest.main(verbosity=2)
