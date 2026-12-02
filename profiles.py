"""ForgeBridge analog — target printer profiles.

Facts (bed sizes, preset names) observed from OrcaSlicer 2.5.2 shipped
Flashforge profile set (cache/wizard_profile_data.json) and the public
ForgeBridge printer list. No vendor code copied — only names/dimensions.
"""
from __future__ import annotations

PRINTERS = {
    "ad5x": {
        "id": "ad5x",
        "name": "Flashforge AD5X",
        "family": "Adventurer",
        "slots": 4,          # IFS, multicolor
        "extruders": 1,
        "bed_x": 220.0,
        "bed_y": 220.0,
        "bed_z": 220.0,
        "machine_name": "Flashforge AD5X 0.4 nozzle",
        "nozzle": "0.4",
        "process_name": "0.20mm Standard @Flashforge AD5X 0.4 nozzle",
    },
    "ad5m": {
        "id": "ad5m",
        "name": "Flashforge Adventurer 5M",
        "family": "Adventurer",
        "slots": 1,
        "extruders": 1,
        "bed_x": 220.0,
        "bed_y": 220.0,
        "bed_z": 220.0,
        "machine_name": "Flashforge Adventurer 5M 0.4 Nozzle",
        "nozzle": "0.4",
        "process_name": "0.20mm Standard @Flashforge AD5M 0.4 Nozzle",
    },
    "ad5m_pro": {
        "id": "ad5m_pro",
        "name": "Flashforge Adventurer 5M Pro",
        "family": "Adventurer",
        "slots": 1,
        "extruders": 1,
        "bed_x": 220.0,
        "bed_y": 220.0,
        "bed_z": 220.0,
        "machine_name": "Flashforge Adventurer 5M Pro 0.4 Nozzle",
        "nozzle": "0.4",
        "process_name": "0.20mm Standard @Flashforge AD5M Pro 0.4 Nozzle",
    },
    "creator5": {
        "id": "creator5",
        "name": "Flashforge Creator 5",
        "family": "Creator",
        "slots": 4,          # 4 independent toolheads
        "extruders": 4,
        "bed_x": 256.0,
        "bed_y": 256.0,
        "bed_z": 256.0,
        "machine_name": "Flashforge Creator 5 0.4 nozzle",
        "nozzle": "0.4",
        "process_name": "0.20mm Standard @Flashforge Creator 5 0.4 nozzle",
    },
    "creator5_pro": {
        "id": "creator5_pro",
        "name": "Flashforge Creator 5 Pro",
        "family": "Creator",
        "slots": 4,
        "extruders": 4,
        "bed_x": 256.0,
        "bed_y": 256.0,
        "bed_z": 256.0,
        "machine_name": "Flashforge Creator 5 Pro 0.4 nozzle",
        "nozzle": "0.4",
        "process_name": "0.20mm Standard @Flashforge Creator 5 Pro 0.4 nozzle",
    },
}

# Known source beds (printable_area bbox) for recentering plate coordinates.
SOURCE_BEDS = {
    "Bambu Lab A1": (256.0, 256.0),
    "Bambu Lab A1 Mini": (180.0, 180.0),
    "Bambu Lab P1S": (256.0, 256.0),
    "Bambu Lab P1P": (256.0, 256.0),
    "Bambu Lab X1 Carbon": (256.0, 256.0),
    "Bambu Lab X1E": (256.0, 256.0),
    "Bambu Lab H2D": (325.0, 320.0),
    "Bambu Lab H2S": (325.0, 320.0),
    "Prusa MK4": (250.0, 210.0),
    "Prusa MK4S": (250.0, 210.0),
    "Prusa MK3": (250.0, 210.0),
    "Prusa XL": (360.0, 360.0),
    "Prusa CORE One": (250.0, 220.0),
    "Creality K1": (220.0, 220.0),
    "Creality K2": (250.0, 250.0),
}
DEFAULT_SOURCE_BED = (256.0, 256.0)


def get(printer_id: str) -> dict:
    try:
        return PRINTERS[printer_id]
    except KeyError:
        raise ValueError(f"unknown printer: {printer_id}")
