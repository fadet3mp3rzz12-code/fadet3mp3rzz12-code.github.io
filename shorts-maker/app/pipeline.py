"""Turns one recording into a ranked list of short-clip candidates.

Steps: audio -> Whisper transcript -> loudness spikes -> moment picks
(Claude, or a built-in picker when Claude isn't set up) -> preview files.
"""
import hashlib
import json
import os
import re
import wave

import numpy as np

from common import (WORK, find_tool, fmt_time, load_settings, log, read_json,
                    run, video_info, write_json)

PREVIEW_PAD = 15.0  # seconds of extra footage either side, so start/end can be nudged


# ---------- per-video state ----------

def video_id(path):
    st = os.stat(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    h = hashlib.sha1(f"{os.path.abspath(path)}|{st.st_size}".encode()).hexdigest()[:6]
    clean = re.sub(r"[^\w\-]+", "_", stem)[:50].strip("_") or "video"
    return f"{clean}-{h}"


def vdir(vid):
    return os.path.join(WORK, vid)


def get_state(vid):
    return read_json(os.path.join(vdir(vid), "state.json"), {})


def set_state(vid, **kw):
    st = get_state(vid)
    st.update(kw)
    write_json(os.path.join(vdir(vid), "state.json"), st)
    return st


def get_clips(vid):
    return read_json(os.path.join(vdir(vid), "clips.json"), [])


def save_clips(vid, clips):
    write_json(os.path.join(vdir(vid), "clips.json"), clips)


# ---------- step 1: audio ----------

def extract_audio(src, vid, track):
    out = os.path.join(vdir(vid), "audio.wav")
    if os.path.exists(out):
        return out
    tmp = out + ".part.wav"
    run([find_tool("ffmpeg"), "-y", "-v", "error", "-i", src, "-map", f"0:a:{track}?",
         "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", tmp])
    os.replace(tmp, out)
    return out


# ---------- step 2: transcript ----------

def transcribe(wav, vid, settings, duration):
    out = os.path.join(vdir(vid), "transcript.json")
    cached = read_json(out)
    if cached is not None:
        return cached
    from common import add_gpu_libraries
    add_gpu_libraries()
    from faster_whisper import WhisperModel

    attempts = []
    dev = settings.get("whisper_device", "auto")
    if dev in ("auto", "cuda"):
        attempts.append(("cuda", "float16"))
    if dev in ("auto", "cpu"):
        attempts.append(("cpu", "int8"))
    last_err = None
    for device, compute in attempts:
        try:
            log(f"  Loading Whisper '{settings['whisper_model']}' on {device.upper()} (first time downloads it)...")
            model = WhisperModel(settings["whisper_model"], device=device, compute_type=compute)
            segs, _ = model.transcribe(wav, language=settings.get("language") or None,
                                       word_timestamps=True, vad_filter=True,
                                       condition_on_previous_text=False)
            result, last_pct = [], -1
            for s in segs:
                result.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip(),
                               "words": [[round(w.start, 2), round(w.end, 2), w.word] for w in (s.words or [])]})
                pct = int(100 * s.end / max(duration, 1))
                if pct != last_pct and pct % 5 == 0:
                    set_state(vid, status="Transcribing", progress=pct)
                    last_pct = pct
            write_json(out, result)
            return result
        except Exception as e:  # GPU missing/unsupported -> fall back to CPU
            last_err = e
            log(f"  Whisper on {device} didn't work ({str(e)[:120]}). Trying the next option.")
    raise RuntimeError(f"Transcription failed: {last_err}")


# ---------- step 3: loud moments ----------

def loudness(wav, step=0.5):
    with wave.open(wav, "rb") as w:
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    hop = int(rate * step)
    n = len(data) // hop
    if n == 0:
        return np.zeros(0)
    frames = data[: n * hop].reshape(n, hop)
    rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-10)
    return 20 * np.log10(rms + 1e-6)


def find_spikes(db, step=0.5, window_s=30, threshold=7.0):
    """Moments that are much louder than the surrounding 30 seconds (shouts, reactions)."""
    if len(db) == 0:
        return []
    win = max(3, int(window_s / step))
    pad = np.pad(db, (win // 2, win // 2), mode="edge")
    # rolling median via strided windows (fine for a few hours of audio at 0.5s steps)
    base = np.array([np.median(pad[i:i + win]) for i in range(0, len(db))]) if len(db) < 60000 else \
        np.convolve(pad, np.ones(win) / win, mode="valid")[: len(db)]
    excess = db - base
    spikes, i = [], 0
    while i < len(excess):
        if excess[i] >= threshold and db[i] > -45:
            j = i
            while j + 1 < len(excess) and excess[j + 1] >= threshold * 0.6:
                j += 1
            peak = i + int(np.argmax(excess[i:j + 1]))
            spikes.append({"t": round(peak * step, 2), "start": round(i * step, 2), "end": round((j + 1) * step, 2),
                           "strength": round(float(excess[peak]), 1)})
            i = j + 1
        else:
            i += 1
    return spikes


# ---------- step 4: picking moments ----------

HYPE = ["no way", "oh my god", "omg", "let's go", "lets go", "what the", "bro", "holy", "are you kidding",
        "clutch", "insane", "yes!", "no!", "dude", "wait", "how", "why", "lol", "haha", "oh no", "run"]


def _skip_hit(text, skip):
    t = text.lower()
    return any(s.strip() and s.strip().lower() in t for s in skip)


def _text_between(segments, a, b):
    return " ".join(s["text"] for s in segments if s["end"] > a and s["start"] < b)


def _snap(segments, start, end, lo, hi, duration):
    """Move start/end onto sentence edges so clips don't cut people off mid-word."""
    starts = [s["start"] for s in segments]
    ends = [s["end"] for s in segments]
    cands = [x for x in starts if start - 4 <= x <= start + 1.5]
    if cands:
        start = min(cands, key=lambda x: abs(x - start)) - 0.3
    start = max(0.0, start)
    cands = [x for x in ends if end - 2 <= x <= end + 4 and lo <= x - start <= hi]
    if cands:
        end = min(cands, key=lambda x: abs(x - end)) + 0.6
    end = min(duration, max(end, start + lo))
    end = min(end, start + hi)
    return round(start, 2), round(end, 2)


def pick_builtin(segments, spikes, duration, s):
    lo, hi, n = s["clip_min_seconds"], s["clip_max_seconds"], s["clips_per_video"]
    target = (lo + hi) / 2
    scored = []
    seeds = list(spikes)
    for seg in segments:  # excited lines count too, even when they weren't loud
        hits = sum(seg["text"].lower().count(h) for h in HYPE) + seg["text"].count("!")
        if hits:
            seeds.append({"t": seg["start"], "strength": 3.0 * hits})
    if segments:  # backups for quiet recordings: evenly spread talking bits (they rank last)
        k = max(n * 2, int(duration // target))
        seeds += [{"t": duration * (i + 0.5) / k, "strength": 0.0} for i in range(k)]
    for sp in seeds:
        start = sp["t"] - target * 0.6  # build-up before the moment, a bit of reaction after
        end = start + target
        if start < 0:
            start, end = 0, target
        if end > duration:
            start, end = max(0, duration - target), duration
        start, end = _snap(segments, start, end, lo, hi, duration)
        text = _text_between(segments, start, end)
        hype = sum(text.lower().count(h) for h in HYPE)
        near = sum(x["strength"] for x in spikes if start <= x["t"] <= end)
        words = len(text.split())
        score = near + 2.5 * hype + min(words, 150) / 25
        scored.append({"start": start, "end": end, "score": score, "text": text, "peak": sp["t"],
                       "loud": any(start <= x["t"] <= end for x in spikes)})
    scored.sort(key=lambda c: -c["score"])
    picks = []
    for c in scored:
        if _skip_hit(c["text"], s.get("always_skip", [])):
            continue
        if any(c["start"] < p["end"] and c["end"] > p["start"] for p in picks):
            continue
        picks.append(c)
        if len(picks) >= n:
            break
    out = []
    for c in picks:
        out.append({"start": c["start"], "end": c["end"],
                    "title": _title_from_text(c["text"]),
                    "hashtags": s.get("default_hashtags", ""),
                    "why": (f"Big reaction at {fmt_time(c['peak'])}" if c["loud"] else
                            f"Lively talk around {fmt_time(c['peak'])}") + " (built-in picker)"})
    return out


def _title_from_text(text):
    sentences = [x.strip() for x in re.split(r"(?<=[.!?])\s+", text) if 3 <= len(x.split()) <= 10]
    best = max(sentences, key=lambda x: (x.count("!") + x.count("?"), -len(x)), default="")
    return (best or " ".join(text.split()[:8]) or "Gameplay moment").strip()[:80]


CLAUDE_SYSTEM = """You help a gaming creator find moments in his own recordings that work as YouTube Shorts / TikToks.
He decides what he records; your job is only to find the best self-contained moments inside it, not to change his content.

A good moment:
- makes sense with no context (a viewer scrolling past gets it within the first 2 seconds)
- has a clear hook early, a payoff (funny line, clutch play, fail, big reaction, story punchline), and ends right after the payoff
- starts and ends on sentence boundaries, never mid-word
Loud spikes in the audio are usually shouts, laughs or reactions, so use them as strong hints.
Titles: short, punchy, in his voice, no clickbait lies, under 60 characters. Hashtags: 3-6, include #shorts and the game if you can tell which game it is."""


def pick_with_claude(segments, spikes, duration, s, source_name):
    import anthropic

    key = (s.get("anthropic_api_key") or "").strip()
    client = anthropic.Anthropic(api_key=key) if key else anthropic.Anthropic()

    lines = [f"[{x['start']:.1f}-{x['end']:.1f}] {x['text']}" for x in segments]
    spike_lines = [f"{x['t']:.1f}s (+{x['strength']} dB louder than usual)" for x in spikes[:400]]
    skip = [x for x in s.get("always_skip", []) if x.strip()]
    prompt = (
        f"Recording file name: {source_name}\nLength: {duration:.0f} seconds\n\n"
        f"Find the {s['clips_per_video']} best moments, ranked best first. Each must be between "
        f"{s['clip_min_seconds']} and {s['clip_max_seconds']} seconds long, and they must not overlap.\n"
        + (f"Never pick moments about or containing: {', '.join(skip)}\n" if skip else "")
        + f"Default hashtags he likes: {s.get('default_hashtags', '')}\n\n"
        "LOUD SPIKES (seconds):\n" + ("\n".join(spike_lines) or "(none)") +
        "\n\nTRANSCRIPT ([start-end] seconds):\n" + "\n".join(lines)
    )
    schema = {
        "type": "object",
        "properties": {"moments": {"type": "array", "items": {
            "type": "object",
            "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                           "title": {"type": "string"}, "hashtags": {"type": "string"},
                           "why": {"type": "string"}},
            "required": ["start", "end", "title", "hashtags", "why"],
            "additionalProperties": False}}},
        "required": ["moments"], "additionalProperties": False}
    kwargs = dict(model=s.get("claude_model") or "claude-opus-5-5", max_tokens=16000,
                  system=CLAUDE_SYSTEM, messages=[{"role": "user", "content": prompt}],
                  output_config={"effort": "medium", "format": {"type": "json_schema", "schema": schema}})
    try:
        with client.beta.messages.stream(betas=["server-side-fallback-2026-07-01"], fallbacks="default", **kwargs) as st:
            msg = st.get_final_message()
    except (TypeError, anthropic.BadRequestError):
        with client.messages.stream(**kwargs) as st:
            msg = st.get_final_message()
    if msg.stop_reason == "refusal":
        raise RuntimeError("Claude declined this one")
    text = next(b.text for b in msg.content if b.type == "text")
    moments = json.loads(text)["moments"]

    lo, hi = s["clip_min_seconds"], s["clip_max_seconds"]
    out = []
    for m in moments:
        start, end = float(m["start"]), float(m["end"])
        if end - start < lo:
            end = start + lo
        start, end = _snap(segments, start, end, lo, hi, duration)
        if _skip_hit(_text_between(segments, start, end), skip):
            continue
        if any(start < o["end"] - 1 and end > o["start"] + 1 for o in out):
            continue
        out.append({"start": start, "end": end, "title": m["title"].strip()[:100],
                    "hashtags": m["hashtags"].strip(), "why": m["why"].strip()})
    return out


def find_moments(vid, settings):
    st = get_state(vid)
    segments = read_json(os.path.join(vdir(vid), "transcript.json"), [])
    spikes = read_json(os.path.join(vdir(vid), "spikes.json"), [])
    duration = st["duration"]
    clips, picker = None, "built-in"
    if settings.get("use_claude", True):
        try:
            clips = pick_with_claude(segments, spikes, duration, settings, st.get("name", ""))
            picker = "Claude"
        except Exception as e:
            log(f"  Claude picker unavailable ({str(e)[:160]}). Using the built-in picker instead.")
    if not clips:
        clips = pick_builtin(segments, spikes, duration, settings)
    for i, c in enumerate(clips):
        c.update({"id": f"c{i + 1:02d}", "rank": i + 1, "picked": i < 3,
                  "orig_start": c["start"], "orig_end": c["end"]})
    save_clips(vid, clips)
    set_state(vid, picker=picker)
    return clips


# ---------- step 5: previews ----------

def make_preview(vid, clip, settings):
    st = get_state(vid)
    pdir = os.path.join(vdir(vid), "previews")
    os.makedirs(pdir, exist_ok=True)
    p_start = max(0.0, clip["start"] - PREVIEW_PAD)
    p_end = min(st["duration"], clip["end"] + PREVIEW_PAD)
    name = f"{clip['id']}_{int(p_start * 10)}_{int(p_end * 10)}.mp4"
    out = os.path.join(pdir, name)
    if not os.path.exists(out):
        tmp = out + ".part.mp4"
        cmd = [find_tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{p_start:.2f}", "-t", f"{p_end - p_start:.2f}",
               "-i", st["source"], "-map", "0:v:0"]
        if st.get("audio_tracks", 0):
            cmd += ["-map", f"0:a:{settings.get('audio_track', 0)}?"]
        cmd += ["-vf", "scale=-2:480", "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
                "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", tmp]
        run(cmd)
        os.replace(tmp, out)
    clip["preview"] = name
    clip["preview_start"] = p_start
    clip["preview_end"] = p_end
    return clip


def ensure_previews(vid, settings):
    clips = get_clips(vid)
    for i, c in enumerate(clips):
        set_state(vid, status="Making previews", progress=int(100 * i / max(1, len(clips))))
        if not c.get("preview") or c["start"] < c.get("preview_start", 0) or c["end"] > c.get("preview_end", 0):
            make_preview(vid, c, settings)
            save_clips(vid, clips)


def make_frame(vid):
    st = get_state(vid)
    out = os.path.join(vdir(vid), "frame.jpg")
    if not os.path.exists(out):
        run([find_tool("ffmpeg"), "-y", "-v", "error", "-ss", f"{st['duration'] * 0.15:.1f}", "-i", st["source"],
             "-frames:v", "1", "-vf", "scale=1280:-2", "-q:v", "3", out])


# ---------- whole thing ----------

def process(src):
    s = load_settings()
    vid = video_id(src)
    st = get_state(vid)
    if st.get("status") == "Ready":
        return vid
    name = os.path.basename(src)
    log(f"Processing {name}")
    info = video_info(src)
    set_state(vid, id=vid, source=os.path.abspath(src), name=name, status="Reading audio", progress=0,
              error=None, **info)
    try:
        make_frame(vid)
        if info["audio_tracks"] == 0:
            raise RuntimeError("This recording has no audio track.")
        track = min(int(s.get("audio_track", 0)), info["audio_tracks"] - 1)
        wav = extract_audio(src, vid, track)
        set_state(vid, status="Transcribing", progress=0)
        segments = transcribe(wav, vid, s, info["duration"])
        set_state(vid, status="Listening for big reactions")
        spikes = find_spikes(loudness(wav))
        write_json(os.path.join(vdir(vid), "spikes.json"), spikes)
        set_state(vid, status="Finding moments")
        if not get_clips(vid):
            find_moments(vid, s)
        ensure_previews(vid, s)
        set_state(vid, status="Ready", progress=100)
        log(f"  {name} is ready to review.")
    except Exception as e:
        set_state(vid, status="Error", error=str(e))
        log(f"  Problem with {name}: {e}")
    return vid
