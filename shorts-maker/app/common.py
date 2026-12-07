"""Shared helpers: folders, settings, ffmpeg lookup, small utilities."""
import glob
import json
import os
import re
import shutil
import subprocess
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SETTINGS_PATH = os.path.join(ROOT, "settings.json")
WORK = os.path.join(ROOT, "work")
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".flv", ".ts", ".m4v", ".webm", ".avi"}

_lock = threading.RLock()
_log_lines = []


def log(msg):
    line = str(msg)
    print(line, flush=True)
    with _lock:
        _log_lines.append(line)
        del _log_lines[:-300]


def recent_log():
    with _lock:
        return list(_log_lines[-60:])


# ---------- settings ----------

def load_settings():
    with _lock:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            return json.load(f)


def save_settings(new_values):
    with _lock:
        s = load_settings()
        s.update(new_values)
        tmp = SETTINGS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(s, f, indent=2)
        os.replace(tmp, SETTINGS_PATH)
        return s


def folder(setting_value):
    """Settings folders may be relative to the app folder or absolute."""
    p = os.path.expanduser(setting_value)
    if not os.path.isabs(p):
        p = os.path.join(ROOT, p)
    return p


# ---------- json files ----------

def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


# ---------- ffmpeg ----------

_tool_cache = {}


def find_tool(name):
    if name in _tool_cache:
        return _tool_cache[name]
    exe = name + (".exe" if os.name == "nt" else "")
    candidates = [os.path.join(ROOT, "tools", exe), shutil.which(name)]
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        candidates += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Packages", "Gyan.FFmpeg*", "**", "bin", exe), recursive=True)
        candidates += glob.glob(os.path.join(local, "Microsoft", "WinGet", "Links", exe))
        candidates += [r"C:\ffmpeg\bin\\" + exe, r"C:\Program Files\ffmpeg\bin\\" + exe]
    for c in candidates:
        if c and os.path.isfile(c):
            _tool_cache[name] = c
            return c
    raise RuntimeError(f"Couldn't find {name}. Close this window and double-click 'Start Shorts Maker' again so it can install it.")


NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def run(cmd, capture=False):
    """Run a command, raise with the last lines of its output if it fails."""
    p = subprocess.run(cmd, stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                       stderr=subprocess.PIPE, creationflags=NO_WINDOW)
    if p.returncode != 0:
        err = p.stderr.decode("utf-8", "replace").strip().splitlines()[-12:]
        raise RuntimeError("ffmpeg failed:\n" + "\n".join(err))
    return p.stdout if capture else None


def probe(path):
    out = run([find_tool("ffprobe"), "-v", "error", "-print_format", "json",
               "-show_format", "-show_streams", path], capture=True)
    return json.loads(out)


def video_info(path):
    info = probe(path)
    v = next((s for s in info["streams"] if s.get("codec_type") == "video"), None)
    if not v:
        raise RuntimeError(f"No video in {path}")
    dur = float(info["format"].get("duration") or v.get("duration") or 0)
    num, den = (v.get("avg_frame_rate") or v.get("r_frame_rate") or "30/1").split("/")
    fps = float(num) / float(den) if float(den) else 30.0
    audio = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    return {"width": int(v["width"]), "height": int(v["height"]), "duration": dur,
            "fps": fps if 1 < fps < 241 else 30.0, "pix_fmt": v.get("pix_fmt", ""),
            "audio_tracks": len(audio)}


# ---------- misc ----------

def slug(text, maxlen=60):
    text = re.sub(r"[^\w\- ]+", "", text, flags=re.UNICODE).strip()
    text = re.sub(r"\s+", " ", text)
    return (text[:maxlen].strip() or "clip")


def fmt_time(t):
    t = max(0, t)
    h, rem = divmod(int(t), 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def open_in_explorer(path):
    try:
        if os.name == "nt":
            os.startfile(path)  # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", path])
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        log(f"  Couldn't open {path}: {e}")


def add_gpu_libraries():
    """On Windows, let Whisper find the NVIDIA libraries the installer put in the app's Python folder."""
    if os.name != "nt":
        return
    import site
    for sp in site.getsitepackages():
        for sub in ("cublas", "cudnn", "cuda_runtime", "cuda_nvrtc"):
            d = os.path.join(sp, "nvidia", sub, "bin")
            if os.path.isdir(d):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                try:
                    os.add_dll_directory(d)
                except OSError:
                    pass
