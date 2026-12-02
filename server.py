"""PrintBridge — local-first 3MF conversion service with Pro features (stdlib only).

Free: convert + download (anonymous OK, in-memory 1h).
Account: history, My Filaments (spools), process-preset export, API token.
Pro: 300MB uploads, >4-color pause mode, 50 downloads/day (free: 3/month).

Run:  python3 server.py [--port 8099] [--make-pro user@example.com]
DB:   data.db (sqlite3) + data/results/*.3mf + data/thumbs/*.png
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import mimetypes
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from converter import build_process_preset, convert_3mf
from preview import parse_3mf_preview
from profiles import PRINTERS

BASE = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(BASE, "web")
DATA = os.path.join(BASE, "data")
RESULTS = os.path.join(DATA, "results")
THUMBS = os.path.join(DATA, "thumbs")
DB_PATH = os.path.join(DATA, "data.db")

FREE_UPLOAD = 100 * 1024 * 1024
PRO_UPLOAD = 300 * 1024 * 1024
FREE_DL_MONTH = 3
PRO_DL_DAY = 50
SESSION_DAYS = 30
TTL = 3600  # anonymous in-memory results

STORE: dict[str, dict] = {}
PV_CACHE: dict[tuple, dict] = {}  # (source_token, plate) -> preview response
PV_MAX = 12  # ~12 plates x ~13MB worst case; LRU-evicted
BLOB_CACHE: dict[str, dict] = {}  # token -> decompressed 3MF blobs (skip re-inflate)
BLOB_MAX = 2  # ~2 files x ~120MB worst case; LRU-evicted
LOCK = threading.Lock()
DB_LOCK = threading.Lock()


# ---------------------------------------------------------------- db

def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def init_db():
    os.makedirs(RESULTS, exist_ok=True)
    os.makedirs(THUMBS, exist_ok=True)
    with DB_LOCK, db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
          id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL,
          salt BLOB NOT NULL, hash BLOB NOT NULL, pro INTEGER DEFAULT 0,
          created REAL NOT NULL, api_token TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
          token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, exp REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS conversions(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT,
          printer TEXT, source_format TEXT, created REAL NOT NULL,
          size INTEGER, thumb TEXT, notices TEXT, fkey TEXT UNIQUE NOT NULL);
        CREATE TABLE IF NOT EXISTS downloads(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL,
          conv_id INTEGER, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS spools(
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, name TEXT,
          material TEXT, colour TEXT, grams REAL);
        CREATE TABLE IF NOT EXISTS slots(
          user_id INTEGER NOT NULL, printer TEXT NOT NULL, slot INTEGER NOT NULL,
          spool_id INTEGER, PRIMARY KEY(user_id, printer, slot));
        """)


def hash_pw(pw: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", pw.encode(), salt, 200_000)


def get_user_by_token(tok: str | None):
    if not tok:
        return None
    with DB_LOCK, db() as con:
        row = con.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token=? AND s.exp>?", (tok, time.time())).fetchone()
        if row:
            return dict(row)
        row = con.execute("SELECT * FROM users WHERE api_token=?", (tok,)).fetchone()
        return dict(row) if row else None


def quota(user: dict) -> dict:
    now = time.time()
    if user["pro"] >= 2:
        return {"used": 0, "limit": None, "period": "day"}
    with DB_LOCK, db() as con:
        if user["pro"]:
            start = now - 86400
            used = con.execute("SELECT COUNT(*) c FROM downloads WHERE user_id=? AND created>?",
                               (user["id"], start)).fetchone()["c"]
            return {"used": used, "limit": PRO_DL_DAY, "period": "day"}
        lt = time.localtime(now)
        start = time.mktime((lt.tm_year, lt.tm_mon, 1, 0, 0, 0, 0, 0, -1))
        used = con.execute("SELECT COUNT(*) c FROM downloads WHERE user_id=? AND created>?",
                           (user["id"], start)).fetchone()["c"]
        return {"used": used, "limit": FREE_DL_MONTH, "period": "month"}


# ---------------------------------------------------------------- uploads

def _tok(data: bytes) -> str:
    return hashlib.sha256(f"{time.time_ns()}".encode() + data[:4096]).hexdigest()[:32]


def _gc():
    now = time.time()
    with LOCK:
        for k in [k for k, v in STORE.items() if now - v["ts"] > TTL]:
            del STORE[k]
        for k in [k for k, v in PV_CACHE.items() if now - v["ts"] > TTL]:
            del PV_CACHE[k]
        for k in [k for k, v in BLOB_CACHE.items() if now - v["ts"] > TTL]:
            del BLOB_CACHE[k]
        while len(BLOB_CACHE) > BLOB_MAX:
            BLOB_CACHE.pop(next(iter(BLOB_CACHE)))
        while len(PV_CACHE) > PV_MAX:
            PV_CACHE.pop(next(iter(PV_CACHE)))


def _blobs_for(tok: str, data: bytes) -> dict[str, bytes]:
    """Decompressed 3MF members, cached per token (inflate once per file)."""
    with LOCK:
        hit = BLOB_CACHE.get(tok)
        if hit and time.time() - hit["ts"] <= TTL:
            del BLOB_CACHE[tok]
            BLOB_CACHE[tok] = hit
            return hit["blobs"]
    z = zipfile.ZipFile(io.BytesIO(data))
    want = [n for n in z.namelist()
            if n == "3D/3dmodel.model" or n.startswith("3D/Objects/")
            or (n.startswith("Metadata/") and n.endswith(".config"))]
    blobs = {n: z.read(n) for n in want}
    with LOCK:
        BLOB_CACHE[tok] = {"ts": time.time(), "blobs": blobs}
        while len(BLOB_CACHE) > BLOB_MAX:
            BLOB_CACHE.pop(next(iter(BLOB_CACHE)))
    return blobs


def parse_upload(handler, limit: int) -> tuple[str, bytes] | tuple[None, None]:
    length = int(handler.headers.get("Content-Length") or 0)
    if length <= 0 or length > limit:
        return None, None
    body = handler.rfile.read(length)
    ctype = handler.headers.get("Content-Type", "")
    if "multipart/form-data" in ctype:
        m = re.search(r"boundary=([^;]+)", ctype)
        if not m:
            return None, None
        boundary = ("--" + m.group(1).strip().strip('"')).encode()
        for part in body.split(boundary):
            if b"Content-Disposition" not in part or b'filename="' not in part:
                continue
            head, _, payload = part.partition(b"\r\n\r\n")
            payload = payload.rsplit(b"\r\n", 1)[0]
            fn = re.search(br'filename="([^"]*)"', head)
            filename = fn.group(1).decode("utf-8", "replace") if fn else "upload.3mf"
            return os.path.basename(filename), payload
        return None, None
    return "upload.3mf", body


def converted_name(original: str, printer_id: str) -> str:
    stem = os.path.basename(original or "model.3mf")
    if stem.lower().endswith(".3mf"):
        stem = stem[:-4]
    stem = re.sub(r"[^\w\-. ]+", "_", stem).strip()[:80] or "model"
    return f"{stem}__{printer_id}.3mf"


def content_disposition(filename: str) -> str:
    """Attachment header safe for non-latin names (RFC 6266/5987)."""
    ascii_name = re.sub(r'[^\x20-\x7e]', '_', filename).replace('"', '_') or "file"
    return (f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{urllib.parse.quote(filename, safe='')}")


def extract_thumb(data: bytes, fkey: str) -> str | None:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
        names = z.namelist()
        for cand in ("Metadata/plate_1.png", "Metadata/top_1.png",
                     "Auxiliaries/.thumbnails/thumbnail_small.png",
                     "Auxiliaries/.thumbnails/thumbnail_3mf.png"):
            if cand in names:
                blob = z.read(cand)
                if len(blob) < 600_000 and blob[:8] == b"\x89PNG\r\n\x1a\n":
                    with open(os.path.join(THUMBS, fkey + ".png"), "wb") as f:
                        f.write(blob)
                    return fkey + ".png"
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- handler

class Handler(BaseHTTPRequestHandler):
    server_version = "PrintBridge/0.2"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {self.command} {self.path} " + (fmt % args) + "\n")

    # -- plumbing --
    def _send(self, code, data: bytes, ctype: str, extra: dict | None = None):
        try:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass  # browser gave up waiting (thumbnail reload, navigation)

    def _json(self, code, obj):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

    def _cookies(self) -> dict:
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k] = v
        return out

    def _user(self, qs_token=None):
        hdr = self.headers.get("X-Token")
        sess = self._cookies().get("pb_session")
        return get_user_by_token(hdr or sess or qs_token)

    def _body_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 1_000_000:
                return {}
            return json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return {}

    # -- GET --
    def do_GET(self):
        _gc()
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        if path == "/":
            return self._page("index.html")
        if path == "/app":
            return self._page("app.html")
        if path == "/account":
            return self._page("account.html")
        if path == "/api/printers":
            return self._json(200, {"printers": list(PRINTERS.values())})
        if path == "/api/auth/me":
            u = self._user()
            if not u:
                return self._json(200, {"ok": True, "user": None})
            return self._json(200, {"ok": True, "user": {"email": u["email"], "pro": bool(u["pro"])},
                                    "quota": quota(u)})
        if path == "/api/account/token":
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            return self._json(200, {"ok": True, "api_token": u["api_token"]})
        if path == "/api/history":
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            with DB_LOCK, db() as con:
                rows = con.execute("SELECT id,name,printer,source_format,created,size,thumb,"
                                   "notices,fkey FROM conversions WHERE user_id=? ORDER BY id DESC LIMIT 100",
                                   (u["id"],)).fetchall()
            return self._json(200, {"ok": True, "entries": [
                {"id": r["id"], "name": r["name"], "printer": r["printer"],
                 "source_format": r["source_format"], "created": r["created"],
                 "size": r["size"], "thumb": ("/api/history/%d/thumb" % r["id"]) if r["thumb"] else None,
                 "download": "/api/download/" + r["fkey"],
                 "preset": "/api/preset/" + r["fkey"],
                 "notices": json.loads(r["notices"] or "[]")} for r in rows]})
        m = re.match(r"^/api/history/(\d+)/thumb$", path)
        if m:
            u = self._user()
            with DB_LOCK, db() as con:
                r = con.execute("SELECT thumb,user_id FROM conversions WHERE id=?", (m.group(1),)).fetchone()
            if not r or not r["thumb"] or (u and r["user_id"] != u["id"]):
                return self._json(404, {"ok": False})
            fp = os.path.join(THUMBS, os.path.basename(r["thumb"]))
            if os.path.isfile(fp):
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            return self._json(404, {"ok": False})
        if path.startswith("/api/download/"):
            return self._download(path.rsplit("/", 1)[-1])
        if path.startswith("/api/preset/"):
            return self._preset(path.rsplit("/", 1)[-1])
        if path.startswith("/api/preview/"):
            return self._preview(path.rsplit("/", 1)[-1])
        if path == "/api/spools":
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            with DB_LOCK, db() as con:
                spools = [dict(r) for r in con.execute(
                    "SELECT id,name,material,colour,grams FROM spools WHERE user_id=? ORDER BY id", (u["id"],))]
                slots = {f"{r['printer']}:{r['slot']}": r["spool_id"] for r in con.execute(
                    "SELECT printer,slot,spool_id FROM slots WHERE user_id=?", (u["id"],))}
            return self._json(200, {"ok": True, "spools": spools, "slots": slots})
        if path.startswith("/assets/") or path.startswith("/app/assets/"):
            rel = path.split("/assets/", 1)[-1]
            if ".." in rel:
                return self._json(400, {"ok": False})
            fpath = os.path.join(WEB, "assets", rel)
            if os.path.isfile(fpath):
                ctype, _ = mimetypes.guess_type(fpath)
                with open(fpath, "rb") as f:
                    return self._send(200, f.read(), ctype or "application/octet-stream",
                                      {"Cache-Control": "public, max-age=86400"})
            return self._json(404, {"ok": False, "error": "not_found"})
        return self._json(404, {"ok": False, "error": "not_found"})

    def _page(self, name):
        with open(os.path.join(WEB, name), "rb") as f:
            self._send(200, f.read(), "text/html; charset=utf-8",
                       {"Cache-Control": "no-cache"})

    def _resolve_result(self, tok):
        with LOCK:
            if tok in STORE:
                return {"data": STORE[tok]["data"], "name": STORE[tok]["name"],
                        "user_id": None, "conv_id": None}
        with DB_LOCK, db() as con:
            r = con.execute("SELECT * FROM conversions WHERE fkey=?", (tok,)).fetchone()
        if not r:
            return None
        fp = os.path.join(RESULTS, tok + ".3mf")
        if not os.path.isfile(fp):
            return None
        with open(fp, "rb") as f:
            return {"data": f.read(), "name": r["name"], "user_id": r["user_id"], "conv_id": r["id"]}

    def _download(self, tok):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        item = self._resolve_result(tok)
        if not item:
            return self._json(404, {"ok": False, "error": "expired_or_unknown"})
        u = self._user((qs.get("token") or [None])[0])
        if item["user_id"] is not None:
            if not u or u["id"] != item["user_id"]:
                return self._json(403, {"ok": False, "error": "login_required"})
            q = quota(u)
            if q["limit"] is not None and q["used"] >= q["limit"]:
                return self._json(402, {"ok": False, "error": "quota_exceeded", "quota": q})
            with DB_LOCK, db() as con:
                con.execute("INSERT INTO downloads(user_id,conv_id,created) VALUES(?,?,?)",
                            (u["id"], item["conv_id"], time.time()))
        return self._send(200, item["data"], "model/3mf",
                          {"Content-Disposition": content_disposition(item["name"])})

    def _preview(self, tok):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        item = self._resolve_result(tok)
        if not item:
            return self._json(404, {"ok": False, "error": "expired_or_unknown"})
        u = self._user((qs.get("token") or [None])[0])
        if item["user_id"] is not None and (not u or u["id"] != item["user_id"]):
            return self._json(403, {"ok": False, "error": "login_required"})
        try:
            plate = int((qs.get("plate") or ["0"])[0])
            with LOCK:
                hit = PV_CACHE.get((tok, plate))
                if hit and time.time() - hit["ts"] <= TTL:
                    del PV_CACHE[(tok, plate)]
                    PV_CACHE[(tok, plate)] = hit  # mark recent
                    body = json.dumps({"ok": True, "name": item["name"], **hit["pv"]}).encode()
                    return self._send(200, body, "application/json; charset=utf-8")
            pv = parse_3mf_preview(item["data"], binary=True,
                                   geometry_plates=[plate],
                                   file_blobs=_blobs_for(tok, item["data"]))
            with LOCK:
                PV_CACHE[(tok, plate)] = {"ts": time.time(), "pv": pv}
        except Exception:
            return self._json(422, {"ok": False, "error": "preview_failed"})
        body = json.dumps({"ok": True, "name": item["name"], **pv}).encode()
        return self._send(200, body, "application/json; charset=utf-8")

    def _preset(self, tok):
        u = self._user()
        if not u:
            return self._json(401, {"ok": False, "error": "login_required"})
        item = self._resolve_result(tok)
        if not item or (item["user_id"] is not None and item["user_id"] != u["id"]):
            return self._json(404, {"ok": False, "error": "expired_or_unknown"})
        try:
            proj = json.loads(zipfile.ZipFile(io.BytesIO(item["data"]))
                              .read("Metadata/project_settings.config").decode("utf-8"))
        except Exception:
            return self._json(422, {"ok": False, "error": "no_settings"})
        stem = item["name"].rsplit("__", 1)[0]
        preset = build_process_preset(proj, f"{stem} @PrintBridge")
        body = json.dumps(preset, indent=4, ensure_ascii=False).encode()
        return self._send(200, body, "application/json",
                          {"Content-Disposition": content_disposition(f"{stem}.process.json")})

    # -- POST/PUT/DELETE --
    def do_POST(self):
        _gc()
        parsed = urllib.parse.urlparse(self.path)
        path, qs = parsed.path, urllib.parse.parse_qs(parsed.query)
        if path == "/api/auth/register":
            return self._register()
        if path == "/api/auth/login":
            return self._login()
        if path == "/api/auth/logout":
            return self._logout()
        if path == "/api/account/token/regen":
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            tok = secrets.token_hex(24)
            with DB_LOCK, db() as con:
                con.execute("UPDATE users SET api_token=? WHERE id=?", (tok, u["id"]))
            return self._json(200, {"ok": True, "api_token": tok})
        if path == "/api/convert":
            return self._convert(qs)
        if path == "/api/preview-upload":
            return self._preview_upload()
        if path == "/api/spools":
            return self._spool_create()
        if path == "/api/slots":
            return self._slot_set()
        return self._json(404, {"ok": False, "error": "not_found"})

    def do_PUT(self):
        if self.path.startswith("/api/spools"):
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            sid = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("id", [None])[0]
            body = self._body_json()
            with DB_LOCK, db() as con:
                con.execute("UPDATE spools SET name=?,material=?,colour=?,grams=? WHERE id=? AND user_id=?",
                            (body.get("name", ""), str(body.get("material", "PLA"))[:20].upper(),
                             body.get("colour", "#FFFFFF"), float(body.get("grams") or 0), sid, u["id"]))
            return self._json(200, {"ok": True})
        return self._json(404, {"ok": False})

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/spools":
            u = self._user()
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            sid = urllib.parse.parse_qs(parsed.query).get("id", [None])[0]
            with DB_LOCK, db() as con:
                con.execute("DELETE FROM spools WHERE id=? AND user_id=?", (sid, u["id"]))
                con.execute("UPDATE slots SET spool_id=NULL WHERE spool_id=? AND user_id=?", (sid, u["id"]))
            return self._json(200, {"ok": True})
        return self._json(404, {"ok": False})

    # -- auth --
    def _register(self):
        body = self._body_json()
        email = str(body.get("email", "")).strip().lower()
        pw = str(body.get("password", ""))
        if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email):
            return self._json(400, {"ok": False, "error": "bad_email"})
        if len(pw) < 8:
            return self._json(400, {"ok": False, "error": "password_too_short"})
        salt = secrets.token_bytes(16)
        try:
            with DB_LOCK, db() as con:
                con.execute("INSERT INTO users(email,salt,hash,created,api_token) VALUES(?,?,?,?,?)",
                            (email, salt, hash_pw(pw, salt), time.time(), secrets.token_hex(24)))
                uid = con.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()["id"]
        except sqlite3.IntegrityError:
            return self._json(409, {"ok": False, "error": "email_taken"})
        return self._issue_session(uid, email, False)

    def _login(self):
        body = self._body_json()
        email = str(body.get("email", "")).strip().lower()
        with DB_LOCK, db() as con:
            row = con.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        if not row or not hmac.compare_digest(hash_pw(str(body.get("password", "")), row["salt"]), row["hash"]):
            return self._json(401, {"ok": False, "error": "bad_credentials"})
        return self._issue_session(row["id"], row["email"], bool(row["pro"]))

    def _issue_session(self, uid, email, pro):
        tok = secrets.token_hex(32)
        with DB_LOCK, db() as con:
            con.execute("INSERT INTO sessions VALUES(?,?,?)",
                        (tok, uid, time.time() + SESSION_DAYS * 86400))
        self._send(200, json.dumps({"ok": True, "user": {"email": email, "pro": pro}}).encode(),
                   "application/json; charset=utf-8",
                   {"Set-Cookie": f"pb_session={tok}; Path=/; HttpOnly; Max-Age={SESSION_DAYS*86400}; SameSite=Lax"})

    def _logout(self):
        tok = self._cookies().get("pb_session")
        if tok:
            with DB_LOCK, db() as con:
                con.execute("DELETE FROM sessions WHERE token=?", (tok,))
        self._send(200, b'{"ok": true}', "application/json",
                   {"Set-Cookie": "pb_session=; Path=/; Max-Age=0"})

    # -- spools/slots --
    def _spool_create(self):
        u = self._user()
        if not u:
            return self._json(401, {"ok": False, "error": "login_required"})
        body = self._body_json()
        colour = str(body.get("colour", "#FFFFFF"))
        if not re.match(r"^#[0-9a-fA-F]{6}$", colour):
            return self._json(400, {"ok": False, "error": "bad_colour"})
        with DB_LOCK, db() as con:
            cur = con.execute("INSERT INTO spools(user_id,name,material,colour,grams) VALUES(?,?,?,?,?)",
                              (u["id"], str(body.get("name", ""))[:60],
                               str(body.get("material", "PLA"))[:20].upper(),
                               colour, float(body.get("grams") or 0)))
            sid = cur.lastrowid
        return self._json(200, {"ok": True, "id": sid})

    def _slot_set(self):
        u = self._user()
        if not u:
            return self._json(401, {"ok": False, "error": "login_required"})
        body = self._body_json()
        printer, slot = body.get("printer"), body.get("slot")
        if printer not in PRINTERS or not isinstance(slot, int):
            return self._json(400, {"ok": False, "error": "bad_slot"})
        spool_id = body.get("spool_id")
        with DB_LOCK, db() as con:
            if spool_id is not None:
                ok = con.execute("SELECT 1 FROM spools WHERE id=? AND user_id=?",
                                 (spool_id, u["id"])).fetchone()
                if not ok:
                    return self._json(400, {"ok": False, "error": "bad_spool"})
            con.execute("INSERT INTO slots(user_id,printer,slot,spool_id) VALUES(?,?,?,?) "
                        "ON CONFLICT(user_id,printer,slot) DO UPDATE SET spool_id=excluded.spool_id",
                        (u["id"], printer, slot, spool_id))
        return self._json(200, {"ok": True})

    def _user_spools_for(self, u, printer_id) -> list | None:
        with DB_LOCK, db() as con:
            rows = {r["slot"]: dict(r) for r in con.execute(
                "SELECT s.slot,sp.material,sp.colour FROM slots s JOIN spools sp ON sp.id=s.spool_id "
                "WHERE s.user_id=? AND s.printer=? AND s.spool_id IS NOT NULL", (u["id"], printer_id))}
        if not rows:
            return None
        n = PRINTERS[printer_id]["slots"]
        return [{"type": rows[i]["material"], "colour": rows[i]["colour"]} if i in rows else None
                for i in range(n)]

    # -- convert --
    def _preview_upload(self):
        """Preview of the uploaded SOURCE file: no conversion, no quota."""
        u = self._user()
        limit = FREE_UPLOAD
        if u and u["pro"] >= 2:
            limit = 2 * 1024 * 1024 * 1024
        elif u and u["pro"]:
            limit = PRO_UPLOAD
        _name, data = parse_upload(self, limit)
        if not data:
            return self._json(400, {"ok": False, "error": "no_file_or_too_big", "limit_bytes": limit})
        if not zipfile.is_zipfile(io.BytesIO(data)):
            return self._json(400, {"ok": False, "error": "not_a_3mf"})
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        try:
            plate = int((qs.get("plate") or ["0"])[0])
            up_tok = "up" + _tok(data)
            with LOCK:
                hit = PV_CACHE.get((up_tok, plate))
                if hit and time.time() - hit["ts"] <= TTL:
                    del PV_CACHE[(up_tok, plate)]
                    PV_CACHE[(up_tok, plate)] = hit
                    STORE[up_tok] = {"data": data, "name": _name, "ts": time.time()}
                    return self._json(200, {"ok": True, "preview_token": up_tok, **hit["pv"]})
            pv = parse_3mf_preview(data, binary=True, geometry_plates=[plate],
                                   file_blobs=_blobs_for(up_tok, data))
            with LOCK:
                STORE[up_tok] = {"data": data, "name": _name, "ts": time.time()}
                PV_CACHE[(up_tok, plate)] = {"ts": time.time(), "pv": pv}
        except Exception:
            return self._json(422, {"ok": False, "error": "preview_failed"})
        return self._json(200, {"ok": True, "preview_token": up_tok, **pv})

    def _convert(self, qs):
        u = self._user()
        printer_id = (qs.get("printer") or [""])[0]
        if printer_id not in PRINTERS:
            return self._json(400, {"ok": False, "error": "unknown_printer",
                                    "printers": sorted(PRINTERS)})
        limit = FREE_UPLOAD
        if u and u["pro"] >= 2:
            limit = 2 * 1024 * 1024 * 1024  # unlimited tier: 2GB safety cap
        elif u and u["pro"]:
            limit = PRO_UPLOAD
        filename, data = parse_upload(self, limit)
        if not data:
            return self._json(400, {"ok": False, "error": "no_file_or_too_big", "limit_bytes": limit})
        if not zipfile.is_zipfile(io.BytesIO(data)):
            return self._json(400, {"ok": False, "error": "not_a_3mf"})
        use_spools = (qs.get("use_spools") or ["0"])[0] == "1"
        spools = None
        if use_spools:
            if not u:
                return self._json(401, {"ok": False, "error": "login_required"})
            spools = self._user_spools_for(u, printer_id)
        allow_pauses = bool(u and u["pro"])
        try:
            out, report = convert_3mf(data, printer_id, spools=spools, allow_extra_pauses=allow_pauses)
        except ValueError as e:
            return self._json(400, {"ok": False, "error": str(e)})
        except Exception:
            return self._json(422, {"ok": False, "error": "convert_failed"})
        fkey = _tok(out)
        name = converted_name(filename, printer_id)
        if u:
            with open(os.path.join(RESULTS, fkey + ".3mf"), "wb") as f:
                f.write(out)
            thumb = extract_thumb(out, fkey)
            with DB_LOCK, db() as con:
                con.execute("INSERT INTO conversions(user_id,name,printer,source_format,created,"
                            "size,thumb,notices,fkey) VALUES(?,?,?,?,?,?,?,?,?)",
                            (u["id"], name, printer_id, report["source_format"], time.time(),
                             len(out), thumb, json.dumps(report["notices"], ensure_ascii=False), fkey))
        else:
            with LOCK:
                STORE[fkey] = {"data": out, "name": name, "ts": time.time()}
        return self._json(200, {"ok": True, "token": fkey, "download": "/api/download/" + fkey,
                                "preset": "/api/preset/" + fkey if u else None,
                                "filename": name, "source_format": report["source_format"],
                                "printer": report["printer"], "notices": report["notices"],
                                "size_bytes": len(out)})


def main():
    init_db()
    port = 8099
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    if "--make-pro" in sys.argv:
        email = sys.argv[sys.argv.index("--make-pro") + 1].lower()
        with DB_LOCK, db() as con:
            con.execute("UPDATE users SET pro=1 WHERE email=?", (email,))
        print(f"pro: {email}")
        return
    if "--unlimited" in sys.argv:
        email = sys.argv[sys.argv.index("--unlimited") + 1].lower()
        with DB_LOCK, db() as con:
            con.execute("UPDATE users SET pro=2 WHERE email=?", (email,))
        print(f"unlimited: {email}")
        return
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"PrintBridge on http://127.0.0.1:{port}/  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
