"""Builds the finished 9:16 short with Scott's preset.

Stacked:  camera on top (30%), gameplay below (70%), lower thirds in the band between them.
No camera: full-frame gameplay, lower thirds near the top.
No burned-in captions. Optional .srt sidecar.
"""
import glob
import os
import subprocess

import numpy as np

from common import (NO_WINDOW, WORK, find_tool, folder, log, read_json, run, slug,
                    video_info, write_json)

W, H = 1080, 1920
LT_EXTS = (".mov", ".mp4", ".webm", ".mkv", ".avi", ".png", ".gif")


# ---------- lower thirds ----------

def lower_third_files(settings):
    d = folder(settings.get("lower_thirds_folder", ""))
    if not settings.get("lower_thirds_on", True) or not os.path.isdir(d):
        return []
    files = [f for f in glob.glob(os.path.join(d, "*")) if f.lower().endswith(LT_EXTS)]
    return sorted(files, key=lambda p: os.path.basename(p).lower())


def lt_info(path, settings):
    """Length, transparency and where the graphic actually sits inside the 16:9 frame (cached)."""
    cache_path = os.path.join(WORK, "lower_thirds_cache.json")
    cache = read_json(cache_path, {})
    key = f"{path}|{os.path.getmtime(path)}|{settings.get('lower_third_key', 'auto')}"
    if key in cache:
        return cache[key]
    is_image = path.lower().endswith(".png")
    info = video_info(path) if not is_image else None
    if is_image:
        from common import probe
        v = probe(path)["streams"][0]
        info = {"width": int(v["width"]), "height": int(v["height"]), "duration": 4.0, "pix_fmt": v.get("pix_fmt", "rgba")}
    has_alpha = any(t in info["pix_fmt"] for t in ("yuva", "rgba", "argb", "bgra", "abgr", "gbrap", "ya"))
    sw = 320
    sh = max(2, int(round(sw * info["height"] / info["width"] / 2)) * 2)
    cmd = [find_tool("ffmpeg"), "-v", "error", "-i", path, "-vf", f"fps=4,scale={sw}:{sh},format=rgba",
           "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW).stdout
    frames = np.frombuffer(raw, dtype=np.uint8)
    n = len(frames) // (sw * sh * 4)
    frames = frames[: n * sw * sh * 4].reshape(n, sh, sw, 4) if n else np.zeros((1, sh, sw, 4), np.uint8)

    key_mode = settings.get("lower_third_key", "auto")
    if key_mode == "auto":
        if has_alpha:
            key_mode = "none"
        else:
            corners = np.concatenate([frames[:, :4, :4, :3].reshape(-1, 3), frames[:, -4:, -4:, :3].reshape(-1, 3)])
            r, g, b = corners.mean(axis=0)
            key_mode = "green" if g > 120 and g > r * 1.5 and g > b * 1.5 else "black"
    if has_alpha and key_mode == "none":
        mask = frames[..., 3] > 20
    elif key_mode == "green":
        rgb = frames[..., :3].astype(int)
        mask = ~((rgb[..., 1] > 100) & (rgb[..., 1] > rgb[..., 0] * 1.4) & (rgb[..., 1] > rgb[..., 2] * 1.4))
    else:
        mask = frames[..., :3].max(axis=-1) > 24
    any_mask = mask.any(axis=0)
    ys, xs = np.nonzero(any_mask)
    if len(xs) == 0:
        box = [0.0, 0.0, 1.0, 1.0]
    else:
        pad = 0.01
        x0, x1 = max(0, xs.min() / sw - pad), min(1, (xs.max() + 1) / sw + pad)
        y0, y1 = max(0, ys.min() / sh - pad), min(1, (ys.max() + 1) / sh + pad)
        box = [round(x0, 4), round(y0, 4), round(x1 - x0, 4), round(y1 - y0, 4)]
    result = {"duration": info["duration"] or 4.0, "width": info["width"], "height": info["height"],
              "key": key_mode, "box": box, "image": is_image}
    cache[key] = result
    write_json(cache_path, cache)
    return result


def lt_schedule(files, clip_len, settings):
    """Lower thirds one after another, starting again from the first if the clip is long enough."""
    if not files:
        return []
    t = float(settings.get("lower_third_first_at", 1.5))
    gap = float(settings.get("lower_third_gap", 1.0))
    out, i = [], 0
    while t < clip_len - 1.0 and len(out) < 40:
        f = files[i % len(files)]
        info = lt_info(f, settings)
        d = min(info["duration"], clip_len - t)
        if d < 1.0:
            break
        out.append((f, info, t, d))
        t += info["duration"] + gap
        i += 1
    return out


# ---------- the short itself ----------

def _crop_expr(box, sw, sh):
    """box = [x, y, w, h] as fractions of the source frame."""
    x, y, w, h = box
    cw, ch = max(16, int(sw * w) // 2 * 2), max(16, int(sh * h) // 2 * 2)
    cx, cy = int(sw * x), int(sh * y)
    cx, cy = min(cx, sw - cw), min(cy, sh - ch)
    return f"crop={cw}:{ch}:{max(0, cx)}:{max(0, cy)}"


def build_command(src, start, end, layout, settings, out_path, src_info):
    clip_len = end - start
    sw, sh = src_info["width"], src_info["height"]
    cam = layout.get("camera_box")
    game = layout.get("gameplay_box") or [0, 0, 1, 1]
    fps = min(60.0, src_info["fps"])

    cmd = [find_tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{start:.3f}", "-t", f"{clip_len:.3f}", "-i", src]
    f = []
    if cam:
        cam_h = int(round(H * float(settings.get("camera_share", 0.30)) / 2)) * 2
        game_h = H - cam_h
        f.append("[0:v]split=2[srcA][srcB]")
        f.append(f"[srcA]{_crop_expr(cam, sw, sh)},scale={W}:{cam_h}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{cam_h},setsar=1[cam]")
        f.append(f"[srcB]{_crop_expr(game, sw, sh)},scale={W}:{game_h}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{game_h},setsar=1[game]")
        f.append("[cam][game]vstack=inputs=2,format=yuv420p[base0]")
        band_center = cam_h
    else:
        f.append(f"[0:v]{_crop_expr(game, sw, sh)},scale={W}:{H}:force_original_aspect_ratio=increase,"
                 f"crop={W}:{H},setsar=1,format=yuv420p[base0]")
        band_center = None

    last = "base0"
    lt_w = int(W * float(settings.get("lower_third_width", 0.95))) // 2 * 2
    for k, (lt_path, info, off, dur) in enumerate(lt_schedule(lower_third_files(settings), clip_len, settings)):
        idx = k + 1
        if info["image"]:
            cmd += ["-loop", "1", "-t", f"{dur:.3f}", "-i", lt_path]
        else:
            cmd += ["-t", f"{dur:.3f}", "-i", lt_path]
        chain = [f"[{idx}:v]setpts=PTS-STARTPTS+{off:.3f}/TB", "format=rgba",
                 _crop_expr(info["box"], info["width"], info["height"]), f"scale={lt_w}:-2"]
        if info["key"] == "green":
            chain.append("colorkey=0x00FF00:0.30:0.10")
        elif info["key"] == "black":
            chain.append("colorkey=0x000000:0.10:0.10")
        f.append(",".join(chain) + f"[lt{k}]")
        if band_center is not None:
            y = f"{band_center}-h/2"
        else:
            y = f"{int(H * float(settings.get('lower_third_top_when_no_camera', 0.10)))}"
        f.append(f"[{last}][lt{k}]overlay=x=(W-w)/2:y={y}:eof_action=pass:"
                 f"enable='between(t,{off:.3f},{off + dur:.3f})'[base{k + 1}]")
        last = f"base{k + 1}"
    f.append(f"[{last}]format=yuv420p,fps={fps:.3f}[vout]")

    cmd += ["-filter_complex", ";".join(f), "-map", "[vout]"]
    if src_info.get("audio_tracks"):
        cmd += ["-map", f"0:a:{min(int(settings.get('audio_track', 0)), src_info['audio_tracks'] - 1)}"]
    crf = str(settings.get("quality_crf", 18))
    if settings.get("video_encoder") == "nvenc":
        cmd += ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", crf, "-b:v", "0"]
    else:
        cmd += ["-c:v", "libx264", "-preset", "medium", "-crf", crf]
    cmd += ["-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ac", "2",
            "-movflags", "+faststart", "-t", f"{clip_len:.3f}", out_path]
    return cmd


# ---------- captions sidecar ----------

def _ts(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def write_srt(segments, start, end, path):
    words = []
    for seg in segments:
        if seg["end"] < start or seg["start"] > end:
            continue
        for ws, we, w in seg.get("words") or []:
            if ws >= start - 0.05 and we <= end + 0.3:
                words.append((ws - start, we - start, w.strip()))
    cues, cur = [], []
    for w in words:
        cur.append(w)
        if len(cur) >= 7 or (cur[-1][1] - cur[0][0]) > 2.8 or w[2][-1:] in ".!?":
            cues.append(cur)
            cur = []
    if cur:
        cues.append(cur)
    with open(path, "w", encoding="utf-8") as fh:
        for i, c in enumerate(cues, 1):
            fh.write(f"{i}\n{_ts(c[0][0])} --> {_ts(min(c[-1][1], end - start))}\n{' '.join(x[2] for x in c)}\n\n")


# ---------- export a set of clips ----------

def export_clips(state, clips, layout, settings, segments, progress=lambda i, n: None):
    src = state["source"]
    info = video_info(src)
    out_dir = os.path.join(folder(settings.get("output_folder", "Finished Shorts")),
                           slug(os.path.splitext(state["name"])[0]))
    os.makedirs(out_dir, exist_ok=True)
    summary = []
    picked = [c for c in clips if c.get("picked")]
    for i, c in enumerate(picked):
        progress(i, len(picked))
        base = f"{c['rank']:02d} - {slug(c.get('title') or 'clip', 50)}"
        mp4 = os.path.join(out_dir, base + ".mp4")
        log(f"  Exporting {base}.mp4")
        tmp = mp4 + ".part.mp4"
        run(build_command(src, c["start"], c["end"], layout, settings, tmp, info))
        os.replace(tmp, mp4)
        if settings.get("write_srt", True):
            write_srt(segments, c["start"], c["end"], os.path.join(out_dir, base + ".srt"))
        text = f"{c.get('title', '')}\n\n{c.get('hashtags', '')}\n"
        with open(os.path.join(out_dir, base + ".txt"), "w", encoding="utf-8") as fh:
            fh.write(text)
        summary.append(f"{base}.mp4\n  Title: {c.get('title', '')}\n  Hashtags: {c.get('hashtags', '')}\n")
    progress(len(picked), len(picked))
    with open(os.path.join(out_dir, "Titles and hashtags.txt"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(summary))
    return out_dir
