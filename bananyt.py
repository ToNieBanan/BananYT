#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BananYT — super nagrywacz ekranu z animowanym outro na YouTube.

Nagrywa ekran do MP4 (bez żadnych znaków na nagraniu), bindy globalne
start / pauza / wznowienie / stop, a po stopie dokleja na końcu filmu
5-sekundową animację outro z grafiką kanału, nickiem i zaznaczonymi
elementami (subskrybuj, like, dzwoneczek, komentarz, udostępnij).

Self-test: python bananyt.py --self-test
"""
import json
import math
import os
import queue
import subprocess
import sys
import threading
import time
import traceback
import wave
from datetime import datetime
from pathlib import Path

APP_NAME = "BananYT"
VERSION = "3.0 beta"
FPS = 30
OUTRO_SECONDS = 5

BG = "#0d1026"
CARD = "#1d2147"
EDGE = "#343a75"
BUTTON = "#2b3168"
ACCENT = "#ffd21f"
RED = "#ff2e4d"
GREEN = "#2fe08a"
FG = "#ffffff"
MUTED = "#b9bdf0"

OUTRO_ELEMENTS = [
    ("sub", "Subskrybuj"),
    ("like", "Like"),
    ("bell", "Dzwoneczek"),
    ("comment", "Komentarz"),
    ("share", "Udostępnij"),
]

BIND_ACTIONS = [
    ("start", "Start nagrywania"),
    ("pause", "Pauza"),
    ("resume", "Wznowienie"),
    ("stop", "Stop"),
]

DEFAULT_SETTINGS = {
    "binds": {"start": "F9", "pause": "F10", "resume": "F11", "stop": "F12"},
    "nick": "",
    "channel_image": "",
    "outro_enabled": True,
    "outro_elements": {"sub": True, "like": True, "bell": True,
                       "comment": False, "share": False},
    "microphone": True,
    "voice_cleanup": True,
}


def app_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource_path(name):
    """Plik dołączony do programu (ikona PNG/ICO).

    W exe PyInstaller wypakowuje --add-data do folderu tymczasowego
    sys._MEIPASS, a nie obok exe, więc szukamy najpierw tam,
    potem obok programu / skryptu.
    """
    candidates = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / name)
    candidates.append(app_dir() / name)
    candidates.append(Path(__file__).resolve().parent / name)
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return candidates[0]


def settings_path():
    base = os.environ.get("APPDATA") or str(Path.home() / ".config")
    folder = Path(base) / APP_NAME
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "ustawienia.json"


def load_settings(path=None):
    path = path or settings_path()
    data = json.loads(json.dumps(DEFAULT_SETTINGS))
    try:
        saved = json.loads(Path(path).read_text(encoding="utf-8"))
        for key, value in saved.items():
            if isinstance(value, dict) and isinstance(data.get(key), dict):
                data[key].update(value)
            else:
                data[key] = value
    except Exception:
        pass
    return data


def save_settings(settings, path=None):
    path = path or settings_path()
    Path(path).write_text(json.dumps(settings, ensure_ascii=False, indent=2),
                           encoding="utf-8")


def log(message):
    try:
        with open(app_dir() / "bananyt-log.txt", "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
    except Exception:
        pass


# ---------------------------------------------------------------- bindy
VK_SPECIAL = {
    "space": 0x20, "return": 0x0D, "escape": 0x1B, "tab": 0x09,
    "backspace": 0x08, "delete": 0x2E, "insert": 0x2D, "home": 0x24,
    "end": 0x23, "prior": 0x21, "next": 0x22, "left": 0x25, "up": 0x26,
    "right": 0x27, "down": 0x28, "shift_l": 0xA0, "shift_r": 0xA1,
    "control_l": 0xA2, "control_r": 0xA3, "alt_l": 0xA4, "alt_r": 0xA5,
    "minus": 0xBD, "equal": 0xBB, "bracketleft": 0xDB, "bracketright": 0xDD,
    "semicolon": 0xBA, "apostrophe": 0xDE, "comma": 0xBC, "period": 0xBE,
    "slash": 0xBF, "backslash": 0xDC, "grave": 0xC0,
}


def key_to_vk(name):
    """Nazwa klawisza (np. F9, A, 5, space) -> kod wirtualny Windows."""
    if not name:
        return None
    low = str(name).lower()
    if low in VK_SPECIAL:
        return VK_SPECIAL[low]
    if len(low) >= 2 and low[0] == "f" and low[1:].isdigit():
        num = int(low[1:])
        if 1 <= num <= 24:
            return 0x70 + num - 1
    if len(name) == 1 and name.isalnum():
        return ord(name.upper())
    return None


def pretty_key(name):
    names = {"space": "Spacja", "return": "Enter", "escape": "Esc",
             "prior": "PageUp", "next": "PageDown"}
    return names.get(str(name).lower(), str(name).upper() if len(str(name)) == 1 else str(name))


def bind_conflict(binds, action, key):
    """Inna akcja używająca tego samego klawisza albo None."""
    vk = key_to_vk(key)
    if vk is None:
        return None
    for other, other_key in binds.items():
        if other != action and key_to_vk(other_key) == vk:
            return other
    return None


# ---------------------------------------------------------------- overlay
# Mała tabelka w prawym górnym rogu: Mateusz widzi ją w grze (prześwituje,
# widać przez nią np. trawę), ale na nagraniu jej nie ma. Na Windows
# 10 2004+ robi to SetWindowDisplayAffinity z WDA_EXCLUDEFROMCAPTURE:
# okno jest wykluczone z przechwytywania ekranu (też DXGI), jakby nie istniało.
WDA_EXCLUDEFROMCAPTURE = 0x11
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
GWL_EXSTYLE = -20


def format_elapsed(seconds):
    secs = max(0, int(seconds))
    if secs >= 3600:
        return f"{secs // 3600}:{secs % 3600 // 60:02d}:{secs % 60:02d}"
    return f"{secs // 60:02d}:{secs % 60:02d}"


def overlay_binds_line(state, binds):
    """Małe literki pod statusem: aktualnie ustawione bindy."""
    binds = binds or {}
    def key(action, default):
        return pretty_key(binds.get(action, default))
    if state in ("recording", "paused"):
        return (f"{key('pause', 'F10')} pauza • {key('resume', 'F11')} wznów"
                f" • {key('stop', 'F12')} stop")
    if state == "finished":
        return f"{key('start', 'F9')} start"
    return ""


def overlay_text(state, elapsed, binds, blink_on=True):
    """(główny napis, małe bindy) tabelki overlay dla danego stanu."""
    if state == "recording":
        dot = "●" if blink_on else "○"
        main = f"{dot} Nagrywanie {format_elapsed(elapsed)}"
    elif state == "paused":
        main = f"⏸ Pauza {format_elapsed(elapsed)}"
    elif state == "finishing":
        main = "⏳ Kończę film…"
    elif state == "finished":
        main = "✅ Zakończono"
    elif state == "error":
        main = "❌ Błąd nagrywania"
    else:
        main = ""
    return main, overlay_binds_line(state, binds)


def exclude_window_from_capture(hwnd):
    """Wyklucz okno z nagrywania (WDA_EXCLUDEFROMCAPTURE). True = działa."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.SetWindowDisplayAffinity.restype = ctypes.c_int
        return bool(user32.SetWindowDisplayAffinity(
            ctypes.c_void_p(hwnd), WDA_EXCLUDEFROMCAPTURE))
    except Exception:
        return False


def make_overlay_click_through(hwnd):
    """Overlay nie łapie kliknięć i nie zabiera fokusu grze."""
    if sys.platform != "win32" or not hwnd:
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        get_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        set_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        style = get_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE)
        style |= (WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW
                  | WS_EX_LAYERED | WS_EX_NOACTIVATE)
        set_long(ctypes.c_void_p(hwnd), GWL_EXSTYLE, style)
        return True
    except Exception:
        return False


class GlobalBinds(threading.Thread):
    """Globalne bindy przez GetAsyncKeyState (Windows), działają wszędzie."""

    def __init__(self, get_binds, on_action, is_capturing=None):
        super().__init__(daemon=True)
        self.get_binds = get_binds
        self.on_action = on_action
        self.is_capturing = is_capturing or (lambda: False)
        self.running = True
        self._down = {}

    def run(self):
        if sys.platform != "win32":
            return
        import ctypes
        user32 = ctypes.windll.user32
        while self.running:
            binds = self.get_binds()
            capturing = self.is_capturing()
            for action, key in binds.items():
                vk = key_to_vk(key)
                if vk is None:
                    continue
                pressed = bool(user32.GetAsyncKeyState(vk) & 0x8000)
                # Podczas ustawiania nowego binda klawisz ma tylko się
                # zapisać, a nie od razu startować/stopować nagrywanie.
                if pressed and not self._down.get(action) and not capturing:
                    self.on_action(action)
                self._down[action] = pressed
            time.sleep(0.03)


# ---------------------------------------------------------------- outro
def _font(size, bold=True):
    from PIL import ImageFont
    candidates = []
    if sys.platform == "win32":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        candidates += [os.path.join(windir, "Fonts", "segoeuib.ttf" if bold else "segoeui.ttf"),
                       os.path.join(windir, "Fonts", "arialbd.ttf" if bold else "arial.ttf")]
    candidates += ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
                   else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, int(size))
            except Exception:
                pass
    return ImageFont.load_default()


def _ease_out_back(x):
    x = min(1.0, max(0.0, x))
    c = 1.70158
    return 1 + (c + 1) * (x - 1) ** 3 + c * (x - 1) ** 2


def _ease_out(x):
    x = min(1.0, max(0.0, x))
    return 1 - (1 - x) ** 3


def _circle_image(path, size):
    from PIL import Image, ImageDraw
    img = None
    if path and os.path.exists(path):
        try:
            img = Image.open(path).convert("RGB")
        except Exception:
            img = None
    if img is None:  # domyślna grafika: banan na żółtym tle
        img = Image.new("RGB", (400, 400), (255, 210, 31))
        draw = ImageDraw.Draw(img)
        draw.arc([70, 60, 330, 340], start=300, end=170, fill=(255, 190, 0), width=70)
        draw.arc([70, 60, 330, 340], start=300, end=170, fill=(255, 225, 90), width=40)
        draw.ellipse([285, 35, 330, 85], fill=(46, 160, 67))
    side = min(img.size)
    img = img.crop(((img.width - side) // 2, (img.height - side) // 2,
                    (img.width + side) // 2, (img.height + side) // 2))
    img = img.resize((size, size), Image.LANCZOS)
    mask = Image.new("L", (size, size), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, size, size], fill=255)
    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out


def _draw_icon(draw, kind, cx, cy, r, color):
    """Proste ikonki rysowane kształtami (bez emoji)."""
    if kind == "sub":  # trójkąt play
        draw.polygon([(cx - r * 0.45, cy - r * 0.6), (cx - r * 0.45, cy + r * 0.6),
                      (cx + r * 0.65, cy)], fill=color)
    elif kind == "like":  # serce
        draw.ellipse([cx - r * 0.85, cy - r * 0.75, cx - r * 0.05, cy + r * 0.05], fill=color)
        draw.ellipse([cx + r * 0.05, cy - r * 0.75, cx + r * 0.85, cy + r * 0.05], fill=color)
        draw.polygon([(cx - r * 0.8, cy - r * 0.1), (cx + r * 0.8, cy - r * 0.1),
                      (cx, cy + r * 0.9)], fill=color)
    elif kind == "bell":
        draw.pieslice([cx - r * 0.65, cy - r * 0.95, cx + r * 0.65, cy + r * 0.45],
                      start=180, end=360, fill=color)
        draw.rectangle([cx - r * 0.65, cy - r * 0.3, cx + r * 0.65, cy + r * 0.45], fill=color)
        draw.polygon([(cx - r * 0.9, cy + r * 0.65), (cx + r * 0.9, cy + r * 0.65),
                      (cx + r * 0.55, cy + r * 0.35), (cx - r * 0.55, cy + r * 0.35)], fill=color)
        draw.ellipse([cx - r * 0.22, cy + r * 0.68, cx + r * 0.22, cy + r * 1.05], fill=color)
        draw.ellipse([cx - r * 0.14, cy - r * 1.1, cx + r * 0.14, cy - r * 0.82], fill=color)
    elif kind == "comment":
        draw.rounded_rectangle([cx - r * 0.9, cy - r * 0.7, cx + r * 0.9, cy + r * 0.45],
                               radius=r * 0.35, fill=color)
        draw.polygon([(cx - r * 0.45, cy + r * 0.4), (cx - r * 0.1, cy + r * 0.4),
                      (cx - r * 0.5, cy + r * 0.95)], fill=color)
        for dx in (-0.42, 0.0, 0.42):
            draw.ellipse([cx + dx * r - r * 0.13, cy - r * 0.25,
                          cx + dx * r + r * 0.13, cy + r * 0.01], fill=(20, 22, 55))
    elif kind == "share":
        draw.polygon([(cx + r * 0.15, cy - r * 0.95), (cx + r * 0.95, cy - r * 0.15),
                      (cx + r * 0.15, cy - r * 0.15)], fill=color)
        draw.rectangle([cx - r * 0.05, cy - r * 0.45, cx + r * 0.35, cy - r * 0.1], fill=color)
        draw.arc([cx - r * 0.95, cy - r * 0.55, cx + r * 0.35, cy + r * 0.95],
                 start=90, end=270, fill=color, width=max(3, int(r * 0.34)))


def outro_frame(t, width, height, nick, channel_image, elements):
    """Jedna klatka outro w czasie t (0..5 s). Zwraca numpy RGB."""
    import numpy as np
    from PIL import Image, ImageDraw

    w, h = width, height
    # tło: granatowy gradient z żółtą poświatą
    top = np.array([13, 16, 38], dtype=float)
    bottom = np.array([38, 20, 74], dtype=float)
    grad = np.linspace(0, 1, h)[:, None, None]
    frame = (top * (1 - grad) + bottom * grad).astype(np.uint8)
    frame = np.repeat(frame, w, axis=1)
    img = Image.fromarray(frame, "RGB").convert("RGBA")
    draw = ImageDraw.Draw(img, "RGBA")
    unit = min(w, h) / 720.0
    cx = w // 2

    # unoszące się kółka w tle
    for i in range(14):
        seed = i * 137.5
        bx = (seed * 7.3) % w
        by = h - ((seed + t * (26 + i * 4)) % (h + 80)) + 40
        r = (5 + (i % 4) * 4) * unit
        draw.ellipse([bx - r, by - r, bx + r, by + r], fill=(255, 210, 31, 46))

    # grafika kanału wylatuje z dołu z odbiciem
    logo_size = int(250 * unit)
    p = _ease_out_back(t / 0.9)
    logo_y = int(h * 0.30 - (1 - p) * h * 0.75)
    ring_r = logo_size // 2 + int(10 * unit + 4 * unit * math.sin(t * 4))
    draw.ellipse([cx - ring_r, logo_y - ring_r, cx + ring_r, logo_y + ring_r],
                 outline=(255, 210, 31, 255), width=max(3, int(7 * unit)))
    logo = _circle_image(channel_image, logo_size)
    img.alpha_composite(logo, (cx - logo_size // 2, logo_y - logo_size // 2))
    draw = ImageDraw.Draw(img, "RGBA")

    # nick wjeżdża spod logo
    p2 = _ease_out((t - 0.45) / 0.6)
    if p2 > 0:
        nick_text = nick.strip() or "Mój kanał"
        f_nick = _font(64 * unit)
        tw = draw.textlength(nick_text, font=f_nick)
        ny = h * 0.30 + logo_size / 2 + 34 * unit + (1 - p2) * 60 * unit
        draw.text((cx - tw / 2, ny), nick_text, font=f_nick,
                  fill=(255, 255, 255, int(255 * p2)))
        # napis główny
        p3 = _ease_out((t - 0.85) / 0.6)
        if p3 > 0:
            main = "Subskrybuj po więcej!"
            f_main = _font(52 * unit)
            tw = draw.textlength(main, font=f_main)
            my = ny + 92 * unit
            draw.rounded_rectangle([cx - tw / 2 - 34 * unit, my - 14 * unit,
                                    cx + tw / 2 + 34 * unit, my + 78 * unit],
                                   radius=34 * unit, fill=(255, 46, 77, int(255 * p3)))
            draw.text((cx - tw / 2, my), main, font=f_main,
                      fill=(255, 255, 255, int(255 * p3)))

    # zaznaczone elementy wyskakują po kolei na dole
    chosen = [(k, label) for k, label in OUTRO_ELEMENTS if elements.get(k)]
    if chosen:
        slot = min(230 * unit, (w * 0.92) / len(chosen))
        start_x = cx - slot * (len(chosen) - 1) / 2
        base_y = h - 118 * unit
        colors = {"sub": (255, 46, 77), "like": (255, 90, 140),
                  "bell": (255, 190, 0), "comment": (70, 180, 255),
                  "share": (47, 224, 138)}
        for i, (kind, label) in enumerate(chosen):
            p = _ease_out_back((t - 1.6 - i * 0.28) / 0.55)
            if p <= 0.01:
                continue
            ex = start_x + i * slot
            ey = base_y - (1 - p) * 80 * unit + math.sin(t * 3 + i) * 4 * unit
            r = 44 * unit * (0.6 + 0.4 * p)
            draw.ellipse([ex - r, ey - r, ex + r, ey + r],
                         fill=colors[kind] + (255,))
            _draw_icon(draw, kind, ex, ey, r * 0.62, (255, 255, 255))
            f_lab = _font(30 * unit)
            tw = draw.textlength(label, font=f_lab)
            draw.text((ex - tw / 2, ey + r + 10 * unit), label, font=f_lab,
                      fill=(255, 255, 255, int(255 * min(1, p))))
    return np.asarray(img.convert("RGB"))


# ---------------------------------------------------------------- nagrywanie
def no_window_creationflags():
    """CREATE_NO_WINDOW na Windows: ffmpeg nie pokazuje czarnego okienka."""
    if sys.platform == "win32":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def build_ffmpeg_command(ffmpeg, output_path, width, height, fps=FPS):
    """Komenda enkodera: surowe klatki RGB na stdin, lekki H.264 na wyjściu.

    Własny subprocess zamiast imageio.get_writer, bo imageio odpala ffmpeg
    bez CREATE_NO_WINDOW i w okienkowym exe wyskakiwało czarne okienko
    konsoli w rogu ekranu. ultrafast/zerolatency/crf 23, żeby enkoder
    zostawiał jak najwięcej mocy Minecraftowi.
    """
    return [str(ffmpeg), "-y",
            "-f", "rawvideo", "-pix_fmt", "rgb24",
            "-s", f"{width}x{height}", "-r", str(fps), "-i", "-",
            "-an", "-c:v", "libx264", "-preset", "ultrafast",
            "-tune", "zerolatency", "-crf", "23",
            "-pix_fmt", "yuv420p", "-r", str(fps),
            "-movflags", "+faststart", str(output_path)]


class FFmpegWriter:
    """Zapis klatek do MP4 przez ffmpeg, bez czarnego okienka konsoli."""

    def __init__(self, output_path, width, height, fps=FPS):
        import imageio_ffmpeg
        self._size = (width, height)
        cmd = build_ffmpeg_command(imageio_ffmpeg.get_ffmpeg_exe(),
                                   output_path, width, height, fps)
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=no_window_creationflags())

    def append_data(self, frame):
        import numpy as np
        arr = np.ascontiguousarray(frame, dtype=np.uint8)
        if arr.shape[1] != self._size[0] or arr.shape[0] != self._size[1]:
            from PIL import Image
            arr = np.asarray(Image.fromarray(arr).resize(self._size))
        try:
            self._proc.stdin.write(arr.tobytes())
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("enkoder ffmpeg się zamknął") from exc

    def close(self):
        if self._proc is None:
            return
        try:
            if self._proc.stdin:
                self._proc.stdin.close()
            self._proc.wait(timeout=60)
        except Exception:
            try:
                self._proc.kill()
            except Exception:
                pass
        self._proc = None


def clean_voice(samples, sample_rate):
    """Tłumienie odgłosów w tle: zostaje najgłośniejszy głos (Mateusza).

    Ktoś gadający w tle jest ciszej niż głos przy mikrofonie, więc:
    1) denoise spektralny (STFT) zdejmuje stały szum pokoju/klawiatury,
       widmo szumu szacowane z najcichszych fragmentów nagrania,
    2) adaptacyjna bramka szumów przepuszcza tylko fragmenty bliskie
       najgłośniejszemu głosowi, resztę ścina o ok. 30 dB (z hangoverem,
       żeby nie ucinać końcówek słów),
    3) normalizacja głośności głosu z limiterem.

    Zwraca (próbki int16 mono, statystyki do logu). Czysty numpy, bez
    dodatkowych zależności, działa po stopie, więc nie obciąża gry.
    """
    import numpy as np
    x = np.asarray(samples, dtype=np.float32).reshape(-1) / 32768.0
    stats = {"gated_percent": 0.0, "threshold_db": None}
    if x.size < sample_rate // 4 or not np.any(np.abs(x) > 1e-5):
        return np.asarray(samples, dtype=np.int16).reshape(-1, 1), stats

    # --- 1) denoise spektralny, kawałkami ---
    # Całe widmo długiego nagrania naraz zjadałoby gigabajty RAM i na
    # słabszym komputerze czyszczenie mogłoby odpuścić. Liczymy więc
    # po 30 s z sekundą kontekstu z każdej strony; bramka niżej nadal
    # patrzy na całe nagranie, więc próg jest jeden dla całego filmu.
    def denoise_segment(segment):
        win, hop = 1024, 256
        window = np.hanning(win)
        padded = np.pad(segment, win // 2, mode="reflect")
        frames = np.lib.stride_tricks.sliding_window_view(padded, win)[::hop]
        spectrum = np.fft.rfft(frames * window, axis=1)
        magnitude = np.abs(spectrum)
        frame_rms = np.sqrt(np.mean(frames ** 2, axis=1) + 1e-12)
        quiet = frame_rms <= np.percentile(frame_rms, 20)
        noise_mag = np.median(magnitude[quiet], axis=0) if quiet.any() \
            else np.median(magnitude, axis=0)
        gain = np.maximum(1.0 - 1.6 * noise_mag / (magnitude + 1e-9), 0.07)
        # wygładzenie wzmocnienia w czasie i częstotliwości (mniej artefaktów)
        gain = (np.roll(gain, 1, axis=0) + 2 * gain
                + np.roll(gain, -1, axis=0)) / 4
        gain = (np.roll(gain, 1, axis=1) + 2 * gain
                + np.roll(gain, -1, axis=1)) / 4
        freqs = np.fft.rfftfreq(win, 1.0 / sample_rate)
        gain[:, freqs < 70] *= 0.1      # dudnienie, stukanie biurka
        gain[:, freqs > 9000] *= 0.3    # syki poza pasmem głosu
        cleaned_frames = np.fft.irfft(spectrum * gain, n=win, axis=1) * window
        out = np.zeros(len(padded))
        norm = np.zeros(len(padded))
        for i, frame in enumerate(cleaned_frames):
            start = i * hop
            out[start:start + win] += frame
            norm[start:start + win] += window ** 2
        result = (out / np.maximum(norm, 1e-9))[win // 2:win // 2 + len(segment)]
        return result.astype(np.float32)

    chunk = int(sample_rate * 30)
    context = int(sample_rate)
    if len(x) <= chunk + 2 * context:
        y = denoise_segment(x)
    else:
        y = np.empty(len(x), dtype=np.float32)
        for start in range(0, len(x), chunk):
            end = min(len(x), start + chunk)
            lo = max(0, start - context)
            hi = min(len(x), end + context)
            cleaned = denoise_segment(x[lo:hi])
            y[start:end] = cleaned[start - lo:end - lo]
    del x

    # --- 2) bramka na najgłośniejszy głos ---
    hop2 = max(1, sample_rate // 100)          # ramka co 10 ms
    n_frames = max(1, len(y) // hop2)
    blocks = y[:n_frames * hop2].reshape(n_frames, hop2)
    rms_db = 20 * np.log10(np.sqrt(np.mean(blocks ** 2, axis=1)) + 1e-9)
    noise_db = float(np.percentile(rms_db, 10))
    loud_db = float(np.percentile(rms_db, 95))
    threshold_db = min(max(noise_db + 12.0, loud_db - 16.0), loud_db - 8.0)
    stats["threshold_db"] = round(threshold_db, 1)
    above = rms_db >= threshold_db
    # hangover 200 ms: nie ucinamy końcówek słów Mateusza
    hang = np.convolve(above.astype(np.int32), np.ones(41, dtype=np.int32),
                       mode="same") > 0
    # miękkie przejście: pełne przejście powyżej progu, -30 dB poniżej
    t = np.clip((rms_db - (threshold_db - 6.0)) / 6.0, 0.0, 1.0)
    target = 0.03 + 0.97 * (t * t * (3 - 2 * t))
    target = np.where(hang, np.maximum(target, 0.85), target)
    # obwiednia: szybkie otwarcie, wolne zamykanie (bez trzasków)
    envelope = np.empty_like(target)
    level = target[0]
    for i, goal in enumerate(target):
        step = 0.5 if goal > level else 0.06
        level += (goal - level) * step
        envelope[i] = level
    stats["gated_percent"] = round(float(np.mean(envelope < 0.2) * 100), 1)
    # mnożymy w miejscu po kawałku obwiedni, bez kopii całego nagrania
    gate = np.repeat(envelope.astype(np.float32), hop2)
    y[:len(gate)] *= gate[:len(y)]
    if len(gate) < len(y):
        y[len(gate):] *= gate[-1]

    # --- 3) normalizacja głosu + limiter, też w miejscu ---
    peak = float(np.max(np.abs(y)))
    if peak > 1e-5:
        y *= np.float32(min(0.89 / peak, 4.0))
    y *= np.float32(1.15)
    np.tanh(y, out=y)
    y *= np.float32(0.95 / np.tanh(1.15))
    out = np.clip(np.round(y * 32767), -32768, 32767).astype(np.int16)
    return out.reshape(-1, 1), stats


class Recorder:
    def __init__(self, on_status):
        self.on_status = on_status
        self.state = "idle"  # idle | recording | paused | finishing
        self.frames_written = 0
        self.started_at = None
        self.paused_total = 0.0
        self._pause_started = None
        self._queue = queue.Queue(maxsize=120)
        self._stop_flag = threading.Event()
        self._writer = None
        self._size = (0, 0)
        self._audio_chunks = []
        self._audio_stream = None
        self._audio_rate = 44100
        self._voice_cleanup = True
        self.output_path = None
        self._temp_video = None
        self._camera = None
        self._capture_backend = "mss"
        self._pending_frame = None
        self.frames_dropped = 0
        self._last_written_frame = None
        self._target_frames = 0

    @property
    def elapsed(self):
        if not self.started_at:
            return 0.0
        end = self._pause_started or time.time()
        return max(0.0, end - self.started_at - self.paused_total)

    def _open_capture(self):
        """DXGI (dxcam) na Windows, mss jako awaryjny.

        mss na Windows kopiuje ekran przez GDI/BitBlt. Przy pełnoekranowej
        grze GPU (np. Minecraft) BitBlt potrafi zwracać w kółko tę samą
        pierwszą klatkę: film ma 30 fps, ale obraz stoi w miejscu aż do
        outro. Desktop Duplication (DXGI) widzi prawdziwe klatki gry.
        """
        if sys.platform == "win32":
            try:
                import dxcam
                camera = dxcam.create(output_color="RGB", max_buffer_len=120)
                camera.start(target_fps=FPS, video_mode=True)
                first = camera.get_latest_frame()
                if first is None or getattr(first, "ndim", 0) != 3:
                    raise RuntimeError("dxcam nie zwrócił klatki")
                height, width = first.shape[:2]
                width -= width % 2
                height -= height % 2
                self._camera = camera
                self._capture_backend = "dxgi"
                self._pending_frame = first[:height, :width].copy()
                return width, height
            except Exception as exc:
                log(f"DXGI niedostępne, przełączam na mss: {exc}")
                try:
                    if 'camera' in locals() and camera is not None:
                        camera.stop()
                except Exception:
                    pass
                self._camera = None
        import mss
        with mss.mss() as sct:
            monitor = sct.monitors[1]
        width = monitor["width"] - monitor["width"] % 2
        height = monitor["height"] - monitor["height"] % 2
        self._monitor = dict(monitor, width=width, height=height)
        self._capture_backend = "mss"
        self._pending_frame = None
        return width, height

    def _enqueue(self, frame):
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            # Przy przeciążeniu wyrzucamy najstarszą klatkę, nie najnowszą,
            # żeby film nie zostawał w tyle za grą.
            try:
                self._queue.get_nowait()
            except queue.Empty:
                pass
            self.frames_dropped += 1
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                pass

    def start(self, output_path, use_microphone=True, voice_cleanup=True):
        self._voice_cleanup = voice_cleanup
        self.output_path = Path(output_path)
        self.output_path.parent.mkdir(parents=True, exist_ok=True)
        self._temp_video = self.output_path.with_suffix(".tmp.mp4")
        while not self._queue.empty():
            self._queue.get_nowait()
        width, height = self._open_capture()
        self._size = (width, height)
        # Własny enkoder ffmpeg bez czarnego okienka konsoli, lekki
        # ultrafast, żeby Minecraft miał jak najwięcej mocy.
        self._writer = FFmpegWriter(self._temp_video, width, height, FPS)
        self.frames_written = 0
        self.frames_dropped = 0
        self._last_written_frame = None
        self._target_frames = 0
        self.paused_total = 0.0
        self._pause_started = None
        self._stop_flag.clear()
        self._audio_chunks = []
        if use_microphone:
            self._start_microphone()
        self.state = "recording"
        self.started_at = time.time()
        self._capture_thread = threading.Thread(
            target=self._capture_loop, daemon=True)
        self._write_thread = threading.Thread(
            target=self._write_loop, daemon=True)
        self._capture_thread.start()
        self._write_thread.start()
        log(f"Start nagrywania {width}x{height} ({self._capture_backend}) "
            f"-> {self.output_path}")

    def _start_microphone(self):
        try:
            import sounddevice as sd
            info = sd.query_devices(kind="input")
            self._audio_rate = int(info.get("default_samplerate") or 44100)

            def callback(indata, frames, time_info, status):
                if self.state == "recording":
                    self._audio_chunks.append(indata.copy())

            self._audio_stream = sd.InputStream(
                samplerate=self._audio_rate, channels=1, dtype="int16",
                callback=callback)
            self._audio_stream.start()
        except Exception as exc:
            self._audio_stream = None
            log(f"Mikrofon niedostępny, nagrywam bez dźwięku: {exc}")

    def _capture_loop(self):
        """Przechwytuj dokładnie FPS klatek na sekundę czasu nagrania.

        Nie wolno polegać na samym dxcam: w video_mode get_latest_frame()
        potrafi zwracać tę samą najnowszą klatkę natychmiast, bez czekania.
        Poprzednia pętla brała wtedy setki klatek na sekundę, a ffmpeg
        oznaczał każdą jako 1/30 s, więc film odtwarzał się za szybko.

        Każda klatka dostaje numer wynikający z czasu aktywnego nagrywania
        (bez pauz). Gdy komputer zgubi klatki, numer przeskakuje, a wątek
        zapisu powtarza poprzednią klatkę. Dzięki temu długość filmu nadal
        zgadza się z czasem rzeczywistym i dźwiękiem.
        """
        import numpy as np
        width, height = self._size
        interval = 1.0 / FPS
        active_started = time.monotonic()
        next_deadline = active_started
        last_index = -1
        pause_started = None
        sct = None
        try:
            if self._capture_backend != "dxgi" or self._camera is None:
                import mss
                sct = mss.mss()
            while not self._stop_flag.is_set():
                now = time.monotonic()
                if self.state == "paused":
                    if pause_started is None:
                        pause_started = now
                    self._stop_flag.wait(0.01)
                    continue
                if pause_started is not None:
                    # Pauza nie istnieje na filmie: przesuwamy całą oś czasu.
                    paused_for = now - pause_started
                    active_started += paused_for
                    next_deadline += paused_for
                    pause_started = None
                    now = time.monotonic()
                if now < next_deadline:
                    self._stop_flag.wait(min(next_deadline - now, 0.01))
                    continue

                if self._pending_frame is not None:
                    frame = self._pending_frame
                    self._pending_frame = None
                elif sct is None:
                    raw = self._camera.get_latest_frame()
                    if raw is None:
                        self._stop_flag.wait(0.005)
                        continue
                    frame = np.ascontiguousarray(raw[:height, :width, :3])
                else:
                    shot = sct.grab(self._monitor)
                    frame = np.ascontiguousarray(
                        np.asarray(shot)[:, :, :3][:, :, ::-1])  # BGRA -> RGB

                captured_at = time.monotonic()
                frame_index = int((captured_at - active_started) * FPS)
                frame_index = max(last_index + 1, frame_index)
                self._enqueue((frame_index, frame))
                last_index = frame_index
                # Następny termin licz od osi czasu, nie od końca pobrania.
                # Przy opóźnieniu nie robimy serii klatek naraz: pominięte
                # numery uzupełni wątek zapisu powtórką poprzedniej klatki.
                next_deadline = active_started + (frame_index + 1) * interval
        except Exception:
            if not self._stop_flag.is_set():
                log("Błąd przechwytywania:\n" + traceback.format_exc())
        finally:
            if sct is not None:
                try:
                    sct.close()
                except Exception:
                    pass

    def _write_loop(self):
        expected_index = 0
        while not self._stop_flag.is_set() or not self._queue.empty():
            try:
                frame_index, frame = self._queue.get(timeout=0.2)
            except queue.Empty:
                continue
            # Zgubione/opóźnione klatki zastępujemy powtórką poprzedniej,
            # zamiast skracać film i przyspieszać odtwarzanie.
            while expected_index < frame_index \
                    and self._last_written_frame is not None:
                self._writer.append_data(self._last_written_frame)
                self.frames_written += 1
                expected_index += 1
            self._writer.append_data(frame)
            self.frames_written += 1
            expected_index = max(expected_index, frame_index + 1)
            self._last_written_frame = frame

    def pause(self):
        if self.state == "recording":
            self.state = "paused"
            self._pause_started = time.time()

    def resume(self):
        if self.state == "paused":
            self.paused_total += time.time() - self._pause_started
            self._pause_started = None
            self.state = "recording"

    def stop(self, settings, done_callback):
        """Stop + outro + dźwięk w wątku roboczym; done_callback(ścieżka|błąd)."""
        if self.state not in ("recording", "paused"):
            return
        self._target_frames = max(1, round(self.elapsed * FPS))
        self.state = "finishing"
        threading.Thread(target=self._finish, args=(settings, done_callback),
                         daemon=True).start()

    def _finish(self, settings, done_callback):
        try:
            self._stop_flag.set()
            if self._camera is not None:
                try:
                    self._camera.stop()
                except Exception:
                    pass
            # Poczekaj, aż wątki nagrywania naprawdę skończą pisać klatki.
            # Dopiero potem doklejaj outro, żeby dwa wątki nie pisały do
            # tego samego pliku MP4 naraz.
            for thread in (getattr(self, "_capture_thread", None),
                           getattr(self, "_write_thread", None)):
                if thread is not None:
                    thread.join(timeout=30)
            if self._audio_stream is not None:
                try:
                    self._audio_stream.stop()
                    self._audio_stream.close()
                except Exception:
                    pass
                self._audio_stream = None

            # Ostatnia klatka mogła nie zdążyć przed stopem. Uzupełnij film
            # do czasu aktywnego nagrywania, żeby tempo i dźwięk się zgadzały.
            while self.frames_written < self._target_frames \
                    and self._last_written_frame is not None:
                self._writer.append_data(self._last_written_frame)
                self.frames_written += 1

            if settings.get("outro_enabled", True):
                self.on_status("Doklejam outro…")
                width, height = self._size
                scale = min(1.0, 1280 / width)
                rw, rh = int(width * scale) // 2 * 2, int(height * scale) // 2 * 2
                from PIL import Image
                import numpy as np
                total = FPS * OUTRO_SECONDS
                for i in range(total):
                    frame = outro_frame(i / FPS, rw, rh, settings.get("nick", ""),
                                        settings.get("channel_image", ""),
                                        settings.get("outro_elements", {}))
                    if (rw, rh) != (width, height):
                        frame = np.asarray(Image.fromarray(frame).resize(
                            (width, height), Image.BILINEAR))
                    self._writer.append_data(frame)
                    self.frames_written += 1
                    if i % 15 == 0:
                        self.on_status(f"Doklejam outro… {int(i / total * 100)}%")
            self._writer.close()
            self._writer = None

            final = self._mux_audio()
            self.state = "idle"
            self.started_at = None
            log(f"Gotowe: {final} ({self.frames_written} klatek, "
                f"zgubione {self.frames_dropped}, {self._capture_backend})")
            done_callback(str(final), None)
        except Exception as exc:
            log("Błąd kończenia nagrania:\n" + traceback.format_exc())
            self.state = "idle"
            done_callback(None, str(exc))

    def _mux_audio(self):
        if not self._audio_chunks:
            os.replace(self._temp_video, self.output_path)
            return self.output_path
        import imageio_ffmpeg
        import numpy as np
        wav_path = self.output_path.with_suffix(".tmp.wav")
        audio = np.concatenate(self._audio_chunks, axis=0)
        if getattr(self, "_voice_cleanup", True):
            try:
                audio, stats = clean_voice(audio, self._audio_rate)
                log("Czyszczenie głosu: tłumienie tła, próg bramki "
                    f"{stats['threshold_db']} dB, przyciszone "
                    f"{stats['gated_percent']}% nagrania")
            except Exception:
                log("Czyszczenie głosu nie wyszło, zostawiam oryginał:\n"
                    + traceback.format_exc())
        with wave.open(str(wav_path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(self._audio_rate)
            wav.writeframes(audio.tobytes())
        duration = self.frames_written / FPS
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [ffmpeg, "-y", "-i", str(self._temp_video), "-i", str(wav_path),
               "-filter_complex", "[1:a]apad[a]", "-map", "0:v", "-map", "[a]",
               "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
               "-t", f"{duration:.2f}", str(self.output_path)]
        result = subprocess.run(cmd, capture_output=True, text=True,
                                creationflags=no_window_creationflags())
        wav_path.unlink(missing_ok=True)
        if result.returncode != 0 or not self.output_path.exists():
            log(f"Mux dźwięku nie wyszedł, zostawiam sam obraz: {result.stderr[-500:]}")
            os.replace(self._temp_video, self.output_path)
        else:
            self._temp_video.unlink(missing_ok=True)
        return self.output_path


def default_output_path():
    folder = Path.home() / "Videos" / APP_NAME
    stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    return folder / f"BananYT_{stamp}.mp4"


# ---------------------------------------------------------------- GUI
def run_gui():
    import tkinter as tk
    from tkinter import filedialog, messagebox

    settings = load_settings()
    root = tk.Tk()
    root.title(f"{APP_NAME} v{VERSION} — nagrywacz ekranu")
    # Okno dopasowane do ekranu (laptopy często mają 768 px wysokości),
    # a cała treść pod nagłówkiem przewija się kółkiem i paskiem.
    win_h = min(920, max(520, root.winfo_screenheight() - 90))
    win_w = min(640, max(540, root.winfo_screenwidth() - 40))
    root.geometry(f"{win_w}x{win_h}")
    root.minsize(520, 480)
    root.configure(bg=BG)
    # Ikona okna i paska zadań: ICO (Windows) + PNG (wyraźna, też w exe,
    # bo pliki są dołączone przez PyInstaller --add-data).
    ico = resource_path("bananyt.ico")
    if ico.exists():
        try:
            root.iconbitmap(default=str(ico))
        except Exception:
            try:
                root.iconbitmap(str(ico))
            except Exception:
                pass
    icon_image = None
    png = resource_path("bananyt.png")
    if png.exists():
        try:
            from PIL import Image, ImageTk
            icon_image = ImageTk.PhotoImage(
                Image.open(png).convert("RGBA").resize((96, 96), Image.LANCZOS))
            root.iconphoto(True, icon_image)
        except Exception:
            icon_image = None
    root._bananyt_icon = icon_image  # trzymamy referencję, inaczej Tk ją zgubi

    status_var = tk.StringVar(value="Gotowy do nagrywania")
    timer_var = tk.StringVar(value="00:00")
    nick_var = tk.StringVar(value=settings.get("nick", ""))
    mic_var = tk.BooleanVar(value=settings.get("microphone", True))
    cleanup_var = tk.BooleanVar(value=settings.get("voice_cleanup", True))
    outro_var = tk.BooleanVar(value=settings.get("outro_enabled", True))
    element_vars = {k: tk.BooleanVar(value=settings["outro_elements"].get(k, False))
                    for k, _ in OUTRO_ELEMENTS}
    bind_labels = {}
    capturing = {"action": None}

    def persist():
        settings["nick"] = nick_var.get()
        settings["microphone"] = mic_var.get()
        settings["voice_cleanup"] = cleanup_var.get()
        settings["outro_enabled"] = outro_var.get()
        settings["outro_elements"] = {k: v.get() for k, v in element_vars.items()}
        save_settings(settings)

    def set_status(text):
        root.after(0, lambda: status_var.set(text))

    recorder = Recorder(set_status)

    # Mała prześwitująca tabelka w prawym górnym rogu. Widoczna w grze,
    # niewidoczna na nagraniu (WDA_EXCLUDEFROMCAPTURE), kliki przechodzą
    # przez nią do Minecrafta. Na starcie ukryta: żadne czarne okienko
    # nie pojawia się samo, pokazuje się dopiero przy nagrywaniu.
    overlay = tk.Toplevel(root)
    overlay.withdraw()
    overlay.overrideredirect(True)
    overlay.attributes("-topmost", True)
    try:
        overlay.attributes("-alpha", 0.72)  # prześwituje: widać trawę pod nią
    except Exception:
        pass
    overlay.configure(bg="#000000")
    overlay_frame = tk.Frame(overlay, bg="#000000",
                             highlightbackground=EDGE, highlightthickness=1)
    overlay_frame.pack(fill="both", expand=True)
    overlay_main = tk.Label(overlay_frame, text="", bg="#000000", fg=FG,
                            font=("Segoe UI", 13, "bold"), anchor="w")
    overlay_main.pack(fill="x", padx=10, pady=(5, 0))
    overlay_binds = tk.Label(overlay_frame, text="", bg="#000000", fg=MUTED,
                             font=("Segoe UI", 8), anchor="w")
    overlay_binds.pack(fill="x", padx=10, pady=(0, 5))
    overlay_state = {"state": "idle", "hide_after": None, "excluded": False}

    def _overlay_hwnd():
        try:
            overlay.update_idletasks()
            hwnd = overlay.winfo_id()
            if sys.platform == "win32":
                import ctypes
                parent = ctypes.windll.user32.GetParent(hwnd)
                if parent:
                    hwnd = parent
            return hwnd
        except Exception:
            return None

    def show_overlay(state):
        overlay_state["state"] = state
        if state != "finished":
            overlay_state["hide_after"] = None
        width, height = 270, 56
        x = max(0, root.winfo_screenwidth() - width - 16)
        overlay.geometry(f"{width}x{height}+{x}+16")
        overlay.deiconify()
        overlay.lift()
        overlay.attributes("-topmost", True)
        hwnd = _overlay_hwnd()
        make_overlay_click_through(hwnd)
        overlay_state["excluded"] = exclude_window_from_capture(hwnd)
        if sys.platform == "win32" and not overlay_state["excluded"]:
            log("Overlay: WDA_EXCLUDEFROMCAPTURE niedostępne "
                "(stary Windows?), tabelka może być widoczna na nagraniu")
        update_overlay()

    def hide_overlay():
        overlay_state["state"] = "idle"
        overlay_state["hide_after"] = None
        overlay.withdraw()

    def update_overlay():
        state = overlay_state["state"]
        if state == "idle":
            return
        if (overlay_state["hide_after"] is not None
                and time.time() >= overlay_state["hide_after"]):
            hide_overlay()
            return
        blink_on = int(time.time() * 2) % 2 == 0
        main, binds_line = overlay_text(state, recorder.elapsed,
                                        settings["binds"], blink_on)
        overlay_main.configure(text=main)
        overlay_binds.configure(text=binds_line)

    # nagłówek
    header = tk.Canvas(root, height=110, bg=BG, highlightthickness=0)
    header.pack(fill="x")
    header.create_rectangle(0, 0, 900, 110, fill="#171b3d", outline="")
    # Duża, wyraźna ikona BananYT (banan + przycisk play) w nagłówku.
    header_icon = None
    if png.exists():
        try:
            from PIL import Image, ImageTk
            # Przycinamy puste marginesy ikony, żeby banan był duży i wyraźny.
            cropped = Image.open(png).convert("RGBA").crop((70, 160, 985, 840))
            header_icon = ImageTk.PhotoImage(
                cropped.resize((112, 81), Image.LANCZOS))
            header.create_image(8, 14, image=header_icon, anchor="nw")
        except Exception:
            header_icon = None
    header._bananyt_icon = header_icon  # referencja przeciw garbage collection
    if header_icon is None:  # awaryjnie rysowane logo, gdyby brakło pliku
        header.create_oval(28, 22, 94, 88, fill=RED, outline=ACCENT, width=4)
        header.create_polygon(52, 38, 52, 72, 80, 55, fill="white", outline="")
    header.create_text(132, 38, text="BananYT", anchor="w", fill=FG,
                       font=("Segoe UI", 30, "bold"))
    header.create_text(134, 76, text=f"Super nagrywacz ekranu • v{VERSION} • bez znaków na filmie",
                       anchor="w", fill=MUTED, font=("Segoe UI", 11))

    # przewijalny obszar z kartami (kółko myszy + pasek po prawej),
    # żeby karta Outro nigdy nie była ucięta na dole okna
    scroll_canvas = tk.Canvas(root, bg=BG, highlightthickness=0)
    scrollbar = tk.Scrollbar(root, orient="vertical", command=scroll_canvas.yview,
                             bg=BUTTON, troughcolor=BG, activebackground=EDGE,
                             relief="flat", bd=0, width=14)
    scroll_canvas.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    scroll_canvas.pack(side="left", fill="both", expand=True)
    content = tk.Frame(scroll_canvas, bg=BG)
    content_window = scroll_canvas.create_window((0, 0), window=content, anchor="nw")

    def _update_scrollregion(_event=None):
        scroll_canvas.configure(scrollregion=scroll_canvas.bbox("all"))

    def _fit_content_width(event):
        scroll_canvas.itemconfigure(content_window, width=event.width)

    content.bind("<Configure>", _update_scrollregion)
    scroll_canvas.bind("<Configure>", _fit_content_width)

    def _on_mousewheel(event):
        if getattr(event, "delta", 0):  # Windows / macOS
            step = -int(event.delta / 120) or (-1 if event.delta > 0 else 1)
        elif getattr(event, "num", None) == 4:  # Linux: kółko w górę
            step = -1
        elif getattr(event, "num", None) == 5:  # Linux: kółko w dół
            step = 1
        else:
            return
        scroll_canvas.yview_scroll(step * 3, "units")

    root.bind_all("<MouseWheel>", _on_mousewheel)
    root.bind_all("<Button-4>", _on_mousewheel)
    root.bind_all("<Button-5>", _on_mousewheel)

    def card(title):
        frame = tk.Frame(content, bg=CARD, highlightbackground=EDGE, highlightthickness=1)
        frame.pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(frame, text=title, bg=CARD, fg=ACCENT,
                 font=("Segoe UI", 13, "bold")).pack(anchor="w", padx=14, pady=(10, 4))
        return frame

    # nagrywanie
    rec_card = card("🎬 Nagrywanie")
    tk.Label(rec_card, textvariable=timer_var, bg=CARD, fg=FG,
             font=("Segoe UI", 34, "bold")).pack()
    tk.Label(rec_card, textvariable=status_var, bg=CARD, fg=MUTED,
             font=("Segoe UI", 11)).pack(pady=(0, 8))
    btn_row = tk.Frame(rec_card, bg=CARD)
    btn_row.pack(pady=(0, 12))
    buttons = {}

    def make_button(parent, text, color, command):
        btn = tk.Button(parent, text=text, command=command, bg=color, fg="white",
                        activebackground=color, font=("Segoe UI", 13, "bold"),
                        relief="flat", padx=18, pady=10, cursor="hand2", bd=0)
        btn.pack(side="left", padx=5)
        return btn

    def refresh_buttons():
        state = recorder.state
        buttons["start"].configure(state="normal" if state == "idle" else "disabled")
        buttons["pause"].configure(state="normal" if state == "recording" else "disabled")
        buttons["resume"].configure(state="normal" if state == "paused" else "disabled")
        buttons["stop"].configure(
            state="normal" if state in ("recording", "paused") else "disabled")

    def do_start():
        if recorder.state != "idle":
            return
        persist()
        try:
            recorder.start(default_output_path(), use_microphone=mic_var.get(),
                           voice_cleanup=cleanup_var.get())
        except Exception as exc:
            log("Start nie wyszedł:\n" + traceback.format_exc())
            messagebox.showerror(APP_NAME, f"Nie udało się zacząć nagrywania:\n{exc}")
            return
        status_var.set("🔴 Nagrywam! Okno chowam, żeby nie było go na filmie.")
        refresh_buttons()
        show_overlay("recording")
        # Chowamy główne okno (withdraw, nie iconify, żeby tabelka
        # w rogu została widoczna w grze).
        root.after(600, root.withdraw)

    def do_pause():
        if recorder.state != "recording":
            return
        recorder.pause()
        status_var.set("⏸ Pauza")
        show_overlay("paused")
        refresh_buttons()

    def do_resume():
        if recorder.state != "paused":
            return
        recorder.resume()
        status_var.set("🔴 Nagrywam!")
        show_overlay("recording")
        refresh_buttons()

    def do_stop():
        if recorder.state not in ("recording", "paused"):
            return
        persist()
        status_var.set("Kończę film…")
        show_overlay("finishing")
        refresh_buttons()

        def done(path, error):
            def show():
                root.deiconify()
                refresh_buttons()
                if error:
                    show_overlay("error")
                    overlay_state["hide_after"] = time.time() + 4
                    status_var.set("Coś poszło nie tak, zobacz bananyt-log.txt")
                    messagebox.showerror(APP_NAME, f"Błąd:\n{error}")
                else:
                    show_overlay("finished")
                    overlay_state["hide_after"] = time.time() + 3.5
                    status_var.set(f"✅ Gotowe! Film zapisany:\n{path}")
            root.after(0, show)
        recorder.stop(settings, done)
        refresh_buttons()

    buttons["start"] = make_button(btn_row, "● START", RED, do_start)
    buttons["pause"] = make_button(btn_row, "⏸ Pauza", BUTTON, do_pause)
    buttons["resume"] = make_button(btn_row, "▶ Wznów", "#1d9e62", do_resume)
    buttons["stop"] = make_button(btn_row, "■ STOP", "#8a1f33", do_stop)
    tk.Checkbutton(rec_card, text="Nagrywaj też mikrofon", variable=mic_var,
                   bg=CARD, fg=FG, selectcolor=BUTTON, activebackground=CARD,
                   font=("Segoe UI", 11), command=persist).pack()
    tk.Checkbutton(rec_card, text="🎙 Tłum odgłosy w tle — słychać tylko mnie",
                   variable=cleanup_var, bg=CARD, fg=FG, selectcolor=BUTTON,
                   activebackground=CARD, font=("Segoe UI", 11),
                   command=persist).pack()
    tk.Label(rec_card, text="Ktoś gada w tle? Program przycina cichsze głosy "
                            "i szumy, zostaje Twój najgłośniejszy głos.",
             bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(pady=(0, 10))

    # bindy
    bind_card = card("⌨ Bindy (działają wszędzie, też w grze)")
    for action, label in BIND_ACTIONS:
        row = tk.Frame(bind_card, bg=CARD)
        row.pack(fill="x", padx=14, pady=3)
        tk.Label(row, text=label, bg=CARD, fg=FG, width=20, anchor="w",
                 font=("Segoe UI", 12)).pack(side="left")
        key_label = tk.Label(row, text=pretty_key(settings["binds"][action]),
                             bg=BUTTON, fg=ACCENT, width=12,
                             font=("Segoe UI", 12, "bold"))
        key_label.pack(side="left", padx=6)
        bind_labels[action] = key_label

        def capture(act=action):
            capturing["action"] = act
            bind_labels[act].configure(text="naciśnij klawisz…")
            root.focus_force()
        tk.Button(row, text="USTAW", command=capture, bg=BUTTON, fg=FG,
                  relief="flat", font=("Segoe UI", 10, "bold"),
                  cursor="hand2", bd=0, padx=12, pady=4).pack(side="left")
    tk.Label(bind_card, text="Kliknij USTAW i naciśnij wybrany klawisz.",
             bg=CARD, fg=MUTED, font=("Segoe UI", 10)).pack(anchor="w", padx=14, pady=(2, 10))

    def on_key(event):
        action = capturing["action"]
        if not action:
            return
        capturing["action"] = None
        key = event.keysym
        if key_to_vk(key) is None:
            bind_labels[action].configure(text=pretty_key(settings["binds"][action]))
            status_var.set("Tego klawisza nie da się ustawić, wybierz inny.")
            return
        conflict = bind_conflict(settings["binds"], action, key)
        if conflict is not None:
            bind_labels[action].configure(text=pretty_key(settings["binds"][action]))
            status_var.set(
                f"{pretty_key(key)} jest już zajęty przez inną akcję, wybierz inny.")
            return
        settings["binds"][action] = key
        bind_labels[action].configure(text=pretty_key(key))
        persist()
        status_var.set(f"Bind ustawiony: {pretty_key(key)}")
    root.bind("<Key>", on_key)

    # outro
    outro_card = card("✨ Outro na końcu filmu (5 sekund)")
    tk.Checkbutton(outro_card, text="Doklejaj animowane outro po stopie",
                   variable=outro_var, bg=CARD, fg=FG, selectcolor=BUTTON,
                   activebackground=CARD, font=("Segoe UI", 11),
                   command=persist).pack(anchor="w", padx=14)
    row = tk.Frame(outro_card, bg=CARD)
    row.pack(fill="x", padx=14, pady=6)
    tk.Label(row, text="Nick na YouTube:", bg=CARD, fg=FG,
             font=("Segoe UI", 12)).pack(side="left")
    nick_entry = tk.Entry(row, textvariable=nick_var, bg=BUTTON, fg=FG,
                          insertbackground=FG, relief="flat",
                          font=("Segoe UI", 12, "bold"))
    nick_entry.pack(side="left", fill="x", expand=True, padx=8, ipady=5)
    nick_entry.bind("<FocusOut>", lambda e: persist())
    row2 = tk.Frame(outro_card, bg=CARD)
    row2.pack(fill="x", padx=14, pady=2)
    image_label = tk.Label(row2, bg=CARD, fg=MUTED, font=("Segoe UI", 10),
                           text=settings.get("channel_image") or "Grafika kanału: domyślny banan")
    image_label.pack(side="left", fill="x", expand=True)

    def choose_image():
        path = filedialog.askopenfilename(
            title="Wybierz grafikę kanału",
            filetypes=[("Obrazy", "*.png *.jpg *.jpeg *.webp *.bmp")])
        if path:
            settings["channel_image"] = path
            image_label.configure(text=f"Grafika kanału: {Path(path).name}")
            persist()
    tk.Button(row2, text="Wybierz grafikę kanału", command=choose_image,
              bg=BUTTON, fg=FG, relief="flat", font=("Segoe UI", 10, "bold"),
              cursor="hand2", bd=0, padx=12, pady=5).pack(side="right")
    tk.Label(outro_card, text="Co ma pokazać na końcu? Zaznacz co chcesz, "
                              "możesz zaznaczyć wszystko:",
             bg=CARD, fg=MUTED, font=("Segoe UI", 10)).pack(anchor="w", padx=14, pady=(8, 2))
    checks = tk.Frame(outro_card, bg=CARD)
    checks.pack(fill="x", padx=14, pady=(0, 12))
    for key, label in OUTRO_ELEMENTS:
        tk.Checkbutton(checks, text=label, variable=element_vars[key], bg=CARD,
                       fg=FG, selectcolor=BUTTON, activebackground=CARD,
                       font=("Segoe UI", 11, "bold"), command=persist).pack(side="left", padx=2)

    footer = tk.Frame(content, bg=BG)
    footer.pack(fill="x", padx=16, pady=14)
    tk.Label(footer, text="Filmy zapisują się w folderze Wideo\\BananYT.",
             bg=BG, fg=MUTED, font=("Segoe UI", 10)).pack(side="left")

    def open_folder():
        folder = Path.home() / "Videos" / APP_NAME
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform == "win32":
            os.startfile(folder)
    tk.Button(footer, text="Otwórz folder z filmami", command=open_folder,
              bg=BUTTON, fg=FG, relief="flat", font=("Segoe UI", 10, "bold"),
              cursor="hand2", bd=0, padx=12, pady=5).pack(side="right")

    actions = {"start": do_start, "pause": do_pause,
               "resume": do_resume, "stop": do_stop}
    binds_thread = GlobalBinds(
        lambda: settings["binds"],
        lambda act: root.after(0, actions[act]),
        is_capturing=lambda: capturing["action"] is not None)
    binds_thread.start()

    def tick():
        timer_var.set(format_elapsed(recorder.elapsed))
        update_overlay()
        root.after(250, tick)
    tick()
    refresh_buttons()
    root.mainloop()
    return 0


# ---------------------------------------------------------------- self-test
def self_test():
    import tempfile
    import numpy as np

    assert key_to_vk("F9") == 0x78
    assert key_to_vk("a") == ord("A")
    assert key_to_vk("5") == ord("5")
    assert key_to_vk("space") == 0x20
    assert key_to_vk("nie-ma-takiego") is None
    default_binds = dict(DEFAULT_SETTINGS["binds"])
    assert [key_to_vk(default_binds[a]) for a, _ in BIND_ACTIONS] == [
        0x78, 0x79, 0x7A, 0x7B]  # F9, F10, F11, F12
    assert bind_conflict(default_binds, "pause", "F9") == "start"
    assert bind_conflict(default_binds, "pause", "F10") is None
    assert bind_conflict(default_binds, "stop", "F8") is None

    # ikona programu: PNG do GUI/okna i ICO do exe muszą być dołączone
    from PIL import Image
    icon_png = resource_path("bananyt.png")
    icon_ico = resource_path("bananyt.ico")
    assert icon_png.exists(), f"brak ikony PNG: {icon_png}"
    assert icon_ico.exists(), f"brak ikony ICO: {icon_ico}"
    with Image.open(icon_png) as img:
        assert img.size[0] >= 256 and img.size[1] >= 256, img.size
    with Image.open(icon_ico) as img:
        sizes = img.info.get("sizes") or {img.size}
        assert (256, 256) in sizes and (32, 32) in sizes, sizes

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ustawienia.json"
        settings = load_settings(path)
        settings["nick"] = "BananowiczPL"
        settings["outro_elements"] = {k: True for k, _ in OUTRO_ELEMENTS}
        save_settings(settings, path)
        loaded = load_settings(path)
        assert loaded["nick"] == "BananowiczPL"
        assert all(loaded["outro_elements"].values())
        assert loaded["binds"]["start"] == "F9"

    elements = {k: True for k, _ in OUTRO_ELEMENTS}
    early = outro_frame(0.1, 640, 360, "BananowiczPL", "", elements)
    middle = outro_frame(2.5, 640, 360, "BananowiczPL", "", elements)
    late = outro_frame(4.9, 640, 360, "BananowiczPL", "", elements)
    for frame in (early, middle, late):
        assert frame.shape == (360, 640, 3), frame.shape
        assert frame.std() > 10, "klatka outro jest pusta"
    assert not np.array_equal(early, middle), "outro się nie animuje"
    # czerwony przycisk Subskrybuj i żółte logo widoczne w środku animacji
    red = ((middle[:, :, 0] > 200) & (middle[:, :, 1] < 90)).sum()
    yellow = ((middle[:, :, 0] > 220) & (middle[:, :, 1] > 170)
              & (middle[:, :, 2] < 90)).sum()
    assert red > 500, f"brak czerwonego elementu outro ({red})"
    assert yellow > 300, f"brak żółtego logo/ringu outro ({yellow})"
    empty = outro_frame(2.5, 640, 360, "", "",
                        {k: False for k, _ in OUTRO_ELEMENTS})
    assert empty.shape == (360, 640, 3)

    # UWAGA: self-test NIE odpala ffmpeg ani żadnego podprocesu i nie otwiera
    # GUI. W okienkowym exe PyInstallera (bez konsoli) podproces ffmpeg
    # potrafił wisieć w nieskończoność, a CI czekało na niego ponad 9 minut.
    # Zamiast zapisu MP4 sprawdzamy klatki outro w pamięci i kodowanie PNG.
    import io
    frames = [outro_frame(i / FPS, 320, 180, "Test", "", elements)
              for i in range(15)]
    assert all(f.shape == (180, 320, 3) for f in frames)
    assert not np.array_equal(frames[0], frames[-1]), "outro się nie animuje"
    buffer = io.BytesIO()
    Image.fromarray(frames[-1]).save(buffer, format="PNG")
    assert buffer.tell() > 1000, "klatka outro nie koduje się do PNG"

    # v3.0 beta: tłumienie odgłosów w tle, zostaje najgłośniejszy głos
    assert VERSION == "3.0 beta"
    assert DEFAULT_SETTINGS["voice_cleanup"] is True
    rate = 44100
    t = np.arange(rate * 4) / rate
    rng = np.random.default_rng(7)
    background = 0.07 * np.sin(2 * np.pi * 300 * t) \
        + 0.015 * rng.standard_normal(len(t))   # ktoś gada w tle + szum
    mine = np.zeros(len(t))
    mine[rate:2 * rate] = 0.55 * np.sin(2 * np.pi * 180 * t[rate:2 * rate])
    mine[3 * rate:] = 0.5 * np.sin(2 * np.pi * 220 * t[3 * rate:])
    mixed = np.clip((mine + background) * 32767, -32768, 32767).astype(np.int16)
    cleaned, stats = clean_voice(mixed.reshape(-1, 1), rate)
    assert cleaned.shape == mixed.reshape(-1, 1).shape
    assert cleaned.dtype == np.int16
    def seg_rms_db(arr, a, b):
        seg = arr[int(a * rate):int(b * rate)].astype(np.float64) / 32768
        return 20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-9)
    bg_before = seg_rms_db(mixed, 0.2, 0.8)      # samo tło
    bg_after = seg_rms_db(cleaned.reshape(-1), 0.2, 0.8)
    assert bg_after < bg_before - 12, (bg_before, bg_after)
    voice_after = seg_rms_db(cleaned.reshape(-1), 1.2, 1.8)  # głos Mateusza
    assert voice_after > bg_after + 20, (voice_after, bg_after)
    assert stats["gated_percent"] > 10, stats
    silent, _ = clean_voice(np.zeros((rate, 1), dtype=np.int16), rate)
    assert not np.any(silent), "cisza ma zostać ciszą"
    short, _ = clean_voice(np.zeros((100, 1), dtype=np.int16), rate)
    assert short.shape == (100, 1)
    # długie nagranie liczy się kawałkami (30 s), tło ma zniknąć też
    # za granicą kawałka, a głos zostać
    t_long = np.arange(rate * 65) / rate
    long_mixed = 0.07 * np.sin(2 * np.pi * 300 * t_long)
    long_mixed[rate * 40:rate * 45] += \
        0.55 * np.sin(2 * np.pi * 180 * t_long[rate * 40:rate * 45])
    long_mixed = np.clip(long_mixed * 32767, -32768, 32767).astype(np.int16)
    long_cleaned, _ = clean_voice(long_mixed.reshape(-1, 1), rate)
    assert long_cleaned.shape == long_mixed.reshape(-1, 1).shape
    assert seg_rms_db(long_cleaned.reshape(-1), 32, 38) \
        < seg_rms_db(long_mixed, 32, 38) - 12
    assert seg_rms_db(long_cleaned.reshape(-1), 41, 44) \
        > seg_rms_db(long_cleaned.reshape(-1), 32, 38) + 20

    # v2.0 beta: overlay niewidoczny na nagraniu, małe aktualne bindy
    assert WDA_EXCLUDEFROMCAPTURE == 0x11
    if sys.platform != "win32":
        assert exclude_window_from_capture(123) is False
        assert no_window_creationflags() == 0
    main, binds_line = overlay_text("recording", 65, default_binds, blink_on=True)
    assert main == "● Nagrywanie 01:05", main
    assert binds_line == "F10 pauza • F11 wznów • F12 stop", binds_line
    main, _ = overlay_text("recording", 65, default_binds, blink_on=False)
    assert main.startswith("○ Nagrywanie"), main
    custom = {"start": "F8", "pause": "F7", "resume": "F6", "stop": "F5"}
    main, binds_line = overlay_text("paused", 9, custom)
    assert main == "⏸ Pauza 00:09", main
    assert binds_line == "F7 pauza • F6 wznów • F5 stop", binds_line
    main, binds_line = overlay_text("finished", 0, custom)
    assert main == "✅ Zakończono" and binds_line == "F8 start"
    assert overlay_text("finishing", 0, custom)[0] == "⏳ Kończę film…"
    assert format_elapsed(3661) == "1:01:01"
    # enkoder bez czarnego okienka: komenda rawvideo + lekki preset
    cmd = build_ffmpeg_command("ffmpeg", "film.mp4", 1366, 768)
    assert cmd[cmd.index("-f") + 1] == "rawvideo"
    assert "1366x768" in cmd and "ultrafast" in cmd and "libx264" in cmd
    assert cmd[-1] == "film.mp4"

    recorder = Recorder(lambda _t: None)
    assert recorder._capture_backend == "mss"
    recorder._enqueue((0, "a"))
    assert recorder._queue.get_nowait() == (0, "a")

    # Regresja tempa: dxcam w video_mode może zwracać klatki natychmiast.
    # Pętla przechwytywania ma sama trzymać 30 fps, inaczej ffmpeg oznaczy
    # setki klatek jako kolejne 1/30 s i film będzie odtwarzany za szybko.
    class InstantCamera:
        def __init__(self):
            self.calls = 0

        def get_latest_frame(self):
            self.calls += 1
            return np.full((4, 6, 3), self.calls % 255, dtype=np.uint8)

    paced = Recorder(lambda _t: None)
    paced.state = "recording"
    paced._capture_backend = "dxgi"
    paced._camera = InstantCamera()
    paced._size = (6, 4)
    capture_thread = threading.Thread(target=paced._capture_loop, daemon=True)
    started = time.monotonic()
    capture_thread.start()
    time.sleep(0.36)
    paced._stop_flag.set()
    capture_thread.join(timeout=2)
    capture_seconds = time.monotonic() - started
    captured = []
    while not paced._queue.empty():
        captured.append(paced._queue.get_nowait())
    assert not capture_thread.is_alive(), "pętla przechwytywania nie stanęła"
    assert 8 <= len(captured) <= 13, (len(captured), capture_seconds)
    assert [index for index, _frame in captured] == list(range(len(captured)))

    # Zgubione numery klatek mają być powtórką poprzedniej, nie skróceniem
    # filmu. Indeksy 0, 3, 4 oznaczają więc dokładnie 5 klatek po 1/30 s.
    class FakeWriter:
        def __init__(self):
            self.frames = []

        def append_data(self, frame):
            self.frames.append(frame)

    writer_recorder = Recorder(lambda _t: None)
    writer_recorder._writer = FakeWriter()
    for index in (0, 3, 4):
        writer_recorder._enqueue(
            (index, np.full((2, 2, 3), index, dtype=np.uint8)))
    writer_recorder._stop_flag.set()
    writer_recorder._write_loop()
    assert writer_recorder.frames_written == 5
    assert [int(frame[0, 0, 0]) for frame in writer_recorder._writer.frames] \
        == [0, 0, 0, 3, 4]
    print("BananYT v3.0 beta self-test: OK bindy, overlay, tłumienie tła, "
          "tempo 30 fps, ustawienia, outro 5 s")
    return 0


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        sys.exit(self_test())
    sys.exit(run_gui())
