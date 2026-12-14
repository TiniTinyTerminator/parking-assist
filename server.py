#!/usr/bin/env python3
"""Parking lanes - small self-hosted server.

Run:      python3 server.py            (then open the address it prints)
Options:  python3 server.py --port 8080 --host 0.0.0.0
Users:    the first visit asks you to create the first (admin) account.
          You can also add one from the command line:
          python3 server.py adduser USERNAME --name "Full Name" [--admin]

Needs only Python 3.8+ (standard library). Data is kept in parking.db next to this file.
"""
import argparse
import csv
import getpass
import hashlib
import hmac
import io
import json
import logging
import mimetypes
import os
import secrets
import socket
import sqlite3
import sys
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
STATIC = os.path.join(HERE, "static")
DB_PATH = os.environ.get("PARKING_DB", os.path.join(HERE, "parking.db"))
SESSION_DAYS = 30
COOKIE = "parking_sid"

DEFAULT_LAYOUT = [
    {"id": "z1", "name": "1", "points": [[155, 314], [578, 352], [573, 427], [134, 388]]},
    {"id": "z2", "name": "2", "points": [[134, 388], [573, 427], [567, 502], [114, 462]]},
    {"id": "z3", "name": "3", "points": [[104, 500], [565, 541], [559, 616], [84, 574]]},
    {"id": "z4", "name": "4", "points": [[84, 574], [559, 616], [554, 691], [64, 647]]},
    {"id": "z5", "name": "5", "points": [[64, 647], [554, 691], [548, 766], [271, 741], [262, 712], [215, 709], [45, 700]]},
    {"id": "z6", "name": "6", "points": [[271, 741], [548, 766], [543, 841], [294, 819]]},
    {"id": "z7", "name": "7", "points": [[294, 819], [543, 841], [538, 916], [468, 910], [446, 1205]], "label": [450, 872]},
    {"id": "z8", "name": "8", "points": [[468, 910], [538, 916], [505, 1375], [462, 1375], [446, 1205]]},
    {"id": "z9", "name": "9", "points": [[215, 709], [262, 712], [271, 741], [294, 819], [446, 1205], [462, 1375], [440, 1375]]},
]

# ---------------------------------------------------------------- logging

log = logging.getLogger("parking")


def setup_logging():
    level = getattr(logging, os.environ.get("LOG_LEVEL", "INFO").upper(), logging.INFO)
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S"))
    root = logging.getLogger()
    root.handlers[:] = [h]
    root.setLevel(level)


# ---------------------------------------------------------------- database

db_lock = threading.Lock()
changed = threading.Condition()
version = 0


def connect():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(
        """
        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY, username TEXT UNIQUE COLLATE NOCASE NOT NULL,
            name TEXT NOT NULL, pw TEXT NOT NULL, admin INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
            token TEXT PRIMARY KEY, user_id INTEGER NOT NULL, created REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS lanes(
            id TEXT PRIMARY KEY, free INTEGER, full INTEGER NOT NULL DEFAULT 0,
            open INTEGER NOT NULL DEFAULT 0, at REAL, by TEXT);
        CREATE TABLE IF NOT EXISTS log(
            id INTEGER PRIMARY KEY AUTOINCREMENT, t REAL NOT NULL, lane TEXT,
            action TEXT NOT NULL, free INTEGER, user TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )
    con.commit()
    return con


con = None


def now_ms():
    return int(time.time() * 1000)


def bump():
    global version
    with changed:
        version += 1
        changed.notify_all()


def hash_pw(pw, salt=None, iters=200_000):
    salt = salt or secrets.token_hex(16)
    h = hashlib.pbkdf2_hmac("sha256", pw.encode(), bytes.fromhex(salt), iters).hex()
    return f"pbkdf2${iters}${salt}${h}"


def check_pw(pw, stored):
    try:
        _, iters, salt, h = stored.split("$")
        return hmac.compare_digest(hash_pw(pw, salt, int(iters)).split("$")[3], h)
    except Exception:
        return False


def get_layout():
    row = con.execute("SELECT value FROM settings WHERE key='layout'").fetchone()
    if row:
        try:
            z = json.loads(row["value"])
            if isinstance(z, list) and z:
                return z
        except ValueError:
            pass
    return DEFAULT_LAYOUT


def user_count():
    return con.execute("SELECT COUNT(*) FROM users").fetchone()[0]


def add_user(username, name, pw, admin):
    con.execute(
        "INSERT INTO users(username,name,pw,admin,created) VALUES(?,?,?,?,?)",
        (username.strip(), name.strip() or username.strip(), hash_pw(pw), 1 if admin else 0, now_ms()),
    )
    con.commit()


def lane_dict(r):
    return {"free": r["free"], "full": bool(r["full"]), "open": bool(r["open"]), "at": r["at"], "by": r["by"]}


def log_rows(limit=60, before=None):
    if before:
        rows = con.execute("SELECT * FROM log WHERE id<? ORDER BY id DESC LIMIT ?", (before, limit)).fetchall()
    else:
        rows = con.execute("SELECT * FROM log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def state_for(user):
    with db_lock:
        lanes = {r["id"]: lane_dict(r) for r in con.execute("SELECT * FROM lanes")}
        return {
            "me": {"id": user["id"], "username": user["username"], "name": user["name"], "admin": bool(user["admin"])},
            "lanes": lanes,
            "layout": get_layout(),
            "log": log_rows(60),
        }


def write_log(lane, action, free, user):
    con.execute("INSERT INTO log(t,lane,action,free,user) VALUES(?,?,?,?,?)", (now_ms(), lane, action, free, user["name"]))


def lane_op(user, lane, op, delta):
    ids = {z["id"] for z in get_layout()}
    if lane not in ids:
        raise ApiError(400, "Unknown lane")
    r = con.execute("SELECT * FROM lanes WHERE id=?", (lane,)).fetchone()
    free, full = (r["free"], bool(r["full"])) if r else (None, False)
    if op == "full":
        new_free, new_full, action = 0, True, "full"
    elif op == "add":
        try:
            delta = int(delta)
        except (TypeError, ValueError):
            raise ApiError(400, "Bad number")
        if delta == 0 or abs(delta) > 999:
            raise ApiError(400, "Bad number")
        has_count = (not full) and free is not None
        if delta < 0 and not has_count:
            raise ApiError(409, "This lane has no free spots counted")
        base = free if has_count else 0
        v = max(0, min(9999, base + delta))
        if v == 0:
            new_free, new_full, action = 0, True, f"{delta:+d}, full"
        else:
            new_free, new_full = v, False
            action = f"reopened {delta:+d}" if full else f"{delta:+d}"
    else:
        raise ApiError(400, "Unknown action")
    con.execute(
        "INSERT INTO lanes(id,free,full,open,at,by) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(id) DO UPDATE SET free=excluded.free, full=excluded.full, open=excluded.open, at=excluded.at, by=excluded.by",
        (lane, new_free, 1 if new_full else 0, 0 if new_full else 1, now_ms(), user["name"]),
    )
    write_log(lane, action, None if new_full else new_free, user)
    con.commit()
    name = next((z["name"] for z in get_layout() if z["id"] == lane), lane)
    log.info("lane %s: %s%s (by %s)", name, action, "" if new_full else f" -> {new_free} free", user["name"])


def new_day(user):
    t = now_ms()
    for z in get_layout():
        con.execute(
            "INSERT INTO lanes(id,free,full,open,at,by) VALUES(?,NULL,0,1,?,?) "
            "ON CONFLICT(id) DO UPDATE SET free=NULL, full=0, open=1, at=excluded.at, by=excluded.by",
            (z["id"], t, user["name"]),
        )
    write_log(None, "new day, all lanes open", None, user)
    con.commit()
    log.info("new day started, all lanes open (by %s)", user["name"])


class ApiError(Exception):
    def __init__(self, status, msg, extra=None):
        super().__init__(msg)
        self.status, self.msg, self.extra = status, msg, extra or {}


# ---------------------------------------------------------------- http

class Handler(BaseHTTPRequestHandler):
    server_version = "ParkingLanes/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        msg = fmt % args
        if "/api/events" in msg:
            return
        log.debug("%s %s", self.address_string(), msg)

    def log_request(self, code="-", size="-"):
        try:
            code = int(code)
        except (TypeError, ValueError):
            code = 0
        line = getattr(self, "requestline", "")
        if "/api/events" in line:
            return
        lvl = logging.WARNING if code >= 500 else logging.INFO if line.split(" ")[0:1] == ["POST"] or code >= 400 else logging.DEBUG
        log.log(lvl, "%s \"%s\" %s", self.address_string(), line, code)

    def log_error(self, fmt, *args):
        log.warning("%s %s", self.address_string(), fmt % args)

    # helpers
    def send_json(self, status, obj, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        if "application/json" not in (self.headers.get("Content-Type") or ""):
            raise ApiError(415, "Send JSON")
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200_000:
            raise ApiError(413, "Too large")
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except ValueError:
            raise ApiError(400, "Bad JSON")

    def token(self):
        c = cookies.SimpleCookie()
        try:
            c.load(self.headers.get("Cookie") or "")
        except cookies.CookieError:
            return None
        m = c.get(COOKIE)
        return m.value if m else None

    def current_user(self):
        tok = self.token()
        if not tok:
            return None
        with db_lock:
            row = con.execute(
                "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token=? AND s.created>?",
                (tok, now_ms() - SESSION_DAYS * 86400_000),
            ).fetchone()
        return row

    def need_user(self, admin=False):
        u = self.current_user()
        if not u:
            with db_lock:
                setup = user_count() == 0
            raise ApiError(401, "Please sign in", {"setup": setup})
        if admin and not u["admin"]:
            raise ApiError(403, "Only an admin can do that")
        return u

    def session_cookie(self, tok, max_age):
        return f"{COOKIE}={tok}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"

    # routing
    def do_GET(self):
        path = urlparse(self.path).path
        try:
            if path == "/api/state":
                return self.send_json(200, state_for(self.need_user()))
            if path == "/api/me":
                u = self.need_user()
                return self.send_json(200, {"name": u["name"], "admin": bool(u["admin"])})
            if path == "/api/events":
                return self.events(self.need_user())
            if path == "/api/log":
                self.need_user()
                q = parse_qs(urlparse(self.path).query)
                limit = max(1, min(1000, int(q.get("limit", ["200"])[0])))
                before = int(q["before"][0]) if "before" in q else None
                with db_lock:
                    return self.send_json(200, {"log": log_rows(limit, before)})
            if path == "/api/log.csv":
                return self.log_csv(self.need_user())
            if path == "/api/users":
                self.need_user(admin=True)
                with db_lock:
                    rows = con.execute("SELECT id,username,name,admin,created FROM users ORDER BY id").fetchall()
                return self.send_json(200, {"users": [dict(r) for r in rows]})
            if path.startswith("/api/"):
                raise ApiError(404, "Not found")
            return self.static(path)
        except ApiError as e:
            self.send_json(e.status, {"error": e.msg, **e.extra})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("error handling %s %s", self.command, self.path)
            try:
                self.send_json(500, {"error": "Server error, see the server log"})
            except Exception:
                pass

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            body = self.read_json()
            if path == "/api/setup":
                with db_lock:
                    if user_count() > 0:
                        raise ApiError(409, "Setup is already done")
                    self.validate_new_user(body)
                    add_user(body["username"], body.get("name", ""), body["password"], True)
                log.info("first admin account created: %s", body["username"])
                return self.login(body)
            if path == "/api/login":
                return self.login(body)
            if path == "/api/logout":
                tok = self.token()
                if tok:
                    with db_lock:
                        con.execute("DELETE FROM sessions WHERE token=?", (tok,))
                        con.commit()
                log.info("signed out")
                return self.send_json(200, {"ok": True}, {"Set-Cookie": self.session_cookie("", 0)})
            if path == "/api/lane":
                u = self.need_user()
                with db_lock:
                    lane_op(u, body.get("lane"), body.get("op"), body.get("delta"))
                bump()
                return self.send_json(200, state_for(u))
            if path == "/api/newday":
                u = self.need_user(admin=True)
                with db_lock:
                    new_day(u)
                bump()
                return self.send_json(200, state_for(u))
            if path == "/api/layout":
                u = self.need_user(admin=True)
                z = body.get("zones")
                if not isinstance(z, list) or not z or len(json.dumps(z)) > 100_000:
                    raise ApiError(400, "Bad layout")
                for item in z:
                    if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not isinstance(item.get("points"), list):
                        raise ApiError(400, "Bad layout")
                with db_lock:
                    con.execute("INSERT INTO settings(key,value) VALUES('layout',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(z),))
                    write_log(None, "lane layout changed", None, u)
                    con.commit()
                log.info("lane layout changed (by %s)", u["name"])
                bump()
                return self.send_json(200, state_for(u))
            if path == "/api/users":
                self.need_user(admin=True)
                with db_lock:
                    self.validate_new_user(body)
                    try:
                        add_user(body["username"], body.get("name", ""), body["password"], bool(body.get("admin")))
                    except sqlite3.IntegrityError:
                        raise ApiError(409, "That username is taken")
                log.info("user added: %s%s", body["username"], " (admin)" if body.get("admin") else "")
                return self.send_json(200, {"ok": True})
            if path == "/api/users/delete":
                u = self.need_user(admin=True)
                uid = int(body.get("id") or 0)
                if uid == u["id"]:
                    raise ApiError(400, "You can't remove yourself")
                with db_lock:
                    gone = con.execute("SELECT username FROM users WHERE id=?", (uid,)).fetchone()
                    con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
                    con.execute("DELETE FROM users WHERE id=?", (uid,))
                    con.commit()
                log.info("user removed: %s (by %s)", gone["username"] if gone else uid, u["name"])
                return self.send_json(200, {"ok": True})
            if path == "/api/password":
                u = self.need_user()
                if not check_pw(str(body.get("old", "")), u["pw"]):
                    raise ApiError(403, "Current password is wrong")
                new = str(body.get("new", ""))
                if len(new) < 6:
                    raise ApiError(400, "Use at least 6 characters")
                with db_lock:
                    con.execute("UPDATE users SET pw=? WHERE id=?", (hash_pw(new), u["id"]))
                    con.commit()
                log.info("password changed: %s", u["username"])
                return self.send_json(200, {"ok": True})
            raise ApiError(404, "Not found")
        except ApiError as e:
            self.send_json(e.status, {"error": e.msg, **e.extra})
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            log.exception("error handling %s %s", self.command, self.path)
            try:
                self.send_json(500, {"error": "Server error, see the server log"})
            except Exception:
                pass

    def validate_new_user(self, body):
        un = str(body.get("username", "")).strip()
        if not (2 <= len(un) <= 32) or any(c.isspace() for c in un):
            raise ApiError(400, "Username: 2 to 32 characters, no spaces")
        if len(str(body.get("password", ""))) < 6:
            raise ApiError(400, "Password: at least 6 characters")
        if len(str(body.get("name", ""))) > 40:
            raise ApiError(400, "Name is too long")

    def login(self, body):
        un, pw = str(body.get("username", "")).strip(), str(body.get("password", ""))
        with db_lock:
            u = con.execute("SELECT * FROM users WHERE username=?", (un,)).fetchone()
        if not u or not check_pw(pw, u["pw"]):
            log.warning("failed sign-in for %r from %s", un, self.address_string())
            time.sleep(0.8)
            raise ApiError(401, "Wrong username or password", {"setup": False})
        tok = secrets.token_urlsafe(32)
        with db_lock:
            con.execute("INSERT INTO sessions(token,user_id,created) VALUES(?,?,?)", (tok, u["id"], now_ms()))
            con.commit()
        log.info("signed in: %s from %s", u["username"], self.address_string())
        self.send_json(200, state_for(u), {"Set-Cookie": self.session_cookie(tok, SESSION_DAYS * 86400)})

    def events(self, user):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        last = -1
        tok = self.token()
        log.info("live connection opened: %s from %s", user["username"], self.address_string())
        while True:
            with changed:
                if version == last:
                    changed.wait(timeout=20)
                v = version
            try:
                if v != last:
                    with db_lock:
                        ok = con.execute("SELECT 1 FROM sessions WHERE token=?", (tok,)).fetchone()
                    if not ok:
                        self.wfile.write(b"event: signedout\ndata: {}\n\n")
                        self.wfile.flush()
                        return
                    data = json.dumps(state_for(user))
                    self.wfile.write(f"event: state\ndata: {data}\n\n".encode())
                    last = v
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                log.info("live connection closed: %s", user["username"])
                return

    def log_csv(self, user):
        with db_lock:
            rows = con.execute("SELECT * FROM log ORDER BY id").fetchall()
            names = {z["id"]: z["name"] for z in get_layout()}
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(["time", "lane", "action", "free spots after", "by"])
        for r in rows:
            w.writerow([
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["t"] / 1000)),
                names.get(r["lane"], r["lane"] or "all"), r["action"],
                "" if r["free"] is None else r["free"], r["user"] or "",
            ])
        body = out.getvalue().encode("utf-8-sig")
        self.send_response(200)
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Content-Disposition", 'attachment; filename="parking-log.csv"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def static(self, path):
        rel = "index.html" if path in ("", "/") else path.lstrip("/")
        full = os.path.realpath(os.path.join(STATIC, rel))
        if not full.startswith(os.path.realpath(STATIC) + os.sep) or not os.path.isfile(full):
            raise ApiError(404, "Not found")
        ctype = mimetypes.guess_type(full)[0] or "application/octet-stream"
        if full.endswith(".webmanifest"):
            ctype = "application/manifest+json"
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)


def drop_privileges():
    """When started as root with PUID set (Docker), give the data folder to that user and run as it."""
    if os.name != "posix" or os.getuid() != 0:
        return
    try:
        uid = int(os.environ.get("PUID", "0") or 0)
        gid = int(os.environ.get("PGID", str(uid)) or 0)
    except ValueError:
        sys.exit("PUID and PGID must be numbers")
    if uid == 0:
        return
    folder = os.path.dirname(DB_PATH) or "."
    os.makedirs(folder, exist_ok=True)
    base = os.path.basename(DB_PATH)
    for p in [folder] + [os.path.join(folder, f) for f in os.listdir(folder) if f.startswith(base)]:
        try:
            os.chown(p, uid, gid)
        except OSError as e:
            log.warning("could not change the owner of %s: %s", p, e)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    log.info("running as user %s:%s", uid, gid)


def lan_addresses():
    ips = set()
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    return sorted(ip for ip in ips if not ip.startswith("127."))


def main():
    global con
    ap = argparse.ArgumentParser(description="Parking lanes server")
    sub = ap.add_subparsers(dest="cmd")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8080)
    au = sub.add_parser("adduser", help="add a user")
    au.add_argument("username")
    au.add_argument("--name", default="")
    au.add_argument("--admin", action="store_true")
    args = ap.parse_args()
    setup_logging()
    drop_privileges()
    try:
        con = connect()
    except sqlite3.OperationalError as e:
        log.error("can't open the database at %s: %s", DB_PATH, e)
        sys.exit(
            f"Can't open the database at {DB_PATH}: {e}\n"
            "The folder must be writable by the user the server runs as "
            f"(uid {os.getuid()}). On TrueNAS: give the dataset to the 'apps' user (568), "
            "or set PUID/PGID to the dataset's owner."
        )

    if args.cmd == "adduser":
        pw = getpass.getpass("Password for %s: " % args.username)
        if len(pw) < 6:
            sys.exit("Password: at least 6 characters")
        try:
            add_user(args.username, args.name, pw, args.admin)
        except sqlite3.IntegrityError:
            sys.exit("That username is taken")
        print("Added", args.username, "(admin)" if args.admin else "")
        return

    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    httpd.daemon_threads = True
    log.info("Parking lanes is running on port %s (database: %s)", args.port, DB_PATH)
    log.info("  on this computer: http://localhost:%s", args.port)
    for ip in lan_addresses():
        log.info("  on your network:  http://%s:%s", ip, args.port)
    if user_count() == 0:
        log.info("  first visit: create the first (admin) account in the browser")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        log.info("stopped")


if __name__ == "__main__":
    main()
