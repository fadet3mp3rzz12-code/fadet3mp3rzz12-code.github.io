"""Shorts Maker: watches the drop folder, and serves the review page at http://localhost:8765"""
import json
import mimetypes
import os
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pipeline  # noqa: E402
import render  # noqa: E402
from common import (ROOT, VIDEO_EXTS, WORK, folder, load_settings, log, open_in_explorer,  # noqa: E402
                    read_json, recent_log, save_settings, write_json)

PORT = 8765
WEB = os.path.join(ROOT, "app", "web")
jobs = {}            # vid -> export status text
queue_lock = threading.Lock()
wake = threading.Event()


# ---------- drop folder watcher ----------

def scan_drop_folder():
    d = folder(load_settings()["drop_folder"])
    os.makedirs(d, exist_ok=True)
    return [os.path.join(d, f) for f in sorted(os.listdir(d))
            if os.path.splitext(f)[1].lower() in VIDEO_EXTS and not f.startswith(".")]


def watcher():
    sizes = {}
    while True:
        try:
            for path in scan_drop_folder():
                size = os.path.getsize(path)
                if sizes.get(path) != size:      # still being copied / recorded, check again next time
                    sizes[path] = size
                    continue
                vid = pipeline.video_id(path)
                status = pipeline.get_state(vid).get("status")
                if status in ("Ready", "Error"):
                    continue
                with queue_lock:
                    pipeline.process(path)
        except Exception:
            log(traceback.format_exc())
        wake.wait(10)
        wake.clear()


def all_videos():
    out = []
    if os.path.isdir(WORK):
        for vid in os.listdir(WORK):
            if not os.path.isdir(os.path.join(WORK, vid)):
                continue
            st = pipeline.get_state(vid)
            if st.get("id"):
                st["export"] = jobs.get(vid)
                st["clip_count"] = len(pipeline.get_clips(vid))
                st["missing"] = not os.path.exists(st.get("source", ""))
                out.append(st)
    waiting = []
    known = {v["source"] for v in out}
    for p in scan_drop_folder():
        if os.path.abspath(p) not in known:
            waiting.append(os.path.basename(p))
    out.sort(key=lambda v: v.get("name", "").lower())
    return out, waiting


def layout_for(vid):
    s = load_settings()
    lay = read_json(os.path.join(pipeline.vdir(vid), "layout.json"))
    if lay is None:
        lay = {"camera_box": s.get("camera_box"), "gameplay_box": s.get("gameplay_box")}
    return lay


def run_export(vid):
    try:
        s = load_settings()
        st = pipeline.get_state(vid)
        clips = pipeline.get_clips(vid)
        segments = read_json(os.path.join(pipeline.vdir(vid), "transcript.json"), [])

        def prog(i, n):
            jobs[vid] = f"Exporting {i} of {n}" if i < n else "Done"
        out = render.export_clips(st, clips, layout_for(vid), s, segments, prog)
        jobs[vid] = "Done"
        pipeline.set_state(vid, exported_to=out)
        log(f"  Shorts saved in {out}")
        open_in_explorer(out)
    except Exception as e:
        jobs[vid] = f"Error: {e}"
        log(f"  Export problem: {e}")


def run_refind(vid):
    try:
        with queue_lock:
            pipeline.set_state(vid, status="Finding moments")
            s = load_settings()
            pipeline.find_moments(vid, s)
            pipeline.ensure_previews(vid, s)
            pipeline.set_state(vid, status="Ready", progress=100)
    except Exception as e:
        pipeline.set_state(vid, status="Error", error=str(e))


def download_link(url):
    try:
        import yt_dlp
        d = folder(load_settings()["drop_folder"])
        log(f"Downloading {url}")
        opts = {"outtmpl": os.path.join(d, "%(title).80s.%(ext)s"), "format": "bv*+ba/b",
                "merge_output_format": "mp4", "quiet": True, "noprogress": True}
        from common import find_tool
        opts["ffmpeg_location"] = os.path.dirname(find_tool("ffmpeg"))
        with yt_dlp.YoutubeDL(opts) as y:
            y.download([url])
        log("  Download finished; it will be processed shortly.")
        wake.set()
    except Exception as e:
        log(f"  Download failed: {e}")


# ---------- web server ----------

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, data, code=200):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    def _file(self, path):
        if not os.path.isfile(path):
            return self._json({"error": "not found"}, 404)
        size = os.path.getsize(path)
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        rng = self.headers.get("Range")
        start, end = 0, size - 1
        if rng and rng.startswith("bytes="):
            a, _, b = rng[6:].partition("-")
            start = int(a) if a else max(0, size - int(b))
            end = int(b) if a and b else size - 1
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        else:
            self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            left = end - start + 1
            try:
                while left > 0:
                    chunk = fh.read(min(1 << 20, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
            except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
                pass

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        parts = [urllib.parse.unquote(p) for p in u.path.strip("/").split("/") if p]
        try:
            if not parts:
                return self._file(os.path.join(WEB, "index.html"))
            if parts[0] == "api" and parts[1:] == ["state"]:
                vids, waiting = all_videos()
                s = load_settings()
                return self._json({"videos": vids, "waiting": waiting, "settings": s, "log": recent_log(),
                                   "lower_thirds": [os.path.basename(f) for f in render.lower_third_files(s)],
                                   "lower_thirds_folder_found": os.path.isdir(folder(s.get("lower_thirds_folder", "")))})
            if parts[0] == "api" and len(parts) == 3 and parts[1] == "video":
                vid = parts[2]
                return self._json({"state": pipeline.get_state(vid), "clips": pipeline.get_clips(vid),
                                   "layout": layout_for(vid), "export": jobs.get(vid)})
            if parts[0] == "file" and len(parts) >= 3:
                vid, rest = parts[1], parts[2:]
                base = os.path.realpath(pipeline.vdir(vid))
                p = os.path.realpath(os.path.join(base, *rest))
                if not p.startswith(base + os.sep):
                    return self._json({"error": "bad path"}, 400)
                return self._file(p)
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            return self._json({"error": str(e)}, 500)

    def do_POST(self):
        parts = [urllib.parse.unquote(p) for p in urllib.parse.urlparse(self.path).path.strip("/").split("/") if p]
        try:
            data = self._body()
            if parts == ["api", "settings"]:
                allowed = set(load_settings().keys())
                return self._json(save_settings({k: v for k, v in data.items() if k in allowed}))
            if parts == ["api", "open-drop-folder"]:
                open_in_explorer(folder(load_settings()["drop_folder"]))
                return self._json({"ok": True})
            if parts == ["api", "open-output-folder"]:
                d = folder(load_settings()["output_folder"])
                os.makedirs(d, exist_ok=True)
                open_in_explorer(d)
                return self._json({"ok": True})
            if parts == ["api", "download"]:
                threading.Thread(target=download_link, args=(data["url"],), daemon=True).start()
                return self._json({"ok": True})
            if parts == ["api", "rescan"]:
                wake.set()
                return self._json({"ok": True})
            if len(parts) == 4 and parts[:2] == ["api", "video"]:
                vid, action = parts[2], parts[3]
                if action == "clips":
                    old = {c["id"]: c for c in pipeline.get_clips(vid)}
                    st = pipeline.get_state(vid)
                    new = []
                    for c in data["clips"]:
                        o = old.get(c["id"])
                        if not o:
                            continue
                        for k in ("picked", "title", "hashtags"):
                            if k in c:
                                o[k] = c[k]
                        if "start" in c and "end" in c:
                            o["start"] = round(max(0.0, float(c["start"])), 2)
                            o["end"] = round(min(st["duration"], max(o["start"] + 1, float(c["end"]))), 2)
                        new.append(o)
                    pipeline.save_clips(vid, new)
                    stale = [c for c in new if c["start"] < c.get("preview_start", 0) or c["end"] > c.get("preview_end", 0)]
                    if stale:
                        def refresh():
                            s = load_settings()
                            clips = pipeline.get_clips(vid)
                            for c in clips:
                                if c["start"] < c.get("preview_start", 0) or c["end"] > c.get("preview_end", 0):
                                    pipeline.make_preview(vid, c, s)
                            pipeline.save_clips(vid, clips)
                        threading.Thread(target=refresh, daemon=True).start()
                    return self._json({"ok": True, "refreshing": bool(stale)})
                if action == "layout":
                    lay = {"camera_box": data.get("camera_box"), "gameplay_box": data.get("gameplay_box")}
                    write_json(os.path.join(pipeline.vdir(vid), "layout.json"), lay)
                    if data.get("make_default"):
                        save_settings(lay)
                    return self._json({"ok": True})
                if action == "export":
                    if str(jobs.get(vid, "")).startswith("Exporting"):
                        return self._json({"ok": False, "error": "Already exporting"})
                    jobs[vid] = "Exporting 0 of ?"
                    threading.Thread(target=run_export, args=(vid,), daemon=True).start()
                    return self._json({"ok": True})
                if action == "refind":
                    threading.Thread(target=run_refind, args=(vid,), daemon=True).start()
                    return self._json({"ok": True})
                if action == "retry":
                    pipeline.set_state(vid, status="Queued", error=None)
                    wake.set()
                    return self._json({"ok": True})
                if action == "open-output":
                    st = pipeline.get_state(vid)
                    if st.get("exported_to"):
                        open_in_explorer(st["exported_to"])
                    return self._json({"ok": True})
            return self._json({"error": "not found"}, 404)
        except Exception as e:
            log(traceback.format_exc())
            return self._json({"error": str(e)}, 500)


def main():
    os.makedirs(WORK, exist_ok=True)
    s = load_settings()
    for key in ("drop_folder", "output_folder"):
        os.makedirs(folder(s[key]), exist_ok=True)
    threading.Thread(target=watcher, daemon=True).start()
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print("Shorts Maker already seems to be running. Opening it in your browser.")
        webbrowser.open(f"http://localhost:{PORT}")
        time.sleep(3)
        return
    url = f"http://localhost:{PORT}"
    log(f"Shorts Maker is running. Review page: {url}")
    log(f"Drop recordings into: {folder(s['drop_folder'])}")
    log("Keep this window open while you use it. Close it to stop.")
    if "--no-browser" not in sys.argv:
        webbrowser.open(url)
    server.serve_forever()


if __name__ == "__main__":
    main()
