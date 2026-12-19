"""Santa Photos — a tiny self-hosted photo gallery for handing out event pictures.

Folders of photos live in PHOTOS_DIR (one folder per family/group). Visitors can browse
every folder, open photos full screen, and download one photo, one folder (zip) or
everything (zip). /admin (password protected) uploads photos straight from a browser.

Only the Python standard library plus Pillow is used.
"""
from __future__ import annotations

import hashlib
import hmac
import html
import io
import ipaddress
import secrets
import sqlite3
import json
import os
import re
import shutil
import threading
import time
import zipfile
from base64 import b64decode
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from PIL import Image, ImageOps

# ---------------------------------------------------------------- settings
DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
PHOTOS_DIR = Path(os.environ.get("PHOTOS_DIR", DATA_DIR / "photos"))
CACHE_DIR = Path(os.environ.get("CACHE_DIR", DATA_DIR / "cache"))
PORT = int(os.environ.get("PORT", "8080"))
ACCESS_CODE = os.environ.get("ACCESS_CODE", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
SITE_TITLE = os.environ.get("SITE_TITLE", "Breakfast with Santa")
SITE_SUBTITLE = os.environ.get("SITE_SUBTITLE", "Your photos from the craft show")
FOLDER_LABEL = os.environ.get("FOLDER_LABEL", "Group")
ZIP_NAME = os.environ.get("ZIP_NAME", "Breakfast-with-Santa-Photos")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "300"))

STATIC_DIR = Path(__file__).parent / "static"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".tif", ".tiff", ".bmp"}
NAME_RE = re.compile(r"^[^/\\\x00-\x1f<>:\"|?*]{1,200}$")
SIZES = {"thumb": 560, "view": 2200}
Image.MAX_IMAGE_PIXELS = 250_000_000

PHOTOS_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

_render_slots = threading.BoundedSemaphore(2)  # big PNGs use lots of memory; limit parallel resizes
_key_locks: dict[str, threading.Lock] = {}
_key_locks_guard = threading.Lock()


# ---------------------------------------------------------------- helpers
def esc(s) -> str:
    return html.escape(str(s), quote=True)


def safe_name(name: str) -> bool:
    return bool(NAME_RE.match(name)) and not name.startswith(".") and name not in ("..",) and name.strip() == name


def nat_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def list_folders() -> list[dict]:
    out = []
    if not PHOTOS_DIR.exists():
        return out
    for d in sorted((p for p in PHOTOS_DIR.iterdir() if p.is_dir() and safe_name(p.name)), key=lambda p: nat_key(p.name)):
        photos = list_photos(d.name)
        if photos:
            out.append({"name": d.name, "count": len(photos), "cover": photos[0]["name"],
                        "bytes": sum(p["bytes"] for p in photos)})
    return out


def list_photos(folder: str) -> list[dict]:
    d = folder_path(folder)
    if not d or not d.is_dir():
        return []
    items = []
    for f in d.iterdir():
        if f.is_file() and f.suffix.lower() in IMAGE_EXTS and safe_name(f.name):
            st = f.stat()
            items.append({"name": f.name, "bytes": st.st_size, "mtime": int(st.st_mtime)})
    items.sort(key=lambda x: nat_key(x["name"]))
    return items


def folder_path(folder: str) -> Path | None:
    if not safe_name(folder):
        return None
    p = (PHOTOS_DIR / folder).resolve()
    if p.parent != PHOTOS_DIR.resolve():
        return None
    return p


def photo_path(folder: str, name: str) -> Path | None:
    d = folder_path(folder)
    if not d or not safe_name(name) or Path(name).suffix.lower() not in IMAGE_EXTS:
        return None
    p = (d / name).resolve()
    if p.parent != d or not p.is_file():
        return None
    return p


def human_size(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"


def rendition(src: Path, kind: str) -> Path:
    """Return a cached JPEG of the photo at the requested size, creating it if needed."""
    st = src.stat()
    key = hashlib.sha1(f"{src}|{st.st_size}|{int(st.st_mtime)}|{kind}".encode()).hexdigest()
    out = CACHE_DIR / kind / key[:2] / f"{key}.jpg"
    if out.exists():
        return out
    with _key_locks_guard:
        lock = _key_locks.setdefault(key, threading.Lock())
    with lock:
        if out.exists():
            return out
        with _render_slots:
            out.parent.mkdir(parents=True, exist_ok=True)
            size = SIZES[kind]
            with Image.open(src) as im:
                if im.format == "JPEG":
                    im.draft("RGB", (size, size))
                im = ImageOps.exif_transpose(im)
                if im.mode in ("RGBA", "LA", "P"):
                    im = im.convert("RGBA")
                    bg = Image.new("RGB", im.size, (255, 255, 255))
                    bg.paste(im, mask=im.split()[-1])
                    im = bg
                elif im.mode != "RGB":
                    im = im.convert("RGB")
                im.thumbnail((size, size), Image.LANCZOS)
                tmp = out.with_suffix(".tmp")
                im.save(tmp, "JPEG", quality=84 if kind == "view" else 80, optimize=False, progressive=True)
                os.replace(tmp, out)
    with _key_locks_guard:
        _key_locks.pop(key, None)
    return out


def prewarm():
    """Make thumbnails in the background so the first visitors get a fast page."""
    def run():
        for f in list_folders():
            for p in list_photos(f["name"]):
                src = photo_path(f["name"], p["name"])
                if not src:
                    continue
                for kind in ("thumb", "view"):
                    try:
                        rendition(src, kind)
                    except Exception as e:  # noqa: BLE001
                        print(f"[prewarm] {f['name']}/{p['name']}: {e}", flush=True)
    threading.Thread(target=run, daemon=True).start()


def access_token() -> str:
    return hmac.new(ACCESS_CODE.encode(), b"santa-photos-access", hashlib.sha256).hexdigest()[:32]


# ---------------------------------------------------------------- visit counter
STATS_DB = DATA_DIR / "stats.db"
_db_lock = threading.Lock()
_db = sqlite3.connect(STATS_DB, check_same_thread=False)
_db.execute("""CREATE TABLE IF NOT EXISTS events (
    ts INTEGER NOT NULL, kind TEXT NOT NULL, grp TEXT, item TEXT,
    visitor TEXT, device TEXT, home INTEGER NOT NULL DEFAULT 0)""")
_db.execute("CREATE INDEX IF NOT EXISTS events_ts ON events(ts)")
_db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
_db.commit()
_row = _db.execute("SELECT v FROM meta WHERE k='salt'").fetchone()
if _row:
    VISITOR_SALT = _row[0]
else:
    VISITOR_SALT = secrets.token_hex(16)
    _db.execute("INSERT INTO meta VALUES ('salt', ?)", (VISITOR_SALT,))
    _db.commit()


def device_of(ua: str) -> str:
    ua = ua or ""
    for needle, name in (("iPad", "iPad"), ("iPhone", "iPhone"), ("Android", "Android"), ("Windows", "Windows"),
                         ("Macintosh", "Mac"), ("CrOS", "Chromebook"), ("Linux", "Linux")):
        if needle in ua:
            return name
    return "Other"


def is_private(ip: str) -> bool:
    try:
        a = ipaddress.ip_address(ip)
        return a.is_private or a.is_loopback or a.is_link_local
    except ValueError:
        return False


def record_event(ip: str, ua: str, kind: str, grp: str | None = None, item: str | None = None):
    """Store one visit event. Visitors are a salted hash of their address, never the address itself."""
    if re.search(r"bot|crawl|spider|slurp|preview|facebookexternalhit|curl|wget|python-", ua or "", re.I):
        return
    visitor = hashlib.sha256(f"{VISITOR_SALT}|{ip}|{device_of(ua)}".encode()).hexdigest()[:10]
    try:
        with _db_lock:
            _db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                        (int(time.time()), kind, grp, item, visitor, device_of(ua), 1 if is_private(ip) else 0))
            _db.commit()
    except Exception as e:  # noqa: BLE001
        print(f"[stats] {e}", flush=True)


def stats_json() -> bytes:
    with _db_lock:
        rows = _db.execute("SELECT ts, kind, grp, item, visitor, device, home FROM events ORDER BY ts DESC LIMIT 20000").fetchall()
    keys = ("ts", "kind", "grp", "item", "visitor", "device", "home")
    return json.dumps({"events": [dict(zip(keys, r)) for r in rows], "label": FOLDER_LABEL}).encode()


# ---------------------------------------------------------------- HTML
def page(title: str, body: str, *, extra_head: str = "", body_class: str = "") -> bytes:
    return f"""<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="robots" content="noindex,nofollow"><title>{esc(title)}</title>
<link rel="icon" href="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'><text y='.9em' font-size='90'>🎅</text></svg>">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Fraunces:opsz,wght@9..144,600;9..144,800&family=Nunito+Sans:wght@400;600;700&display=swap" rel="stylesheet">
<link rel="stylesheet" href="/static/style.css?v=3">{extra_head}
</head><body class="{body_class}">{body}</body></html>""".encode()


def header(sub: str = "", back: bool = False) -> str:
    back_link = '<a class="back" href="/">← All photos</a>' if back else ""
    return f"""<header class="hero"><div class="snow" aria-hidden="true"></div>
<div class="wrap">{back_link}<p class="eyebrow">✦ {esc(SITE_SUBTITLE)} ✦</p>
<h1>{esc(SITE_TITLE)}</h1>{sub}</div></header>"""


def footer() -> str:
    return """<footer class="foot"><div class="wrap">Tap a photo to see it full size. On a phone, use <b>Save</b> to put it in your photos.
<br>Merry Christmas! 🎄</div></footer>"""


def home_html() -> bytes:
    folders = list_folders()
    total = sum(f["count"] for f in folders)
    cards = []
    for f in folders:
        n = f["name"]
        cards.append(f"""<a class="card" href="/f/{quote(n)}">
<div class="cover"><img loading="lazy" src="/thumb/{quote(n)}/{quote(f['cover'])}" alt=""></div>
<div class="meta"><span class="num">{esc(FOLDER_LABEL)} {esc(n)}</span><span class="count">{f['count']} photo{'s' if f['count'] != 1 else ''}</span></div></a>""")
    if not folders:
        grid = '<p class="empty">No photos yet — check back soon!</p>'
    else:
        grid = f'<div class="grid folders">{"".join(cards)}</div>'
    jump = ""
    if len(folders) > 1:
        opts = "".join(f'<option value="{esc(f["name"])}">{esc(FOLDER_LABEL)} {esc(f["name"])}</option>' for f in folders)
        jump = f"""<form class="jump" onsubmit="location='/f/'+encodeURIComponent(this.f.value);return false">
<label>Jump to <select name="f">{opts}</select></label><button class="btn ghost">Go</button></form>"""
    sub = f"""<p class="lede">{total} photos in {len(folders)} groups. Look through the groups to find your family, then download your photos one at a time or as a set.</p>
<div class="actions">{jump}</div>""" if folders else ""
    body = header(sub) + f'<main class="wrap">{grid}</main>' + footer()
    return page(SITE_TITLE, body)


def folder_html(folder: str) -> bytes | None:
    photos = list_photos(folder)
    if not photos:
        return None
    total = sum(p["bytes"] for p in photos)
    f = quote(folder)
    tiles = []
    for i, p in enumerate(photos):
        n = quote(p["name"])
        tiles.append(f"""<figure class="tile" data-i="{i}"><a href="/view/{f}/{n}" data-orig="/orig/{f}/{n}" data-name="{esc(p['name'])}">
<img loading="lazy" src="/thumb/{f}/{n}" alt="Photo {i + 1}"></a>
<figcaption><a class="dl" href="/orig/{f}/{n}" download>⬇ Download</a></figcaption></figure>""")
    folders = [x["name"] for x in list_folders()]
    idx = folders.index(folder) if folder in folders else -1
    nav = '<nav class="pager">'
    if idx > 0:
        nav += f'<a href="/f/{quote(folders[idx - 1])}">← {esc(FOLDER_LABEL)} {esc(folders[idx - 1])}</a>'
    nav += "<span></span>"
    if 0 <= idx < len(folders) - 1:
        nav += f'<a href="/f/{quote(folders[idx + 1])}">{esc(FOLDER_LABEL)} {esc(folders[idx + 1])} →</a>'
    nav += "</nav>"
    sub = f"""<h2 class="fname">{esc(FOLDER_LABEL)} {esc(folder)}</h2>
<div class="actions"><a class="btn" href="/zip/{f}" download>⬇ Download these {len(photos)} photos <small>{human_size(total)} zip</small></a></div>"""
    lightbox = """<div id="lb" class="lb" hidden><button class="lb-x" aria-label="Close">✕</button>
<button class="lb-prev" aria-label="Previous">‹</button><img alt=""><button class="lb-next" aria-label="Next">›</button>
<div class="lb-bar"><span class="lb-count"></span><a class="btn small lb-dl" download>⬇ Download</a><button class="btn small lb-save" hidden>Save to phone</button></div></div>
<script src="/static/gallery.js?v=3" defer></script>"""
    body = header(sub, back=True) + f'<main class="wrap"><div class="grid photos">{"".join(tiles)}</div>{nav}</main>' + footer() + lightbox
    return page(f"{FOLDER_LABEL} {folder} · {SITE_TITLE}", body)


def gate_html(wrong: bool) -> bytes:
    msg = '<p class="err">That code didn\'t match. Check the email we sent you.</p>' if wrong else ""
    body = header() + f"""<main class="wrap narrow"><form class="gate" method="post" action="/unlock">
<p>Enter the access code from your email to see the photos.</p>{msg}
<input name="code" autocomplete="off" autocapitalize="off" autofocus placeholder="Access code" aria-label="Access code">
<button class="btn">See photos</button></form></main>""" + footer()
    return page(SITE_TITLE, body)


def admin_header(active: str) -> str:
    tabs = [("upload", "/admin", "Photos &amp; links"), ("visits", "/admin/visits", "Visits")]
    nav = "".join(f'<a class="tab{" on" if k == active else ""}" href="{h}">{t}</a>' for k, h, t in tabs)
    return f"""<header class="hero slim"><div class="wrap"><a class="back" href="/">← View site</a><h1>Photo admin</h1>
<nav class="tabs">{nav}</nav></div></header>"""


def visits_html() -> bytes:
    body = admin_header("visits") + """<main class="wrap admin visits">
<div class="toolbar"><label><input type="checkbox" id="inclHome"> Include visits from my home network</label>
<span class="updated" id="updated"></span></div>
<div class="kpis" id="kpis"></div>
<section class="panel"><h2>Last 14 days</h2><div class="days" id="days"></div></section>
<section class="panel"><h2>By group</h2><table class="stats" id="groups"></table></section>
<section class="panel"><h2>Recent activity</h2><table class="stats" id="recent"></table>
<p class="hint">Each visitor is a short code made from their internet address and device type, so you can tell people apart without storing who they are. People sharing one Wi-Fi network can show up as one visitor.</p></section>
</main><script src="/static/visits.js?v=1" defer></script>"""
    return page("Visits · Photo admin", body)


def admin_html(base_url: str) -> bytes:
    body = admin_header("upload") + f"""
<main class="wrap admin" data-code="{esc(ACCESS_CODE)}" data-label="{esc(FOLDER_LABEL)}">
<section class="panel"><h2>1 · Upload photos</h2>
<p>Drag your whole <b>100CANON</b> folder onto the box (or click it and pick the folder). Each numbered folder inside becomes one group.
Photos already uploaded are skipped, so it's safe to run again.</p>
<label id="drop" class="drop"><input id="pick" type="file" webkitdirectory directory multiple hidden>
<span>📁 Drop the folder here, or click to choose it</span></label>
<div id="prog" class="prog" hidden><div class="bar"><i></i></div><p class="ptext"></p></div>
<p class="hint">Uploading 1&nbsp;GB takes a few minutes on home Wi-Fi. Do this on your home network at <code>http://&lt;truenas-ip&gt;:13110/admin</code> — it's faster and avoids reverse-proxy upload limits.</p></section>
<section class="panel"><h2>2 · Links to send</h2>
<p><b>Send this one link to everyone.</b> It opens the whole site with every group<span class="ifcode"> (includes the access code, so people go straight in)</span>:</p>
<div class="linkrow"><input id="sitelink" readonly><button class="btn small copy" data-for="sitelink">Copy</button></div>
<p>Optional: a direct link to each group, if you ever want to send one to a single family.</p><table id="links"><tbody></tbody></table></section>
</main><script>window.BASE_URL={json.dumps(base_url)};</script><script src="/static/admin.js?v=3" defer></script>"""
    return page("Photo admin", body)


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "SantaPhotos/1.0"

    def log_message(self, fmt, *args):  # quieter logs: skip thumbnails/static
        if any(s in self.path for s in ("/thumb/", "/static/", "/view/", "/healthz")):
            return
        ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
        print(f"{ip} {self.command} {self.path.split('?')[0]} {args[1] if len(args) > 1 else ''}", flush=True)

    # ---------- responses
    def send(self, status: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def redirect(self, to: str, headers: dict | None = None):
        h = {"Location": to, "Cache-Control": "no-store"}
        h.update(headers or {})
        self.send(303, b"", headers=h)

    def not_found(self):
        self.send(404, page("Not found", header() + '<main class="wrap"><p class="empty">That page isn\'t here. <a href="/">See all photos</a></p></main>'))

    def send_file(self, path: Path, ctype: str, *, download_name: str | None = None, cache: str = "private, max-age=86400"):
        st = path.stat()
        etag = f'"{st.st_size:x}-{int(st.st_mtime):x}"'
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(st.st_size))
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        if download_name:
            self.send_header("Content-Disposition", f"attachment; filename=\"{download_name}\"; filename*=UTF-8''{quote(download_name)}")
        self.end_headers()
        if self.command == "HEAD":
            return
        with open(path, "rb") as fh:
            shutil.copyfileobj(fh, self.wfile, 1024 * 256)

    def client_ip(self) -> str:
        peer = self.client_address[0]
        fwd = self.headers.get("X-Forwarded-For", "")
        if fwd and is_private(peer):  # only trust the header when it comes from your own proxy
            return fwd.split(",")[0].strip()
        return peer

    def track(self, kind: str, grp: str | None = None, item: str | None = None):
        if self.command != "GET" or self.headers.get("If-None-Match"):
            return
        rng = self.headers.get("Range", "")
        if rng and not rng.startswith("bytes=0-"):
            return  # resumed/partial download: already counted
        record_event(self.client_ip(), self.headers.get("User-Agent", ""), kind, grp, item)

    # ---------- auth
    def cookies(self) -> dict:
        out = {}
        for part in self.headers.get("Cookie", "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k] = v
        return out

    def has_access(self) -> bool:
        if not ACCESS_CODE:
            return True
        return hmac.compare_digest(self.cookies().get("sp_access", ""), access_token())

    def access_cookie(self) -> str:
        c = f"sp_access={access_token()}; Path=/; Max-Age={60 * 60 * 24 * 120}; HttpOnly; SameSite=Lax"
        return c + ("; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else "")

    def is_admin(self) -> bool:
        if not ADMIN_PASSWORD:
            return False
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Basic "):
            return False
        try:
            _, _, pw = b64decode(auth[6:]).decode("utf-8", "replace").partition(":")
        except Exception:  # noqa: BLE001
            return False
        return hmac.compare_digest(pw.encode(), ADMIN_PASSWORD.encode())

    def require_admin(self) -> bool:
        if not ADMIN_PASSWORD:
            self.send(403, b"Admin is turned off. Set ADMIN_PASSWORD in the app's YAML.", "text/plain; charset=utf-8")
            return False
        if not self.is_admin():
            self.send(401, b"Sign in with any username and the ADMIN_PASSWORD from the app's YAML.", "text/plain; charset=utf-8",
                      {"WWW-Authenticate": 'Basic realm="Santa Photos admin", charset="UTF-8"'})
            return False
        return True

    # ---------- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            self.route_get()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def route_get(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        qs = parse_qs(url.query)

        if path == "/healthz":
            return self.send(200, b"ok", "text/plain")
        if path == "/robots.txt":
            return self.send(200, b"User-agent: *\nDisallow: /\n", "text/plain")
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            f = (STATIC_DIR / name).resolve()
            if f.parent != STATIC_DIR.resolve() or not f.is_file():
                return self.not_found()
            ctype = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}.get(f.suffix, "application/octet-stream")
            return self.send_file(f, ctype, cache="public, max-age=3600")

        if path.startswith("/admin"):
            return self.route_admin_get(path)

        # link with ?code=... → remember and drop it from the address bar
        if ACCESS_CODE and "code" in qs:
            if hmac.compare_digest(qs["code"][0].strip().lower().encode(), ACCESS_CODE.lower().encode()):
                return self.redirect(path or "/", {"Set-Cookie": self.access_cookie()})
            return self.send(200, gate_html(True))
        if not self.has_access():
            if path == "/" or path.startswith("/f/"):
                self.track("locked")
                return self.send(200, gate_html(False), headers={"Cache-Control": "no-store"})
            return self.send(403, b"Forbidden", "text/plain")

        if path == "/":
            self.track("home")
            return self.send(200, home_html(), headers={"Cache-Control": "no-store"})
        parts = [p for p in path.split("/") if p]
        if len(parts) == 2 and parts[0] == "f":
            body = folder_html(parts[1])
            if body:
                self.track("group", parts[1])
            return self.send(200, body, headers={"Cache-Control": "no-store"}) if body else self.not_found()
        if len(parts) == 3 and parts[0] in ("thumb", "view", "orig"):
            src = photo_path(parts[1], parts[2])
            if not src:
                return self.not_found()
            if parts[0] == "orig":
                ctype = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(src.suffix.lower(), "image/jpeg")
                dl = f"{FOLDER_LABEL}-{parts[1]}-{src.name}".replace(" ", "-")
                self.track("photo", parts[1], src.name)
                return self.send_file(src, ctype, download_name=dl)
            try:
                return self.send_file(rendition(src, parts[0]), "image/jpeg", cache="private, max-age=604800")
            except Exception as e:  # noqa: BLE001
                print(f"[render] {src}: {e}", flush=True)
                return self.send_file(src, "application/octet-stream")
        if len(parts) == 2 and parts[0] == "zip":
            return self.send_zip(parts[1])
        return self.not_found()

    def send_zip(self, which: str):
        # Only one group per zip; there is deliberately no "everything" download.
        if not list_photos(which):
            return self.not_found()
        folders = [which]
        name = f"{ZIP_NAME}-{FOLDER_LABEL}-{which}.zip".replace(" ", "-")
        files = []
        for fo in folders:
            for p in list_photos(fo):
                src = photo_path(fo, p["name"])
                if src:
                    arc = f"{FOLDER_LABEL}-{fo}/{p['name']}".replace(" ", "-")
                    files.append((src, arc))
        if not files:
            return self.not_found()
        self.track("zip", which)
        # Photos are already compressed, so they're stored as-is. That lets the exact zip size be
        # worked out ahead of time and sent as Content-Length (browsers then show real progress).
        size = zip_size(files)
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f"attachment; filename=\"{name}\"")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        if self.command == "HEAD":
            return
        write_zip(self.wfile, files)
        self.wfile.flush()

    def route_admin_get(self, path: str):
        if not self.require_admin():
            return
        if path in ("/admin", "/admin/"):
            proto = self.headers.get("X-Forwarded-Proto", "http")
            host = self.headers.get("X-Forwarded-Host") or self.headers.get("Host", f"localhost:{PORT}")
            return self.send(200, admin_html(PUBLIC_URL or f"{proto}://{host}"), headers={"Cache-Control": "no-store"})
        if path in ("/admin/visits", "/admin/visits/"):
            return self.send(200, visits_html(), headers={"Cache-Control": "no-store"})
        if path == "/admin/api/stats":
            return self.send(200, stats_json(), "application/json", {"Cache-Control": "no-store"})
        if path == "/admin/api/list":
            data = {f["name"]: {p["name"]: p["bytes"] for p in list_photos(f["name"])} for f in list_folders()}
            return self.send(200, json.dumps(data).encode(), "application/json", {"Cache-Control": "no-store"})
        return self.not_found()

    def do_POST(self):
        url = urlsplit(self.path)
        path = unquote(url.path)
        length = int(self.headers.get("Content-Length") or 0)
        if path == "/unlock":
            raw = self.rfile.read(min(length, 4096)).decode("utf-8", "replace")
            code = parse_qs(raw).get("code", [""])[0].strip()
            if ACCESS_CODE and hmac.compare_digest(code.lower().encode(), ACCESS_CODE.lower().encode()):
                return self.redirect("/", {"Set-Cookie": self.access_cookie()})
            time.sleep(1)
            return self.send(200, gate_html(True))
        if path == "/admin/api/delete":
            self.rfile.read(min(length, 4096))
            if not self.require_admin():
                return
            folder = parse_qs(url.query).get("folder", [""])[0]
            d = folder_path(folder)
            if d and d.is_dir():
                shutil.rmtree(d)
            return self.send(200, b'{"ok":true}', "application/json")
        self.rfile.read(min(length, 1 << 20))
        self.not_found()

    def do_PUT(self):
        url = urlsplit(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        if unquote(url.path) != "/admin/api/upload":
            self.close_connection = True
            return self.not_found()
        if not self.require_admin():
            self.close_connection = True
            return
        q = parse_qs(url.query)
        folder, name = q.get("folder", [""])[0], q.get("name", [""])[0]
        if not safe_name(folder) or not safe_name(name) or Path(name).suffix.lower() not in IMAGE_EXTS:
            self.close_connection = True
            return self.send(400, b'{"error":"bad name"}', "application/json")
        if length <= 0 or length > MAX_UPLOAD_MB * 1024 * 1024:
            self.close_connection = True
            return self.send(413, b'{"error":"too big"}', "application/json")
        d = PHOTOS_DIR / folder
        d.mkdir(parents=True, exist_ok=True)
        dest = d / name
        tmp = d / f".{name}.uploading"
        remaining = length
        with open(tmp, "wb") as fh:
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 1024 * 1024))
                if not chunk:
                    break
                fh.write(chunk)
                remaining -= len(chunk)
        if remaining:
            tmp.unlink(missing_ok=True)
            self.close_connection = True
            return self.send(400, b'{"error":"upload cut off"}', "application/json")
        os.replace(tmp, dest)
        try:
            rendition(dest, "thumb")
        except Exception as e:  # noqa: BLE001
            print(f"[upload] {folder}/{name} is not a readable image: {e}", flush=True)
        self.send(200, b'{"ok":true}', "application/json")


# ---------------------------------------------------------------- zip (stored, streamed, exact size)
def _dos_time(ts: float):
    t = time.localtime(max(ts, 315532800))
    return ((t.tm_year - 1980) << 9 | t.tm_mon << 5 | t.tm_mday), (t.tm_hour << 11 | t.tm_min << 5 | t.tm_sec // 2)


def zip_size(files) -> int:
    total = 0
    n = len(files)
    for src, arc in files:
        name = arc.encode("utf-8")
        size = src.stat().st_size
        z64 = size >= 0xFFFFFFFF
        # local header + name + zip64 extra (if any) + data + data descriptor (16, or 24 when zip64)
        total += 30 + len(name) + (20 if z64 else 0) + size + (24 if z64 else 16)
    cd_start = total
    # Central directory extras depend on each entry's offset; compute exactly.
    offset = 0
    for src, arc in files:
        name = arc.encode("utf-8")
        size = src.stat().st_size
        total += 46 + len(name) + _cd_extra_len(size, offset)
        z64 = size >= 0xFFFFFFFF
        offset += 30 + len(name) + (20 if z64 else 0) + size + (24 if z64 else 16)
    cd_size = total - cd_start
    need64 = n >= 0xFFFF or cd_start >= 0xFFFFFFFF or cd_size >= 0xFFFFFFFF
    total += (56 + 20 if need64 else 0) + 22
    return total


def _cd_extra_len(size: int, offset: int) -> int:
    fields = (2 if size >= 0xFFFFFFFF else 0) + (1 if offset >= 0xFFFFFFFF else 0)
    return 4 + 8 * fields if fields else 0


def write_zip(out, files):
    import struct
    import zlib

    entries = []
    offset = 0
    for src, arc in files:
        name = arc.encode("utf-8")
        st = src.stat()
        size = st.st_size
        z64 = size >= 0xFFFFFFFF
        d, t = _dos_time(st.st_mtime)
        flags = 0x0008 | 0x0800  # data descriptor follows, UTF-8 names
        extra = struct.pack("<HHQQ", 0x0001, 16, 0, 0) if z64 else b""
        lh = struct.pack("<IHHHHHIIIHH", 0x04034B50, 45 if z64 else 20, flags, 0, t, d, 0,
                         0xFFFFFFFF if z64 else 0, 0xFFFFFFFF if z64 else 0, len(name), len(extra))
        out.write(lh + name + extra)
        crc = 0
        with open(src, "rb") as fh:
            while True:
                buf = fh.read(1024 * 512)
                if not buf:
                    break
                crc = zlib.crc32(buf, crc)
                out.write(buf)
        if z64:
            out.write(struct.pack("<IIQQ", 0x08074B50, crc, size, size))
        else:
            out.write(struct.pack("<IIII", 0x08074B50, crc, size, size))
        entries.append((name, crc, size, offset, d, t, flags))
        offset += len(lh) + len(name) + len(extra) + size + (24 if z64 else 16)

    cd_start = offset
    cd = bytearray()
    for name, crc, size, off, d, t, flags in entries:
        ext_fields = []
        if size >= 0xFFFFFFFF:
            ext_fields += [size, size]
        if off >= 0xFFFFFFFF:
            ext_fields += [off]
        extra = struct.pack("<HH", 0x0001, 8 * len(ext_fields)) + b"".join(struct.pack("<Q", v) for v in ext_fields) if ext_fields else b""
        ver = 45 if ext_fields else 20
        cd += struct.pack("<IHHHHHHIIIHHHHHII", 0x02014B50, ver, ver, flags, 0, t, d, crc,
                          0xFFFFFFFF if size >= 0xFFFFFFFF else size, 0xFFFFFFFF if size >= 0xFFFFFFFF else size,
                          len(name), len(extra), 0, 0, 0, 0o100644 << 16,
                          0xFFFFFFFF if off >= 0xFFFFFFFF else off)
        cd += name + extra
    out.write(bytes(cd))
    n = len(entries)
    cd_size = len(cd)
    if n >= 0xFFFF or cd_start >= 0xFFFFFFFF or cd_size >= 0xFFFFFFFF:
        z64_end = cd_start + cd_size
        out.write(struct.pack("<IQHHIIQQQQ", 0x06064B50, 44, 45, 45, 0, 0, n, n, cd_size, cd_start))
        out.write(struct.pack("<IIQI", 0x07064B50, 0, z64_end, 1))
    out.write(struct.pack("<IHHHHIIH", 0x06054B50, 0, 0, min(n, 0xFFFF), min(n, 0xFFFF),
                          min(cd_size, 0xFFFFFFFF), min(cd_start, 0xFFFFFFFF), 0))


# ---------------------------------------------------------------- main
def main():
    print(f"Santa Photos on :{PORT} — photos in {PHOTOS_DIR}"
          f"{' — access code ON' if ACCESS_CODE else ' — no access code (anyone with the link can view)'}"
          f"{'' if ADMIN_PASSWORD else ' — admin OFF (no ADMIN_PASSWORD)'}", flush=True)
    prewarm()
    srv = ThreadingHTTPServer(("0.0.0.0", PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever()


if __name__ == "__main__":
    main()
