"""
Real-footage Shorts: your own filmed cars, a voiceover, captions — as a draft
in the review queue.

Why this exists. The price-card Shorts the nightly run makes get about 100
views. The Shorts cut from your own footage (Grand 12, 4x4 Expo, the
"how the car world works" batch) get about 1,000, and the homologation one had
38.5% of viewers stay instead of swiping, the best the channel has had. Those
were built by hand. This module builds the same thing from a short spec, so
the only parts left to a person are the facts and the final approval.

What it does NOT do: write the script. These videos make claims from outside
cars.csv (homologation rules, paint reflectance, auction imports), and the
writer model has nothing to check them against. So the script, and a source
for every claim, are written by a person in a spec file. This module refuses a
spec with no sources, the same way from_spec() refuses unsourced numbers.

Footage comes only from data/footage_index.json, and only from sources marked
"blurred": true — finished videos that already went through the plate and face
blur. Raw footage is never used: nothing here blurs anything.

    python -m autoedits.footage_shorts clips [words]      list clips, e.g. "escort"
    python -m autoedits.footage_shorts check <slug>       validate work/<slug>/footage.json
    python -m autoedits.footage_shorts build <slug> [--voice kokoro]
    python -m autoedits.footage_shorts queue              build every spec marked "ready"

The spec, work/<slug>/footage.json:

    {"title": "...", "description": "...", "tags": ["..."],
     "kicker": "FILMED IN DUBAI", "note": "",          # note: small line under each label
     "sources": [{"claim": "Group A needed 5,000 cars in 12 months", "url": "https://..."}],
     "lines": [{"say": "These road cars exist because racing rules forced them to.",
                "caption": "THE RULES|MADE THEM DO IT",
                "cars": ["Evo VI", "Delta"]},           # or "clips": ["grand12:lancia-delta-integrale:1"]
               ...],
     "end": ["Escort, Delta", "or Evo?"], "end_sub": "Which would you own?",
     "pinned_comment": "Escort, Delta or Evo? One word", "ready": true}

The last line is the closing question; the end card shows over it. Every line
gets two shots unless it names more cars or clips.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from .config import CFG, ROOT, WORK

INDEX_PATH = ROOT / "data" / "footage_index.json"

W, H, FPS = 1080, 1920, 30
LEAD, GAP, END_HOLD = 0.15, 0.3, 1.6
# The 15 Dec check: viewers drop between 4 and 8 s on every Short, and the
# 31.8 s allocation Short kept only 13% to the end. Aim under 28 s.
TARGET_MAX, HARD_MAX = 28.0, 34.0
SHOTS_PER_LINE = 2
MIN_LINES, MAX_LINES = 3, 9


class SpecError(ValueError):
    """A spec that cannot be built. The message says what to change."""


# ------------------------------------------------------------------ index --

def load_index(path: Path = INDEX_PATH) -> dict:
    if not path.exists():
        raise SpecError(f"No footage index at {path}.")
    idx = json.loads(path.read_text())
    for key, src in idx["sources"].items():
        if src.get("blurred") is not True:
            raise SpecError(f"Source {key!r} is not marked blurred: true. Only footage that "
                            f"already went through the plate and face blur can be used.")
    return idx


def _words(s: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", s.lower()) if w]


def find_clips(idx: dict, query: str) -> list[dict]:
    """Clips whose car name or id contains every word of the query."""
    want = _words(query)
    out = []
    for c in idx["clips"]:
        hay = set(_words(c["car"])) | set(_words(c["id"])) | set(_words(c.get("label", "")))
        if all(any(h.startswith(w) for h in hay) for w in want):
            out.append(c)
    return out


def clip_by_id(idx: dict, clip_id: str) -> dict:
    for c in idx["clips"]:
        if c["id"] == clip_id:
            return c
    raise SpecError(f"No clip {clip_id!r} in the footage index. "
                    f"List them with: python -m autoedits.footage_shorts clips")


# ------------------------------------------------------------------- spec --

def load_spec(slug: str) -> dict:
    p = WORK / slug / "footage.json"
    if not p.exists():
        raise SpecError(f"No spec at {p}")
    return json.loads(p.read_text())


def validate(spec: dict, idx: dict) -> list[str]:
    """Raise SpecError for anything that would make a wrong or broken video.
    Returns warnings for things worth a look but not worth refusing."""
    warn = []
    for k in ("title", "description", "lines", "end"):
        if not spec.get(k):
            raise SpecError(f"The spec needs {k!r}.")
    if len(spec["title"]) > 100:
        raise SpecError("Title is over YouTube's 100 characters.")
    srcs = spec.get("sources") or []
    if not srcs or not all(s.get("url", "").startswith("http") and s.get("claim") for s in srcs):
        raise SpecError("Every footage Short needs sources: a list of {claim, url}. "
                        "Writing the script yourself is not evidence.")
    lines = spec["lines"]
    if not MIN_LINES <= len(lines) <= MAX_LINES:
        raise SpecError(f"{len(lines)} lines; a 25-28 s Short has {MIN_LINES}-{MAX_LINES}.")
    for i, ln in enumerate(lines, 1):
        if not ln.get("say", "").strip():
            raise SpecError(f"Line {i} has nothing to say.")
        if not (ln.get("cars") or ln.get("clips")):
            raise SpecError(f"Line {i} names no cars or clips to show.")
        for cid in ln.get("clips", []):
            clip_by_id(idx, cid)
        for q in ln.get("cars", []):
            if not find_clips(idx, q):
                raise SpecError(f"Line {i}: no footage of {q!r}. "
                                f"Try: python -m autoedits.footage_shorts clips {q.split()[0]}")
        show = ln.get("show")
        if show and len(show.split()) != len(ln.get("say", "").split()):
            raise SpecError(f"Line {i}: \"show\" must have the same number of words as \"say\" (use + to join).")
        cap = ln.get("caption")
        if cap and len(cap.split("|")) > 2:
            raise SpecError(f"Line {i}: a caption is at most two rows (one '|').")
    est = estimate_seconds(spec)
    if est > HARD_MAX:
        raise SpecError(f"About {est:.0f} s of narration; cut it under {TARGET_MAX:.0f} s.")
    if est > TARGET_MAX:
        warn.append(f"About {est:.0f} s long; the channel's data says aim under {TARGET_MAX:.0f} s.")
    if not spec.get("pinned_comment"):
        warn.append("No pinned_comment: a one-word question to pin is the cheapest way to get comments.")
    return warn


def estimate_seconds(spec: dict) -> float:
    """Rough length from the words: ~2.6 words a second for this voice, plus gaps."""
    words = sum(len(ln["say"].split()) for ln in spec["lines"])
    return LEAD + words / 2.6 + GAP * (len(spec["lines"]) - 1) + END_HOLD


# -------------------------------------------------------------- timeline --

def plan(spec: dict, idx: dict, durations: list[float]) -> tuple[list[dict], list[float], float]:
    """Decide which clip plays when.

    Returns (shots, line_starts, total). Each shot: clip, t_in (seconds into the
    source), dur, label, line. A shot never runs past its clip's end: if the
    clip is shorter than the slot, it plays at up to 0.67x speed and then holds
    its last frame, rather than running into the next car's footage.
    """
    lines = spec["lines"]
    if len(durations) != len(lines):
        raise SpecError("One voice clip per line is needed.")
    starts, t = [], LEAD
    for i, d in enumerate(durations):
        starts.append(t)
        t += d + (END_HOLD if i == len(lines) - 1 else GAP)
    total = t
    bounds = [0.0] + [starts[i + 1] - 0.05 for i in range(len(lines) - 1)] + [total]

    used: dict[str, float] = {}          # clip id -> seconds already used
    shots = []
    for i, ln in enumerate(lines):
        wanted = [clip_by_id(idx, c) for c in ln.get("clips", [])]
        for q in ln.get("cars", []):
            cands = sorted(find_clips(idx, q),
                           key=lambda c: (used.get(c["id"], 0) > 0, -(c["t1"] - c["t0"])))
            wanted.append(cands[0])
        while len(wanted) < SHOTS_PER_LINE:
            # one car named: show a second clip of it, or the same clip later on
            q = (ln.get("cars") or [wanted[0]["car"]])[0]
            others = [c for c in find_clips(idx, q) if c not in wanted]
            wanted.append(others[0] if others else wanted[0])
        slot = (bounds[i + 1] - bounds[i]) / len(wanted)
        for c in wanted:
            length = c["t1"] - c["t0"]
            need = min(slot, length)
            if c["id"] in used:
                offset = used[c["id"]]
                if length - offset < need:
                    offset = length - need        # reused clip: show its last part
            else:
                # skip the first moments: a clip often starts on the long
                # video's cross-fade from the previous car
                offset = 0.35 if length - 0.35 >= need else 0.0
            t_in = c["t0"] + offset
            avail = c["t1"] - t_in
            used[c["id"]] = offset + min(slot, avail)
            shots.append(dict(clip=c["id"], source=c["source"], t_in=round(t_in, 3),
                              avail=round(avail, 3), dur=round(slot, 3), label=c.get("label", c["car"]), line=i))
    return shots, starts, total


# ---------------------------------------------------------------- render --

def _fonts():
    from . import theme as T
    return T.F_BLACK, T.F_BOLD, T.F_SEMI, T.ACCENT


def _layers(spec: dict):
    from PIL import Image, ImageDraw, ImageFont
    FB, FBD, FS, ORANGE = _fonts()

    def font(p, s): return ImageFont.truetype(p, s)

    def text_c(d, y, s, f, fill, stroke=0):
        # a dark outline keeps text readable over bright sky and pale paint
        w = d.textlength(s, font=f); x = (W - w) / 2
        d.text((x + 3, y + 4), s, font=f, fill=(0, 0, 0, 180), stroke_width=stroke, stroke_fill=(0, 0, 0, 180))
        d.text((x, y), s, font=f, fill=fill, stroke_width=stroke, stroke_fill=(10, 10, 10, 235))

    def fit(d, s, p, size, mw):
        while d.textlength(s, font=font(p, size)) > mw and size > 30:
            size -= 2
        return font(p, size)

    def shade(top):
        col = Image.new("L", (1, H), 0)
        if top:
            col.putdata([int(165 * (1 - y / 760)) if y < 760 else 0 for y in range(H)])
        else:
            col.putdata([int(160 * min(1, (y - 1080) / 380)) if y >= 1080 else 0 for y in range(H)])
        im = Image.new("RGBA", (W, H), (0, 0, 0, 0)); im.putalpha(col.resize((W, H))); return im

    def caption(cap):
        im = Image.new("RGBA", (W, H)); d = ImageDraw.Draw(im); y = 300
        for i, s in enumerate(cap.split("|")):
            text_c(d, y, s, fit(d, s, FB, 104, 940), ((255, 255, 255) if i == 0 else ORANGE) + (255,), 6); y += 122
        return im

    def label(name):
        im = Image.new("RGBA", (W, H)); d = ImageDraw.Draw(im)
        text_c(d, 1262, spec.get("kicker", "FILMED IN DUBAI"), font(FBD, 32), ORANGE + (255,))
        text_c(d, 1306, name, fit(d, name, FBD, 62, 900), (255, 255, 255, 255), 3)
        if spec.get("note"):
            text_c(d, 1392, spec["note"], font(FS, 26), (215, 215, 215, 230))
        return im

    def badge():
        im = Image.new("RGBA", (W, H)); d = ImageDraw.Draw(im)
        cx, cy, r = 980, 200, 52
        d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=ORANGE + (255,))
        f = font(FB, 44); w = d.textlength("AE", font=f)
        d.text((cx - w / 2, cy - 27), "AE", font=f, fill=(20, 20, 20, 255))
        return im

    def end():
        im = Image.new("RGBA", (W, H), (0, 0, 0, 110)); d = ImageDraw.Draw(im)
        for i, s in enumerate(spec["end"]):
            text_c(d, 760 + i * 150, s, fit(d, s, FB, 124, 960), ((255, 255, 255) if i == 0 else ORANGE) + (255,))
        text_c(d, 760 + len(spec["end"]) * 150 + 30, spec.get("end_sub", "Tell me in the comments"),
               font(FS, 42), (235, 235, 235, 255))
        return im

    return dict(caption=caption, label=label, badge=badge(), top=shade(True), bottom=shade(False), end=end())


def _grab(src: dict, t_in: float, dur: float):
    from PIL import Image
    px, py, pw, ph = src["panel"]
    path = ROOT / src["path"]
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t_in), "-t", str(dur + 0.1), "-i", str(path),
                          "-vf", f"fps={FPS},crop={pw}:{ph}:{px}:{py}", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    n = len(raw) // (pw * ph * 3)
    if not n:
        raise RuntimeError(f"No frames from {path} at {t_in:.1f}s.")
    return [Image.frombytes("RGB", (pw, ph), raw[i * pw * ph * 3:(i + 1) * pw * ph * 3]) for i in range(n)], pw, ph


def _view(img, pw, ph, z):
    from PIL import Image
    ww, hh = (ph * 9 / 16) / z, ph / z
    x0, y0 = (pw - ww) / 2, (ph - hh) / 2
    return img.transform((W, H), Image.EXTENT, (x0, y0, x0 + ww, y0 + hh), Image.BICUBIC)


def _word_captions(spec: dict, starts: list[float], voice_files: list[Path]):
    """Word-by-word subtitles, on unless the spec sets "word_captions": false.

    Returns a function of time that gives the caption layer to draw, or None.
    A line may carry "show": the same words as "say", written for the screen
    (digits instead of spoken numbers); a "+" joins a spoken word to the one before.
    """
    if not spec.get("word_captions", True):
        return None
    from . import wordcaps
    FB, _, _, ORANGE = _fonts()
    chunks = [wordcaps.chunks(wordcaps.word_times(vf, ln["say"]), (ln.get("show") or "").split() or None)
              for ln, vf in zip(spec["lines"], voice_files)]
    r = wordcaps.Renderer(W, H, FB, spec.get("word_y", 1090), ORANGE)

    def at(tt):
        hit = wordcaps.active(chunks, starts, tt)
        return r.layer(hit[1], hit[2]) if hit else None
    return at


def render(spec: dict, idx: dict, shots: list[dict], starts: list[float], total: float,
           voice_files: list[Path], out: Path, poster: Path) -> None:
    from PIL import Image
    L = _layers(spec)
    silent = out.with_name(out.stem + "_silent.mp4")
    enc = subprocess.Popen(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24",
                            "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-c:v", "libx264", "-preset",
                            "slow", "-crf", "18", "-pix_fmt", "yuv420p", str(silent)], stdin=subprocess.PIPE)
    end_at = starts[-1] - 0.05
    word_layer = _word_captions(spec, starts, voice_files)
    fno, cover, t_acc = 0, None, 0.0
    captions = {}
    for sh in shots:
        t_acc += sh["dur"]
        n = int(round(t_acc * FPS)) - fno
        src = idx["sources"][sh["source"]]
        frames, pw, ph = _grab(src, sh["t_in"], min(sh["dur"], sh["avail"]))
        lab = L["label"](sh["label"])
        cap_txt = spec["lines"][sh["line"]].get("caption")
        cap = captions.setdefault(sh["line"], L["caption"](cap_txt) if cap_txt else None)
        for i in range(n):
            p = i / max(n - 1, 1); p = p * p * (3 - 2 * p)
            z = (1.0 if src.get("kind") == "video" else 1.05) + 0.08 * p
            if i < 5:
                z *= 1 + 0.05 * (5 - i) / 5
            # slow a short clip down to 0.67x at most, then hold its last frame
            rate = 1.0 if len(frames) >= n else max(len(frames) / n, 0.67)
            k = min(int(i * rate), len(frames) - 1)
            fr = _view(frames[k], pw, ph, z).convert("RGBA")
            tt = fno / FPS
            fr = Image.alpha_composite(Image.alpha_composite(fr, L["bottom"]), lab)
            if cap is not None:
                fr = Image.alpha_composite(Image.alpha_composite(fr, L["top"]), cap)
            if word_layer is not None and tt < end_at:
                wl = word_layer(tt)
                if wl is not None:
                    fr = Image.alpha_composite(fr, wl)
            if tt >= end_at:
                fr = Image.alpha_composite(fr, L["end"])
            fr = Image.alpha_composite(fr, L["badge"]).convert("RGB")
            if cover is None and tt >= 1.0:
                cover = fr.copy()
            enc.stdin.write(fr.tobytes()); fno += 1
    enc.stdin.close(); enc.wait()
    if enc.returncode:
        raise RuntimeError("ffmpeg failed while encoding the video.")
    (cover or fr).save(poster, quality=92)

    ins, ch = [], []
    for i, (st, vf) in enumerate(zip(starts, voice_files)):
        ins += ["-i", str(vf)]
        ms = int(st * 1000)
        ch.append(f"[{i + 1}:a]aresample=48000,adelay={ms}|{ms}[a{i}]")
    n = len(starts)
    fc = (";".join(ch) + ";" + "".join(f"[a{i}]" for i in range(n)) +
          f"amix=inputs={n}:normalize=0,apad,atrim=0:{total:.3f},loudnorm=I=-14:TP=-1.5:LRA=11[v]")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(silent), *ins, "-filter_complex", fc,
                    "-map", "0:v", "-map", "[v]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-shortest", str(out)], check=True)
    silent.unlink(missing_ok=True)


# ------------------------------------------------------------------ build --

def describe(spec: dict) -> str:
    from . import theme as T
    parts = [spec["description"].strip(), ""]
    parts += ["Sources:"] + [f"• {s['claim']}: {s['url']}" for s in spec["sources"]]
    parts += ["", T.END_CTA]
    return "\n".join(parts)


def scenes_for_review(spec: dict, shots: list[dict]) -> list[dict]:
    """What the review app shows: every claim with its source, every car named on screen."""
    scenes = [{"type": "stat", "label": s["claim"], "source": s["url"]} for s in spec["sources"]]
    seen = []
    for sh in shots:
        if sh["label"] not in seen:
            seen.append(sh["label"])
    scenes += [{"type": "clip", "label": name} for name in seen]
    scenes += [{"type": "line", "text": ln["say"], "caption": ln.get("caption")} for ln in spec["lines"]]
    return scenes


def build(slug: str, engine: str | None = None) -> int | None:
    from . import db, voice
    idx = load_index()
    spec = load_spec(slug)
    for w in validate(spec, idx):
        print(f"  note: {w}")
    d = WORK / slug
    vdir = d / "voice"
    vdir.mkdir(parents=True, exist_ok=True)
    files, durs = [], []
    for i, ln in enumerate(spec["lines"]):
        p = vdir / f"line_{i}.mp3"
        stamp = vdir / f"line_{i}.txt"
        tag = f"{engine or ''}|{ln['say']}"
        if not (p.exists() and stamp.exists() and stamp.read_text() == tag):
            print(f"  voice {i + 1}/{len(spec['lines'])}: {ln['say']}")
            voice.say(ln["say"], p, engine)
            stamp.write_text(tag)
        files.append(p); durs.append(voice.duration(p))
    shots, starts, total = plan(spec, idx, durs)
    if total > HARD_MAX:
        raise RuntimeError(f"The voiceover runs {total:.1f}s; cut lines until it is under {TARGET_MAX:.0f}s.")
    out, poster = d / f"{slug}.mp4", d / f"{slug}.jpg"
    print(f"  rendering {total:.1f}s, {len(shots)} shots")
    render(spec, idx, shots, starts, total, files, out, poster)
    (d / "shots.json").write_text(json.dumps(shots, indent=1))
    db.init()
    db.supersede(str(out))
    vid = db.add_video(None, spec["title"], describe(spec), spec.get("tags", []),
                       scenes_for_review(spec, shots), str(out), str(poster))
    if spec.get("pinned_comment"):
        db.note_video(vid, f"pin: {spec['pinned_comment']}")
    spec["built"] = vid
    (d / "footage.json").write_text(json.dumps(spec, indent=1, ensure_ascii=False))
    print(f"draft #{vid} → {out}  ({total:.1f}s)")
    return vid


def queue(limit: int | None = None, engine: str | None = None) -> list[int]:
    """Build every spec marked "ready" that has not been built yet, oldest first."""
    specs = sorted(WORK.glob("*/footage.json"), key=lambda p: p.stat().st_mtime)
    made = []
    for p in specs:
        if limit is not None and len(made) >= limit:
            break
        spec = json.loads(p.read_text())
        if not spec.get("ready") or spec.get("built"):
            continue
        slug = p.parent.name
        print(f"Footage Short: {slug}")
        try:
            vid = build(slug, engine)
            if vid:
                made.append(vid)
        except (SpecError, RuntimeError) as exc:
            print(f"    not built: {exc}")
        except Exception as exc:                          # noqa: BLE001
            print(f"    failed: {type(exc).__name__}: {str(exc)[:200]}")
    return made


def nightly() -> list[int]:
    """Called by the nightly run. Off unless config.yaml has footage_shorts: {nightly: N}."""
    n = int((CFG.get("footage_shorts") or {}).get("nightly", 0) or 0)
    if n <= 0:
        return []
    return queue(limit=n)


# -------------------------------------------------------------------- cli --

def _cli(argv: list[str]) -> int:
    if not argv or argv[0] in {"-h", "--help"}:
        print(__doc__); return 0
    cmd, rest = argv[0], argv[1:]
    engine = None
    if "--voice" in rest:
        j = rest.index("--voice"); engine = rest[j + 1] if j + 1 < len(rest) else None
        rest = rest[:j] + rest[j + 2:]
    try:
        if cmd == "clips":
            idx = load_index()
            cl = find_clips(idx, " ".join(rest)) if rest else idx["clips"]
            for c in cl:
                print(f"{c['id']:<58} {c['t1'] - c['t0']:4.1f}s  {c['car']}")
            print(f"{len(cl)} clip(s)")
            return 0
        if cmd == "check" and rest:
            idx = load_index(); spec = load_spec(rest[0])
            for w in validate(spec, idx):
                print(f"  note: {w}")
            print(f"OK: about {estimate_seconds(spec):.0f}s, {len(spec['lines'])} lines.")
            return 0
        if cmd == "build" and rest:
            return 0 if build(rest[0], engine) else 1
        if cmd == "queue":
            made = queue(engine=engine)
            print(f"{len(made)} footage Short(s) built.")
            return 0
    except SpecError as exc:
        print(f"refused: {exc}")
        return 1
    print(__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
