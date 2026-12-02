"""PrintBridge folder watcher — auto-convert new .3mf files (stdlib only).

Polls a folder (default ~/Downloads), converts new Bambu/Orca/Prusa .3mf
projects for your Flashforge and optionally opens the result in OrcaSlicer.

    python3 watcher.py --dir ~/Загрузки --printer ad5x --once
    python3 watcher.py --printer creator5_pro --open
    python3 watcher.py --server http://127.0.0.1:8099 --token <api_token> --printer ad5x

Converted files are skipped (name contains __<printer>.3mf) so no loops.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from profiles import PRINTERS

SKIP_RE = re.compile(r"__(ad5x|ad5m|ad5m_pro|creator5|creator5_pro)\.3mf$", re.I)
ORCA = os.path.expanduser("~/Applications/OrcaSlicer_V2.5.2.AppImage")


def convert_local(data: bytes, printer: str) -> tuple[bytes, dict]:
    from converter import convert_3mf
    return convert_3mf(data, printer)


def convert_via_server(server: str, token: str, printer: str, data: bytes) -> tuple[bytes, dict]:
    req = urllib.request.Request(
        f"{server.rstrip('/')}/api/convert?printer={printer}", data=data,
        headers={"Content-Type": "application/octet-stream", "X-Token": token})
    with urllib.request.urlopen(req, timeout=300) as r:
        rep = json.loads(r.read().decode())
    if not rep.get("ok"):
        raise RuntimeError(rep.get("error", "convert_failed"))
    dl = urllib.request.Request(
        f"{server.rstrip('/')}{rep['download']}?token={token}")
    with urllib.request.urlopen(dl, timeout=300) as r:
        return r.read(), rep


def out_name(src: str, printer: str) -> str:
    stem = os.path.basename(src)
    if stem.lower().endswith(".3mf"):
        stem = stem[:-4]
    return os.path.join(os.path.dirname(src), f"{stem}__{printer}.3mf")


def process(path: str, args) -> bool:
    if SKIP_RE.search(path):
        return False
    dst = out_name(path, args.printer)
    if os.path.exists(dst):
        return False
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError:
        return False
    if len(data) < 100 or data[:2] != b"PK":
        return False
    try:
        if args.server:
            blob, rep = convert_via_server(args.server, args.token, args.printer, data)
        else:
            blob, rep = convert_local(data, args.printer)
    except Exception as e:
        print(f"FAIL {path}: {e}")
        return False
    with open(dst, "wb") as f:
        f.write(blob)
    print(f"OK {dst} ({rep.get('source_format')}, "
          f"{';'.join(n['code'] for n in rep.get('notices', []))})")
    if args.open and os.path.isfile(ORCA):
        subprocess.Popen([ORCA, dst], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


def scan(folder: str, args, seen: set) -> None:
    try:
        names = os.listdir(folder)
    except OSError:
        return
    for n in sorted(names):
        if not n.lower().endswith(".3mf"):
            continue
        p = os.path.join(folder, n)
        if p in seen or not os.path.isfile(p):
            continue
        size1 = os.path.getsize(p)
        time.sleep(2)  # still-growing download guard
        try:
            size2 = os.path.getsize(p)
        except OSError:
            continue
        if size1 != size2 or size1 == 0:
            continue
        seen.add(p)
        process(p, args)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=os.path.expanduser("~/Загрузки"))
    ap.add_argument("--printer", default="ad5x", choices=sorted(PRINTERS))
    ap.add_argument("--server", default="")
    ap.add_argument("--token", default="")
    ap.add_argument("--open", action="store_true", help="open result in OrcaSlicer")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=10)
    args = ap.parse_args()
    seen: set = set()
    if args.once:
        scan(args.dir, args, seen)
        return
    print(f"watching {args.dir} -> {args.printer} (Ctrl+C to stop)")
    while True:
        scan(args.dir, args, seen)
        time.sleep(max(args.interval, 2))


if __name__ == "__main__":
    main()
