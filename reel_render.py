"""Reel renderer: turns a project (drawings, timings, framing, title and end
cards, one audio track) into a 1080x1920 MP4 for Instagram, with Pillow and ffmpeg.

A project is a folder:  project.json, images/, audio/.
"""
import json
import os
import re
import subprocess
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

HERE = os.path.dirname(os.path.abspath(__file__))
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
AUDIO_EXT = (".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus")

W, H, FPS = 1080, 1920, 30
SUPER = 1.1            # slides are composed slightly larger so the zoom never upscales
ZOOM_RATE = 0.02       # slow zoom-in, fraction per second
ZOOM_MAX = 0.07
TAIL = 0.4             # extra hold on the very last drawing, seconds
MAX_SCALE = 3.0
FONT_LABEL = r"C:\Windows\Fonts\seguisb.ttf"
FONT_HEADING = r"C:\Windows\Fonts\segoeuib.ttf"
MONTHS = ["JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY",
          "AUGUST", "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER"]


# ---------------------------------------------------------------- names and files

def group_of(name):
    """'Character_2026-01_A_03' -> 'Character'; '' when the name has no such prefix."""
    m = re.match(r"^([A-Za-z]+)_\d{4}-\d{2}", name)
    return m.group(1) if m else ""


def month_of(name):
    m = re.search(r"_(\d{4})-(\d{2})", name)
    return MONTHS[int(m.group(2)) - 1] if m else ""


def date_key(name):
    m = re.search(r"_(\d{4}-\d{2})_?(.*)$", name)
    return (m.group(1), m.group(2).replace(" ", "")) if m else ("", name)


def series_of(name):
    """'Character_2026-01_A_03' -> 'Character_2026-01_A' (drawings from one sitting)."""
    m = re.match(r"^(.*?_\d{4}-\d{2}_[A-Za-z]+)", name)
    return m.group(1) if m else name


def month_key(name):
    m = re.search(r"_(\d{4}-\d{2})", name)
    return m.group(1) if m else "9999-99"


def valid_month(key):
    """'2026-03', or '9999-99' for the Undated group."""
    key = str(key or "")
    return key == "9999-99" or bool(re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", key))


def item_month_key(it):
    """The month a drawing plays in: the one it was moved to, else the one in its name."""
    return it["month"] if valid_month(it.get("month")) else month_key(it["name"])


def month_name(key):
    return MONTHS[int(key[5:7]) - 1] if valid_month(key) and key != "9999-99" else ""


def ordered(items):
    """Play order: month by month. Inside a month the order of the list is kept,
    which is how the editor's drag-and-drop order is stored."""
    return sorted(items, key=item_month_key)


def stem(filename):
    """File name without folder or picture / audio extension."""
    base = os.path.basename(str(filename or "").replace("\\", "/"))
    root, ext = os.path.splitext(base)
    return root if ext.lower() in IMAGE_EXT + AUDIO_EXT + (".mp4", ".json") else base


def safe_filename(name, default="Reel"):
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", str(name or "")).strip(" .")
    return re.sub(r"\s+", " ", name) or default


MIN_DUR = 0.1          # shortest time on screen that can be set by hand


CARD_DEFAULTS = {
    "enabled": False, "heading": "", "handle": "", "duration": 2.0,
    "avatar": "", "avatar_zoom": 0.8, "avatar_x": 0.5, "avatar_y": 0.5,
    "bg": "", "bg_scale": 1.0, "bg_x": 0.0, "bg_y": 0.0, "bg_blur": 20, "bg_dim": 0.35,
}
SETTINGS_DEFAULTS = {
    "fade": 0.4, "month_label": False,
    "bpm": 120,             # the music's tempo: a drawing stays on screen for a number of beats
    "audio_fade": 0.6,      # seconds of fade-out at the end of the music; 0 = cut
    "audio_start": 0,       # seconds: above 0 the music starts that far into the track, below 0 it comes in that late
}


DEFAULT_BPM, DEFAULT_BEATS, MIN_BEATS, MAX_BEATS = 120, 2, 0.25, 64


def _bpm(settings):
    try:
        bpm = float(settings.get("bpm") or 0)
    except (TypeError, ValueError):
        bpm = 0
    return bpm if 30 <= bpm <= 300 else DEFAULT_BPM


def _legacy_seconds(cfg, has):
    """Older projects: Fast / Normal / Slow shared out a target reel length. The seconds each
    of the three lasted, or None when the file is not one of those."""
    s = cfg.get("settings") or {}
    if "target" not in s:
        return None
    try:
        weights = {"fast": float(s.get("fast_ratio", 0.5)), "normal": 1.0, "slow": float(s.get("slow_ratio", 1.5))}
        target = float(s["target"])
    except (TypeError, ValueError):
        return None
    speed = lambda i: i.get("speed") if i.get("speed") in weights else "normal"
    live = [i for i in cfg.get("items") or [] if isinstance(i, dict) and i.get("name")
            and i.get("include", True) and (has is None or has(i["name"]))]
    units = sum(weights[speed(i)] for i in live if not i.get("dur"))
    fixed = sum(float(i["dur"]) for i in live if i.get("dur"))
    lead = sum(float((cfg.get(k) or {}).get("duration", 2.0)) for k in ("title", "end") if (cfg.get(k) or {}).get("enabled"))
    normal = max((target - lead - TAIL - fixed) / units, 0.15) if units else 0.0
    return {k: w * normal for k, w in weights.items()} if normal else None


def normalize(cfg, has=None):
    """Fill in whatever a project file (or an older montage file) leaves out.
    has(name) tells which images exist; it only matters when converting an older project."""
    legacy = _legacy_seconds(cfg or {}, has)
    cfg = dict(cfg or {})
    cfg["name"] = str(cfg.get("name") or stem(cfg.get("output") or "") or "Untitled reel")
    cfg["export_path"] = str(cfg.get("export_path") or "")
    cfg["audio"] = os.path.basename(str(cfg.get("audio") or ""))
    for key in ("title", "end"):
        card = dict(CARD_DEFAULTS, **(cfg.get(key) or {}))
        card["avatar"], card["bg"] = stem(card["avatar"]), stem(card["bg"])
        cfg[key] = card
    cfg["settings"] = dict(SETTINGS_DEFAULTS, **(cfg.get("settings") or {}))
    cfg["settings"]["bpm"] = _bpm(cfg["settings"])
    for old in ("target", "fast_ratio", "slow_ratio"):
        cfg["settings"].pop(old, None)
    beat = 60.0 / cfg["settings"]["bpm"]
    items, seen = [], set()
    for it in cfg.get("items") or []:
        if not isinstance(it, dict) or not it.get("name"):
            continue
        it = dict(it)
        ident = it.get("id") or it["name"]
        while ident in seen:
            ident += "+"
        seen.add(ident)
        it["id"] = ident
        it["include"] = bool(it.get("include", True))
        # time on screen, in beats of the music
        try:
            beats = float(it.get("beats") or 0)
        except (TypeError, ValueError):
            beats = 0
        if beats <= 0:
            if legacy:      # an older project: the time it had, to the nearest whole beat
                was = float(it.get("dur") or 0) or legacy[it.get("speed") if it.get("speed") in legacy else "normal"]
                beats = max(1, round(was / beat))
            else:
                beats = DEFAULT_BEATS
        it["beats"] = round(min(max(beats, MIN_BEATS), MAX_BEATS), 4)
        it.pop("speed", None)
        # slow zoom: "in", "out" or "off" (older files: true / false, or one switch for all)
        z = it.get("zoom", cfg["settings"].get("zoom", True))
        it["zoom"] = z if z in ("in", "out", "off") else ("in" if z else "off")
        # a time set by hand in the timeline; without it, the number of beats applies
        try:
            dur = float(it.get("dur") or 0)
        except (TypeError, ValueError):
            dur = 0
        if dur > 0:
            it["dur"] = round(max(dur, MIN_DUR), 4)
        else:
            it.pop("dur", None)
        it["fade"] = bool(it.get("fade", True))
        # moved to another month than the one in its name
        if valid_month(it.get("month")) and it["month"] != month_key(it["name"]):
            it["month"] = str(it["month"])
        else:
            it.pop("month", None)
        for k, d in (("scale", 1.0), ("x", 0.0), ("y", 0.0)):
            it[k] = float(it.get(k, d))
        items.append(it)
    cfg["items"] = items
    cfg.pop("output", None)
    return cfg


class Project:
    """One reel: a folder holding project.json, images/ and audio/."""

    def __init__(self, folder):
        self.dir = os.path.abspath(folder)
        self.file = os.path.join(self.dir, "project.json")
        self.images = os.path.join(self.dir, "images")
        self.audio = os.path.join(self.dir, "audio")
        self._index, self._stamp = {}, None

    def create(self, name):
        os.makedirs(self.images, exist_ok=True)
        os.makedirs(self.audio, exist_ok=True)
        if not os.path.exists(self.file):
            self.save(normalize({"name": name}))
        return self

    def load(self):
        with open(self.file, encoding="utf-8") as f:
            return normalize(json.load(f), self.has)

    def save(self, cfg, path=None):
        """A private temp file, then swapped into place."""
        path = path or self.file
        tmp = f"{path}.{os.getpid()}.{time.monotonic_ns()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        for attempt in range(20):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:           # Windows: something is briefly reading the file
                time.sleep(0.05)
        os.remove(tmp)
        raise PermissionError(f"could not write {os.path.basename(path)}")

    def names(self):
        """{drawing name: file path} for everything in images/."""
        try:
            stamp = os.stat(self.images).st_mtime_ns
        except OSError:
            return {}
        if stamp != self._stamp:
            self._index = {os.path.splitext(f)[0]: os.path.join(self.images, f)
                           for f in sorted(os.listdir(self.images))
                           if os.path.splitext(f)[1].lower() in IMAGE_EXT}
            self._stamp = stamp
        return self._index

    def has(self, name):
        return name in self.names()

    def find(self, name):
        try:
            return self.names()[name]
        except KeyError:
            raise FileNotFoundError(name) from None

    def audio_path(self, cfg):
        p = os.path.join(self.audio, cfg.get("audio") or "")
        return p if cfg.get("audio") and os.path.isfile(p) else None

    def output(self, cfg, audio=False):
        """Where the video goes; the version with the music is suffixed _audio."""
        folder = cfg.get("export_path") or self.dir
        return os.path.join(folder, safe_filename(cfg.get("name")) + ("_audio" if audio else "") + ".mp4")


def load_frames(path, max_width=None):
    """[(image, seconds)] - one entry for a still, several for an animated GIF."""
    im = Image.open(path)
    n = getattr(im, "n_frames", 1)
    if n == 1:
        if max_width and im.format == "JPEG":
            im.draft("RGB", (max_width, max_width * 4))     # fast reduced-size decode
        im = ImageOps.exif_transpose(im).convert("RGB")
        if max_width and im.width > max_width:
            im = im.resize((max_width, round(im.height * max_width / im.width)), Image.LANCZOS)
        return [(im, 0)]
    out = []
    for i in range(n):
        im.seek(i)
        fr = im.convert("RGB")
        if max_width and fr.width > max_width:
            fr = fr.resize((max_width, round(fr.height * max_width / fr.width)), Image.LANCZOS)
        out.append((fr, im.info.get("duration", 100) / 1000))
    return out


# ---------------------------------------------------------------- framing

def clamp_framing(ar, scale, x, y):
    """Keep a framing legal. ar = drawing height / width.
    scale 1 = drawing fills the frame width. x, y = shift as a fraction of the frame.
    The drawing always covers the full width; vertically it either covers the frame
    or sits fully inside it."""
    scale = min(max(float(scale), 1.0), MAX_SCALE)
    xr = (scale - 1) / 2
    yr = abs(1 - scale * ar * W / H) / 2
    return scale, min(max(float(x), -xr), xr), min(max(float(y), -yr), yr)


def fill_scale(ar):
    """Scale at which the drawing covers the whole 9:16 frame."""
    return max(1.0, H / (W * ar))


def compose(art, out_w, out_h, scale=1.0, x=0.0, y=0.0):
    """Place one drawing on a 9:16 canvas. Space above and below is filled with the
    drawing's own background. Returns (canvas, top) where top is the y of the
    drawing's top edge in canvas pixels."""
    ar = art.height / art.width
    scale, x, y = clamp_framing(ar, scale, x, y)
    aw = round(out_w * scale)
    ah = round(aw * ar)
    x0 = round((out_w - aw) / 2 + x * out_w)
    y0 = round((out_h - ah) / 2 + y * out_h)
    x0 = min(0, max(x0, out_w - aw))
    art = art.resize((aw, ah), Image.LANCZOS)
    canvas = Image.new("RGB", (out_w, out_h))

    if y0 > 0 or y0 + ah < out_h:
        px = np.asarray(art, dtype=np.float32)
        e = max(2, aw // 200)
        bg = np.median(np.concatenate([px[:, :e].reshape(-1, 3), px[:, -e:].reshape(-1, 3),
                                       px[:e].reshape(-1, 3)]), axis=0)
        vis = (-x0, -x0 + out_w)                       # visible columns of the drawing

        def band(rows, height, edge_at_top):
            # Edge row of the drawing with anything narrow that crosses it (legs, arms,
            # props) removed by a wide sliding median, so only the background remains.
            row = px[rows[0]:rows[1], vis[0]:vis[1]].mean(axis=0)
            k = max(3, out_w // 2)
            padded = np.pad(row, ((k // 2, k - k // 2 - 1), (0, 0)), mode="edge")
            med = np.median(np.lib.stride_tricks.sliding_window_view(padded, k, axis=0), axis=-1)
            # busy = the edge is not one even colour (a body runs off it); an even edge
            # that differs from the background (ground, sky) is simply continued
            busy = (np.abs(med - np.median(med, axis=0)).max(axis=1) > 18).mean() > 0.08
            blur = (90 if busy else 30) * out_w / 1188
            strip = Image.fromarray(med.astype(np.uint8)[None, :, :])
            strip = strip.resize((out_w, 64)).filter(ImageFilter.GaussianBlur(blur))
            out = strip.crop((0, 32, out_w, 33)).resize((out_w, height), Image.BILINEAR)
            if busy:   # fade the edge colours into the background instead of streaking
                t = np.clip(np.linspace(0, 1 / 0.7, height), 0, 1)
                t = (t * t * (3 - 2 * t))[:, None, None]
                if not edge_at_top:
                    t = t[::-1]
                arr = np.asarray(out, dtype=np.float32) * (1 - t) + bg * t
                out = Image.fromarray(arr.astype(np.uint8))
            return out

        r = max(2, ah // 600)
        if y0 > 0:
            canvas.paste(band((0, r), y0, False), (0, 0))
        if y0 + ah < out_h:
            canvas.paste(band((ah - r, ah), out_h - y0 - ah, True), (0, y0 + ah))
    canvas.paste(art, (x0, y0))
    return canvas, y0


LABEL_DEFAULTS = {
    "x": 0.5, "y": 0.108,   # centre (x) and top (y) of the text, as fractions of the frame
    "style": "text",        # text | dark | light | shadow
    "opacity": 0.5,         # of the capsule (dark / light) or of the shadow
    "size": 30,             # text height in 1080x1920 pixels
}


def label_opts(settings):
    """The month label options stored in the montage settings (label_x, label_style...)."""
    out = dict(LABEL_DEFAULTS)
    for k in out:
        v = settings.get("label_" + k)
        if v is not None:
            out[k] = v if k == "style" else float(v)
    return out


def label_layer(frame, month, k=1.0, opts=None):
    """Transparent layer holding the small month label. It always sits at the same
    place and size, whatever the framing of the drawing. k = frame width / 1080.
    Styles: 'text' (dark or light text, chosen from what is behind it), 'dark' and
    'light' (text in a semi-transparent capsule), 'shadow' (white text, soft shadow)."""
    if not month:
        return None
    o = dict(LABEL_DEFAULTS, **(opts or {}))
    style = o["style"] if o["style"] in ("text", "dark", "light", "shadow") else "text"
    opacity = min(max(float(o["opacity"]), 0.0), 1.0)
    S = 3                                   # drawn 3x larger, then reduced, for smooth edges
    kk = k * S
    fw, fh = frame.width * S, frame.height * S
    font = _font(FONT_LABEL, max(6, round(float(o["size"]) * kk)))
    probe = ImageDraw.Draw(Image.new("L", (1, 1)))
    spacing = 0.3 * float(o["size"]) * kk
    widths = [probe.textlength(c, font=font) for c in month]
    total = sum(widths) + spacing * (len(month) - 1)
    tb = probe.textbbox((0, 0), "MAY", font=font)            # vertical extent of capitals
    pad_x, pad_y = (0.75 * float(o["size"]) * kk, 0.42 * float(o["size"]) * kk) if style in ("dark", "light") else (0, 0)
    margin = 40 * kk
    cx = min(max(o["x"] * fw - total / 2, margin + pad_x), fw - total - margin - pad_x)
    cy = min(max(o["y"] * fh, margin), fh - margin - (tb[3] + pad_y))

    if style == "text":       # dark or light text, depending on what is behind the label
        behind = frame.crop((int(cx / S), int((cy + tb[1]) / S), int((cx + total) / S) + 1, int((cy + tb[3]) / S) + 1))
        sample = behind.resize((1, 1), Image.BOX).getpixel((0, 0))
        dark_bg = (0.299 * sample[0] + 0.587 * sample[1] + 0.114 * sample[2]) < 150
        text = (255, 255, 255, 200) if dark_bg else (30, 30, 30, 180)
    elif style == "light":
        text = (30, 30, 30, 235)
    else:
        text = (255, 255, 255, 240)

    def draw_text(d, fill, dx=0, dy=0):
        x = cx + dx
        for c, wd in zip(month, widths):
            d.text((x, cy + dy), c, font=font, fill=fill)
            x += wd + spacing

    base = (255, 255, 255) if style == "light" else (20, 20, 20)
    layer = Image.new("RGBA", (fw, fh), (text[:3] if style == "text" else base) + (0,))
    d = ImageDraw.Draw(layer)
    if style in ("dark", "light"):
        box = (cx - pad_x, cy + tb[1] - pad_y, cx + total + pad_x, cy + tb[3] + pad_y)
        d.rounded_rectangle(box, radius=(box[3] - box[1]) / 2, fill=base + (round(255 * opacity),))
    elif style == "shadow":
        sh = Image.new("L", (fw, fh), 0)
        sd = ImageDraw.Draw(sh)
        for dx, dy in ((0, 0), (0, 2 * kk)):
            x = cx + dx
            for c, wd in zip(month, widths):
                sd.text((x, cy + dy), c, font=font, fill=255, stroke_width=round(2 * kk))
                x += wd + spacing
        sh = sh.filter(ImageFilter.GaussianBlur(5 * kk)).point(lambda v: min(255, int(v * 1.6 * opacity * 2)))
        layer.putalpha(sh)
        d = ImageDraw.Draw(layer)
    draw_text(d, text)
    return layer.resize(frame.size, Image.LANCZOS)


# ---------------------------------------------------------------- title card

def waveform(path, rate=100):
    """Loudness of an audio file over time, for drawing: {rate, peaks (0..1), duration}."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                         capture_output=True).stdout
    a = np.abs(np.frombuffer(raw[:len(raw) // 2 * 2], dtype=np.int16).astype(np.float32)) / 32768
    n = 8000 // rate
    peaks = a[:len(a) // n * n].reshape(-1, n).max(axis=1) if len(a) >= n else np.zeros(0, np.float32)
    top = float(peaks.max()) if len(peaks) else 0.0
    return {"rate": rate, "duration": len(a) / 8000,
            "peaks": [round(float(v), 3) for v in (peaks / top if top > 0 else peaks)]}


def _spaced(d, text, font, cx, y, fill, spacing):
    widths = [d.textlength(c, font=font) for c in text]
    x = cx - (sum(widths) + spacing * (len(text) - 1)) / 2
    for c, wd in zip(text, widths):
        d.text((x, y), c, font=font, fill=fill)
        x += wd + spacing


def _font(path, size):
    try:
        return ImageFont.truetype(path, size)
    except OSError:                           # not Windows: Pillow's built-in font
        return ImageFont.load_default(size)


def _fit_font(d, text, path, size, max_width):
    font = _font(path, size)
    while size > 10 and d.textlength(text, font=font) > max_width:
        size -= 2
        font = _font(path, size)
    return font


def cover_box(iw, ih, out_w, out_h, scale=1.0, x=0.0, y=0.0):
    """Source rectangle of a picture that covers the whole frame. scale 1 = just
    covering; x, y shift it, as fractions of the frame, never uncovering an edge."""
    scale = min(max(float(scale), 1.0), MAX_SCALE)
    s = max(out_w / iw, out_h / ih) * scale
    dw, dh = iw * s, ih * s
    xr, yr = (dw - out_w) / 2 / out_w, (dh - out_h) / 2 / out_h
    x, y = min(max(float(x), -xr), xr), min(max(float(y), -yr), yr)
    left, top = (out_w - dw) / 2 + x * out_w, (out_h - dh) / 2 + y * out_h
    return (-left / s, -top / s, (-left + out_w) / s, (-top + out_h) / s)


class Card:
    """Title card or end card: heading, Instagram handle, an optional round avatar
    and an optional background picture (framed, blurred, darkened)."""
    BG = (38, 35, 31)
    CREAM = (244, 239, 230)
    ACCENT = (232, 186, 52)

    def __init__(self, card, load, out_w=W, out_h=H):
        """load(name) -> PIL image of a project picture (raises if it is missing)."""
        card = dict(CARD_DEFAULTS, **card)
        self.w, self.h = out_w, out_h
        k = out_w / 1080
        self.dur = float(card["duration"])
        self.d = round(470 * k)                         # avatar circle diameter
        self.cx, self.cy = out_w // 2, round(770 * k)

        def picture(name):
            try:
                return load(stem(name)) if name else None
            except (FileNotFoundError, OSError, KeyError):
                return None

        base = Image.new("RGB", (out_w, out_h), self.BG)
        back = picture(card["bg"])
        if back:
            box = cover_box(back.width, back.height, out_w, out_h, card["bg_scale"], card["bg_x"], card["bg_y"])
            base = back.resize((out_w, out_h), Image.LANCZOS, box=box)
            blur = float(card["bg_blur"]) * k
            if blur > 0.2:
                base = base.filter(ImageFilter.GaussianBlur(blur))
            dim = min(max(float(card["bg_dim"]), 0.0), 1.0)
            if dim:
                base = Image.blend(base, Image.new("RGB", base.size, (0, 0, 0)), dim)
        im = picture(card["avatar"])
        lift = 0 if im else round(200 * k)              # no avatar: the text moves up to the middle
        heading, handle = card["heading"], card["handle"]
        probe = ImageDraw.Draw(base)
        fh = _fit_font(probe, heading, FONT_HEADING, round(88 * k), out_w * 0.86) if heading else None
        fa = _fit_font(probe, handle, FONT_LABEL, round(46 * k), out_w * 0.8) if handle else None

        def texts(d, c1, c2):
            if heading:
                d.text((out_w / 2, 1130 * k - lift), heading, font=fh, fill=c1, anchor="mm")
            if handle:
                _spaced(d, handle, fa, out_w / 2, 1218 * k - lift, c2, 3 * k)

        if back:                                        # a soft shadow keeps the text readable
            sh = Image.new("L", (out_w, out_h), 0)
            texts(ImageDraw.Draw(sh), 255, 255)
            sh = sh.filter(ImageFilter.GaussianBlur(14 * k)).point(lambda v: min(255, int(v * 1.3)))
            base.paste(Image.new("RGB", base.size, (0, 0, 0)), (0, 0), sh)
        texts(ImageDraw.Draw(base), self.CREAM, self.ACCENT)
        if im:
            # thin ring around the avatar
            ring = round(6 * k) + 1
            big = Image.new("L", (out_w * 2, out_h * 2), 0)
            bd = ImageDraw.Draw(big)
            rr = (self.d / 2 + ring * 2.2) * 2
            bd.ellipse((self.cx * 2 - rr, self.cy * 2 - rr, self.cx * 2 + rr, self.cy * 2 + rr), fill=255)
            rr -= ring * 2
            bd.ellipse((self.cx * 2 - rr, self.cy * 2 - rr, self.cx * 2 + rr, self.cy * 2 + rr), fill=0)
            base.paste(Image.new("RGB", base.size, self.CREAM), (0, 0), big.resize(base.size, Image.LANCZOS))
            # avatar: square crop of the picture; it stays still
            # the square crop stays inside the picture
            side = min(im.width * min(max(float(card["avatar_zoom"]), 0.05), 1.0), im.height)
            ax = min(max(im.width * float(card["avatar_x"]), side / 2), im.width - side / 2)
            ay = min(max(im.height * float(card["avatar_y"]), side / 2), im.height - side / 2)
            box = (ax - side / 2, ay - side / 2, ax + side / 2, ay + side / 2)
            av = im.resize((self.d, self.d), Image.LANCZOS, box=box)
            m = Image.new("L", (self.d * 4, self.d * 4), 0)
            ImageDraw.Draw(m).ellipse((0, 0, self.d * 4 - 1, self.d * 4 - 1), fill=255)
            base.paste(av, (self.cx - self.d // 2, self.cy - self.d // 2), m.resize((self.d, self.d), Image.LANCZOS))
        self.base = base

    def render(self, t):
        return self.base                                # a card is a still picture


# ---------------------------------------------------------------- slides

class Slide:
    def __init__(self, item, dur, settings, find):
        self.dur = dur
        z = item.get("zoom", "in")
        self.zoom = z if z in ("in", "out", "off") else ("in" if z else "off")
        # zooming out starts zoomed in by what the time on screen allows, and ends on the plain framing
        self.z0 = min(ZOOM_MAX, ZOOM_RATE * (dur + 0.5))
        cw, ch = round(W * SUPER), round(H * SUPER)
        month = month_name(item_month_key(item)) if settings.get("month_label", True) else ""
        self.frames = []
        for im, d in load_frames(find(item["name"])):
            canvas, top = compose(im, cw, ch, item.get("scale", 1), item.get("x", 0), item.get("y", 0))
            # the label is drawn at output size and added after the zoom, so it stays still
            label = label_layer(canvas.resize((W, H), Image.BILINEAR), month, 1.0, label_opts(settings)) if month else None
            self.frames.append((canvas, label, d))
        self.loop = sum(f[2] for f in self.frames)
        self._still = None

    def render(self, t):
        canvas, label, _ = self.frames[0]
        if self.loop:
            tt, acc = t % self.loop, 0
            for c, l, d in self.frames:
                acc += d
                if tt < acc:
                    canvas, label = c, l
                    break
        if self.zoom == "off":                  # same picture every frame: draw it once
            if self._still is None or self._still[0] is not canvas:
                still = canvas.resize((W, H), Image.LANCZOS)
                if label:
                    still.paste(label, (0, 0), label)
                self._still = (canvas, still)
            return self._still[1]
        if self.zoom == "out":
            z = 1 + max(self.z0 - ZOOM_RATE * max(t, 0), 0)
        else:
            z = 1 + min(ZOOM_RATE * max(t, 0), ZOOM_MAX)
        cw, ch = canvas.size
        bw, bh = cw / z, ch / z
        box = ((cw - bw) / 2, (ch - bh) / 2, (cw + bw) / 2, (ch + bh) / 2)
        frame = canvas.resize((W, H), Image.LANCZOS, box=box)
        if label:
            frame.paste(label, (0, 0), label)
        return frame


# ---------------------------------------------------------------- timeline

MIN_NORMAL = 0.15


def _live(cfg, has):
    return [i for i in cfg["items"] if i.get("include", True) and (has is None or has(i["name"]))]


def _card_seconds(cfg, key):
    card = cfg.get(key) or {}
    return float(card.get("duration", 2.0)) if card.get("enabled") else 0.0


def beat_seconds(cfg):
    """How long one beat of the music lasts."""
    return 60.0 / _bpm(cfg["settings"])


def item_seconds(cfg, it):
    """A drawing's time on screen: the one set by hand, else its number of beats."""
    return float(it["dur"]) if it.get("dur") else max(float(it.get("beats", DEFAULT_BEATS)) * beat_seconds(cfg), MIN_DUR)


def timeline(cfg, has=None):
    """[(kind, item, seconds)] in play order; kind is 'title', 'item' or 'end'."""
    out = []
    if cfg["title"].get("enabled"):
        out.append(("title", cfg["title"], _card_seconds(cfg, "title")))
    for it in ordered(_live(cfg, has)):
        out.append(("item", it, item_seconds(cfg, it)))
    if cfg["end"].get("enabled"):
        out.append(("end", cfg["end"], _card_seconds(cfg, "end")))
    return out


def total_seconds(cfg, has=None):
    tl = timeline(cfg, has)
    return sum(d for _, _, d in tl) + (TAIL if tl else 0)


def _place(tmp, out):
    """Move a finished file to its name; if that one is open in a player, use another."""
    for attempt in range(10):
        try:
            os.replace(tmp, out)
            return out
        except PermissionError:
            time.sleep(0.5)
    base, ext = os.path.splitext(out)
    alt = f"{base}_{time.strftime('%H%M%S')}{ext}"
    os.replace(tmp, alt)
    return alt


def render(project, cfg=None, progress=None, cancel=None, audio="auto"):
    """Render the reel and return the list of files written.
    audio: 'without' -> <name>.mp4 with a silent track; 'with' -> <name>_audio.mp4 with
    the project's music; 'both' -> the two; 'auto' -> 'with' when the project has music.
    The pictures are drawn once: the music version reuses the encoded video.
    progress(done_frames, total_frames); cancel is a threading.Event."""
    cfg = normalize(cfg) if cfg else project.load()
    s = cfg["settings"]
    tl = timeline(cfg, project.has)
    if not tl:
        raise ValueError("Nothing to render: add drawings, or switch on a title card.")
    music = project.audio_path(cfg)
    if audio == "auto":
        audio = "with" if music else "without"
    if not music:
        audio = "without"
    out = project.output(cfg)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part.mp4"
    starts, acc = [], 0.0
    for _, _, d in tl:
        starts.append(acc)
        acc += d
    total = acc + TAIL
    fade = float(s.get("fade", 0.4))

    def full(name):
        return load_frames(project.find(name))[0][0]

    def make(i):
        kind, obj, d = tl[i]
        return Slide(obj, d, s, project.find) if kind == "item" else Card(obj, full)

    n_frames = round(total * FPS)
    seconds = n_frames / FPS
    # a silent track: Instagram handles files with audio more reliably
    sound = ["-f", "lavfi", "-t", f"{seconds:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100"]
    ff = subprocess.Popen([
        "ffmpeg", "-y", "-loglevel", "error",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
        *sound,
        "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
        # easy to play and scrub in phone editors: a full picture every half
        # second, no B-frames, simple decoding
        "-g", "15", "-keyint_min", "15", "-sc_threshold", "0", "-bf", "0",
        "-tune", "fastdecode", "-level", "4.0", "-maxrate", "12M", "-bufsize", "12M",
        "-profile:v", "high", "-colorspace", "bt709", "-color_primaries", "bt709",
        "-color_trc", "bt709", "-c:a", "aac", "-b:a", "128k",
        "-movflags", "+faststart", tmp,
    ], stdin=subprocess.PIPE)

    i, prev, cur, nxt = 0, None, make(0), None
    try:
        for f in range(n_frames):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("cancelled")
            t = f / FPS
            while i + 1 < len(tl) and t >= starts[i + 1] - 1e-9:
                i += 1
                prev, cur, nxt = cur, (nxt or make(i)), None
            if nxt is None and i + 1 < len(tl):
                nxt = make(i + 1)
            local = t - starts[i]
            # a short drawing gets a short crossfade, so quick ones read as cuts
            fd = min(fade, 0.3 * min(tl[i][2], tl[i - 1][2])) if i > 0 else 0
            if tl[i][0] == "item" and not tl[i][1].get("fade", True):
                fd = 0                          # this drawing comes in on a hard cut
            if prev is not None and local < fd:
                frame = Image.blend(prev.render(tl[i - 1][2] + local), cur.render(local), local / fd)
            else:
                frame = cur.render(local)
            ff.stdin.write(frame.tobytes())
            if progress:
                progress(f + 1, n_frames)
    except BaseException:
        try:
            ff.stdin.close()
        except OSError:
            pass
        ff.wait()
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    ff.stdin.close()
    if ff.wait():
        raise RuntimeError("ffmpeg failed")
    done = []
    try:
        if audio in ("with", "both"):
            # same pictures, the music in place of the silence: from its start, cut to the
            # reel's length, faded out if asked
            out_fade = min(max(float(s.get("audio_fade", 0.6)), 0.0), seconds)
            try:
                a0 = float(s.get("audio_start") or 0)
            except (TypeError, ValueError):
                a0 = 0.0
            chain = "[1:a]aresample=44100"
            if a0 > 0:          # skip the beginning of the track
                chain += f",atrim=start={a0:.3f},asetpts=PTS-STARTPTS"
            elif a0 < 0:        # silence first
                chain += f",adelay={round(-a0 * 1000)}:all=1"
            chain += f",apad,atrim=0:{seconds:.3f}"
            if out_fade > 0:
                chain += f",afade=t=out:st={seconds - out_fade:.3f}:d={out_fade:.3f}"
            with_music = project.output(cfg, audio=True)
            tmp2 = with_music + ".part.mp4"
            mux = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", tmp, "-i", music,
                                  "-filter_complex", chain + "[a]", "-map", "0:v", "-map", "[a]",
                                  "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", tmp2])
            if mux.returncode:
                if os.path.exists(tmp2):
                    os.remove(tmp2)
                raise RuntimeError("ffmpeg could not add the music (is the audio file readable?)")
            done.append(_place(tmp2, with_music))
        if audio in ("without", "both"):
            done.insert(0, _place(tmp, out))
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    return done


if __name__ == "__main__":
    import sys
    if len(sys.argv) < 2:
        sys.exit("usage: python reel_render.py <project folder>")
    proj = Project(sys.argv[1])
    conf = proj.load()
    print(f"{len(timeline(conf, proj.has))} slides, {total_seconds(conf, proj.has):.1f} s")

    def show(done, n):
        if done % 150 == 0 or done == n:
            print(f"  {100 * done // n}%", flush=True)

    print("\n".join(render(proj, conf, show)))
