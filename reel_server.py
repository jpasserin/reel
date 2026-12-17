"""Reel: a local editor for Instagram drawing reels.

Start it with Reel.bat (or `python reel_server.py`). It opens a page in your
browser where you build a reel: add drawings, order and frame them, set the
rhythm, add a title card, an end card and one audio track, then render the MP4.

It only listens on this computer (127.0.0.1). Projects are folders inside the
projects folder (Documents/Reel by default; change it with --projects <folder>).
"""
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

import reel_render as R

PORT = 8765
VERSION = str(int(time.time()))    # added to preview links so a restart refreshes them
PREVIEW_SOURCE_WIDTH = 720         # drawings are cached at this width for previews
MAX_UPLOAD = 300 * 1024 * 1024

_cache, _cache_lock = {}, threading.Lock()
_job = {"state": "idle", "done": 0, "total": 0, "message": "", "output": "", "path": ""}
_job_lock = threading.Lock()
_cancel = threading.Event()
_lock = threading.Lock()            # one change at a time
_rev = 0                            # goes up with every save; a page saving with an old
                                    # number is out of date and is refused
ROOT = None                         # the projects folder
_proj = None                        # the open R.Project


# ---------------------------------------------------------------- projects

def default_root():
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    return os.path.join(docs if os.path.isdir(docs) else os.path.expanduser("~"), "Reel")


def list_projects():
    out = []
    for slug in sorted(os.listdir(ROOT), key=str.lower):
        f = os.path.join(ROOT, slug, "project.json")
        if os.path.isfile(f):
            try:
                with open(f, encoding="utf-8") as fh:
                    out.append({"slug": slug, "name": json.load(fh).get("name") or slug})
            except (OSError, ValueError):
                pass
    return out


def remember(slug):
    with open(os.path.join(ROOT, "reel.json"), "w", encoding="utf-8") as f:
        json.dump({"current": slug}, f)


def open_project(slug):
    global _proj, _rev
    folder = os.path.join(ROOT, os.path.basename(slug))
    if not os.path.isfile(os.path.join(folder, "project.json")):
        raise FileNotFoundError(f"no project named {slug}")
    _proj = R.Project(folder)
    os.makedirs(_proj.images, exist_ok=True)
    os.makedirs(_proj.audio, exist_ok=True)
    _rev += 1
    remember(os.path.basename(folder))
    try:                                  # keep the project as it was when it was opened
        _proj.save(_proj.load(), os.path.join(folder, "project.last-open.json"))
    except Exception:
        traceback.print_exc()


def new_project(name):
    name = R.safe_filename(name, "Untitled reel")
    slug, n = name, 2
    while os.path.exists(os.path.join(ROOT, slug)):
        slug, n = f"{name} {n}", n + 1
    R.Project(os.path.join(ROOT, slug)).create(name)
    open_project(slug)


def start_projects(root):
    global ROOT
    ROOT = os.path.abspath(root)
    os.makedirs(ROOT, exist_ok=True)
    current = None
    try:
        with open(os.path.join(ROOT, "reel.json"), encoding="utf-8") as f:
            current = json.load(f).get("current")
    except (OSError, ValueError):
        pass
    slugs = [p["slug"] for p in list_projects()]
    if current in slugs:
        open_project(current)
    elif slugs:
        open_project(slugs[0])
    else:
        new_project("Untitled reel")


# ---------------------------------------------------------------- pictures

def small_art(name):
    path = _proj.find(name)
    key = (path, os.stat(path).st_mtime_ns)
    with _cache_lock:
        if key not in _cache:
            _cache[key] = R.load_frames(path, PREVIEW_SOURCE_WIDTH)[0][0]
        return _cache[key]


def jpeg(im, quality=85):
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


_page = None


def page():
    """The editor page as it was when Reel started: after an update, a page newer than the
    running renderer would offer things the renderer does not know yet."""
    global _page
    if _page is None:
        with open(os.path.join(R.HERE, "index.html"), "rb") as f:
            _page = f.read()
    return _page


def label_month(q):
    """The month written on a drawing: the one it was moved to (m=), else the one in its name."""
    return R.month_name(q["m"]) if R.valid_month(q.get("m")) else R.month_of(q["name"])


def new_item(name):
    return {"name": name, "id": name, "include": True, "beats": R.DEFAULT_BEATS,
            "scale": 1.0, "x": 0.0, "y": 0.0, "zoom": "in", "fade": True}


def clamp_item(it):
    if _proj.has(it["name"]):
        art = small_art(it["name"])
        sc, x, y = R.clamp_framing(art.height / art.width, it.get("scale", 1), it.get("x", 0), it.get("y", 0))
        it["scale"], it["x"], it["y"] = round(sc, 4), round(x, 4), round(y, 4)


def state():
    cfg = _proj.load()
    meta = {}
    for n in _proj.names():
        try:
            art = small_art(n)
        except Exception:                 # a file that is not a readable picture
            continue
        meta[n] = {"ar": art.height / art.width, "month": R.month_of(n).title(),
                   "mkey": R.month_key(n), "group": R.group_of(n)}
    return {"config": cfg, "meta": meta, "projects": list_projects(),
            "current": os.path.basename(_proj.dir), "folder": _proj.dir, "root": ROOT,
            "output": _proj.output(cfg), "output_audio": _proj.output(cfg, audio=True), "max_scale": R.MAX_SCALE, "tail": R.TAIL,
            "version": VERSION, "rev": _rev}


def run_render(project, cfg, audio):
    def progress(done, total):
        with _job_lock:
            _job.update(done=done, total=total)
    try:
        files = R.render(project, cfg, progress, _cancel, audio)
        with _job_lock:      # "Watch video" plays the last one: the music version when there is one
            _job.update(state="done", output=files, path=files[-1], message="")
    except InterruptedError:
        with _job_lock:
            _job.update(state="idle", message="Render cancelled.")
    except Exception as e:                                   # shown in the page
        traceback.print_exc()
        with _job_lock:
            _job.update(state="error", message=str(e))


def rendering():
    with _job_lock:
        return _job["state"] == "rendering"


def browse_folder(start):
    """A folder picker, in its own process (Tk dislikes server threads)."""
    code = ("import sys, tkinter, tkinter.filedialog as fd\n"
            "r = tkinter.Tk(); r.withdraw(); r.attributes('-topmost', True)\n"
            "print(fd.askdirectory(parent=r, initialdir=sys.argv[1], title='Export folder') or '')\n")
    out = subprocess.run([sys.executable, "-c", code, start], capture_output=True, text=True, timeout=600)
    return os.path.normpath(out.stdout.strip()) if out.stdout.strip() else ""


TYPES = {".mp4": "video/mp4", ".mp3": "audio/mpeg", ".m4a": "audio/mp4", ".aac": "audio/aac",
         ".wav": "audio/wav", ".ogg": "audio/ogg", ".flac": "audio/flac", ".opus": "audio/ogg",
         ".svg": "image/svg+xml"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, body, ctype="application/json", status=200, cache=False):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path == "/":
                return self.send(page(), "text/html; charset=utf-8")
            if u.path == "/icon.svg":
                with open(os.path.join(R.HERE, "icon.svg"), "rb") as f:
                    return self.send(f.read(), "image/svg+xml", cache=True)
            if u.path == "/api/state":
                return self.send(state())
            if u.path == "/api/status":
                with _job_lock:
                    return self.send(dict(_job))
            if u.path in ("/preview", "/label"):
                w = min(max(int(q.get("w", 360)), 60), 720)
                h = round(w * R.H / R.W)
                frame, top = R.compose(small_art(q["name"]), w, h, float(q.get("scale", 1)),
                                       float(q.get("x", 0)), float(q.get("y", 0)))
                opts = {k: (q[p] if k == "style" else float(q[p])) for k, p in
                        (("x", "lx"), ("y", "ly"), ("style", "ls"), ("opacity", "lo"), ("size", "lz")) if p in q}
                if u.path == "/label":
                    # the month label alone, on a transparent background (Play preview lays it
                    # over the drawing so it stays still while the drawing zooms)
                    layer = R.label_layer(frame, label_month(q), w / R.W, opts) or Image.new("RGBA", (w, h), (0, 0, 0, 0))
                    buf = io.BytesIO()
                    layer.save(buf, "PNG")
                    return self.send(buf.getvalue(), "image/png", cache=True)
                if q.get("label") == "1":
                    layer = R.label_layer(frame, label_month(q), w / R.W, opts)
                    if layer:
                        frame.paste(layer, (0, 0), layer)
                return self.send(jpeg(frame), "image/jpeg", cache=True)
            if u.path == "/card":
                # a title or end card, drawn from the options the page sends (not yet saved)
                w = min(max(int(q.get("w", 360)), 60), 720)
                card = R.Card(json.loads(q.get("c", "{}")), small_art, w, round(w * R.H / R.W))
                return self.send(jpeg(card.render(float(q.get("t", 0.5)))), "image/jpeg", cache=True)
            if u.path == "/video":
                with _job_lock:
                    path = _job["path"]
                return self.send_file(path or _proj.output(_proj.load()))
            if u.path == "/api/waveform":
                path = _proj.audio_path(_proj.load())
                if not path:
                    return self.send({"rate": 100, "duration": 0, "peaks": []})
                key = ("wave", path, os.stat(path).st_mtime_ns)
                with _cache_lock:
                    wave = _cache.get(key)
                if wave is None:
                    wave = R.waveform(path)
                    with _cache_lock:
                        _cache[key] = wave
                return self.send(wave)
            if u.path == "/audio":
                return self.send_file(_proj.audio_path(_proj.load()) or "")
            self.send({"error": "not found"}, status=404)
        except (BrokenPipeError, ConnectionError):
            pass
        except FileNotFoundError as e:
            self.send({"error": f"not found: {e}"}, status=404)
        except Exception as e:
            traceback.print_exc()
            self.send({"error": str(e)}, status=500)

    def send_file(self, path):
        if not path or not os.path.exists(path):
            return self.send({"error": "no such file"}, status=404)
        size = os.path.getsize(path)
        start, end = 0, size - 1
        m = re.match(r"bytes=(\d*)-(\d*)", self.headers.get("Range", ""))
        if m and (m.group(1) or m.group(2)):
            if m.group(1):
                start = int(m.group(1))
                end = int(m.group(2)) if m.group(2) else end
            else:
                start = max(0, size - int(m.group(2)))
            end = min(end, size - 1)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", TYPES.get(os.path.splitext(path)[1].lower(), "application/octet-stream"))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        with open(path, "rb") as f:
            f.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = f.read(min(1 << 16, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)

    def do_POST(self):
        u = urlparse(self.path)
        port = self.server.server_address[1]
        if self.headers.get("Origin") not in (None, f"http://127.0.0.1:{port}", f"http://localhost:{port}"):
            return self.send({"error": "forbidden"}, status=403)
        size = int(self.headers.get("Content-Length", 0) or 0)
        if size > MAX_UPLOAD:
            return self.send({"error": "file too large"}, status=413)
        body = self.rfile.read(size)
        if u.path == "/api/browse":       # waits for the folder window: must not hold the lock
            try:
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                start = q.get("start") or _proj.dir
                return self.send({"path": browse_folder(start if os.path.isdir(start) else _proj.dir)})
            except Exception as e:
                return self.send({"error": str(e)}, status=400)
        with _lock:
            try:
                self.handle_post(u, {k: v[0] for k, v in parse_qs(u.query).items()}, body)
            except Exception as e:
                traceback.print_exc()
                self.send({"error": str(e)}, status=400)

    def handle_post(self, u, q, body):
        global _rev
        if u.path == "/api/config":
            if "rev" in q and int(q["rev"]) != _rev:
                return self.send({"error": "changed in another window", "rev": _rev}, status=409)
            cfg = R.normalize(json.loads(body))
            ids = [i["id"] for i in cfg["items"]]
            assert len(set(ids)) == len(ids), "duplicate ids"
            for it in cfg["items"]:
                clamp_item(it)
            _proj.save(cfg)
            _rev += 1
            return self.send({"ok": True, "seconds": R.total_seconds(cfg, _proj.has), "rev": _rev,
                              "output": _proj.output(cfg), "output_audio": _proj.output(cfg, audio=True)})

        if u.path == "/api/upload":
            name = os.path.basename(q.get("name", "").replace("\\", "/")).strip()
            base, ext = os.path.splitext(name)
            base = R.safe_filename(base, "")
            assert base and body, "empty file"
            cfg = _proj.load()
            if q.get("kind") == "audio":
                assert ext.lower() in R.AUDIO_EXT, f"{ext or 'this'} is not an audio type Reel knows"
                with open(os.path.join(_proj.audio, base + ext.lower()), "wb") as f:
                    f.write(body)
                cfg["audio"] = base + ext.lower()
            else:
                assert ext.lower() in R.IMAGE_EXT, f"{ext or 'this'} is not a picture type Reel knows"
                try:
                    Image.open(io.BytesIO(body)).verify()
                except Exception:
                    raise ValueError("this file is not a readable picture") from None
                for other in R.IMAGE_EXT:                         # same drawing, other extension: replaced
                    old = os.path.join(_proj.images, base + other)
                    if other != ext.lower() and os.path.exists(old):
                        os.remove(old)
                with open(os.path.join(_proj.images, base + ext.lower()), "wb") as f:
                    f.write(body)
                if not any(i["name"] == base for i in cfg["items"]):
                    cfg["items"].append(new_item(base))
            _proj.save(cfg)
            _rev += 1
            return self.send({"ok": True, "name": base, "rev": _rev})

        if u.path == "/api/audio-remove":
            cfg = _proj.load()
            cfg["audio"] = ""
            _proj.save(cfg)
            _rev += 1
            return self.send({"ok": True, "rev": _rev})

        if u.path == "/api/image-delete":
            # out of the project: the file is moved to the project's "removed" folder, not erased
            name = json.loads(body)["name"]
            cfg = _proj.load()
            cfg["items"] = [i for i in cfg["items"] if i["name"] != name]
            for key in ("title", "end"):
                for field in ("avatar", "bg"):
                    if cfg[key][field] == name:
                        cfg[key][field] = ""
            if _proj.has(name):
                path = _proj.find(name)
                os.makedirs(os.path.join(_proj.dir, "removed"), exist_ok=True)
                os.replace(path, os.path.join(_proj.dir, "removed", os.path.basename(path)))
            _proj.save(cfg)
            _rev += 1
            return self.send({"ok": True, "rev": _rev})

        if u.path == "/api/import":
            # a montage file: order, timings, framing, cards and settings. The pictures
            # themselves are the project's; drawings the file names but the project
            # does not have are left out and reported.
            new = R.normalize(json.loads(body), _proj.has)
            old = _proj.load()
            assert new["items"], "no drawings in this file"
            items = [it for it in new["items"] if _proj.has(it["name"])]
            missing = sorted({it["name"] for it in new["items"] if not _proj.has(it["name"])})
            assert items, "none of the drawings in this file are in this project: add the images first"
            for it in items:
                clamp_item(it)
            used = {it["name"] for it in items}
            for n in _proj.names():                  # project pictures the file does not mention
                if n not in used:
                    items.append(dict(new_item(n), include=False))
            cfg = dict(new, name=old["name"], export_path=old["export_path"], audio=old["audio"], items=items)
            _proj.save(old, os.path.join(_proj.dir, "project.backup.json"))
            _proj.save(cfg)
            _rev += 1
            return self.send({"ok": True, "missing": missing, "rev": _rev})

        if u.path in ("/api/project/new", "/api/project/open"):
            assert not rendering(), "a render is running: wait for it, or cancel it"
            data = json.loads(body)
            if u.path.endswith("new"):
                new_project(data.get("name"))
            else:
                open_project(data["slug"])
            with _job_lock:
                _job.update(state="idle", done=0, total=0, message="", output="", path="")
            return self.send({"ok": True})

        if u.path == "/api/render":
            with _job_lock:
                if _job["state"] == "rendering":
                    return self.send({"error": "already rendering"}, status=409)
                _job.update(state="rendering", done=0, total=0, message="", output="", path="")
            _cancel.clear()
            audio = q.get("audio") if q.get("audio") in ("with", "without", "both") else "auto"
            threading.Thread(target=run_render, args=(_proj, _proj.load(), audio), daemon=True).start()
            return self.send({"ok": True})
        if u.path == "/api/cancel":
            _cancel.set()
            return self.send({"ok": True})
        if u.path == "/api/open-folder":
            folder = os.path.dirname(_proj.output(_proj.load()))
            os.makedirs(folder, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(folder)
            else:
                subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", folder])
            return self.send({"ok": True})
        self.send({"error": "not found"}, status=404)


class Server(ThreadingHTTPServer):
    # Windows would otherwise let two programs listen on the same address, and
    # the browser would then reach whichever was started first
    allow_reuse_address = False


def main(argv):
    def option(flag, default):
        return argv[argv.index(flag) + 1] if flag in argv else default

    start_projects(option("--projects", os.environ.get("REEL_PROJECTS") or default_root()))
    port = int(option("--port", PORT))
    url = f"http://127.0.0.1:{port}/"
    try:
        server = Server(("127.0.0.1", port), Handler)
    except OSError:
        sys.exit(f"{url} is already in use: Reel (or another program) is running there.\n"
                 f"Close it first, or start Reel on another port:  python reel_server.py --port {port + 1}")
    print(f"Reel is running at {url}\nProjects folder: {ROOT}\n(close this window to stop it)")
    if "--no-browser" not in argv:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main(sys.argv[1:])
