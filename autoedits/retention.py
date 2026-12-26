"""
The retention loop: what your own viewers did, fed back to the script writer.

    python -m autoedits.retention          # refresh now and print the brief
    python -m autoedits.retention --show   # print the saved brief, no API calls

analytics.py already reads each top video's retention curve and finds the
steepest drop. That finding used to end up in a terminal nobody reread. This
module keeps it: once a week it saves, per video, how many viewers were still
there at 3 seconds and at the end, when the most of them left, and — for
videos this pipeline built — which scene and which spoken line was on screen
at that moment. The nightly writer then gets a few lines of it in its prompt.

What the writer is given is deliberately small and fact-free:

  * patterns, never figures: numbers in quoted lines are replaced with "#",
    so a price from an old video can never drift into tonight's script;
  * labelled as viewer behaviour, not facts, and told never to quote it;
  * only when the notes are recent (RETENTION_FRESH_DAYS) and cover at least
    RETENTION_MIN_VIDEOS videos. Otherwise the prompt is exactly as before.

A failure here never costs a night: refresh() is called inside a try in the
pipeline, and prompt_block() returns "" on anything it cannot read.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
from datetime import date, datetime
from pathlib import Path

from .config import ROOT

NOTES = ROOT / "data" / "retention_notes.json"

REFRESH_EVERY_DAYS = 7       # one Analytics pass a week is plenty for ~30 videos
RETENTION_FRESH_DAYS = 21    # older notes describe a channel that has moved on
RETENTION_MIN_VIDEOS = 3     # fewer is an anecdote, not a pattern
EXAMPLE_LINES = 3            # lines quoted to the writer, worst drop first
BRIEF_MAX_CHARS = 900        # the prompt is near its token budget already

_NUM = re.compile(r"\d[\d,.]*")


def mask_numbers(text: str) -> str:
    """'AED 64,900 for the Duster' -> 'AED # for the Duster'."""
    return _NUM.sub("#", text or "").strip()


def narrated_timeline(youtube_id: str) -> list[tuple[str, float, float, str]]:
    """(scene type, start s, end s, narration) for a video this pipeline made.

    The same files analytics.scene_timeline reads, plus the spoken line, which
    is what a script writer can actually change. [] for anything else (manual
    footage Shorts, long videos), which simply get no line attached.
    """
    from . import db
    try:
        with db.conn() as c:
            row = c.execute("SELECT video_path FROM videos WHERE youtube_id=?",
                            (youtube_id,)).fetchone()
    except Exception:                                 # noqa: BLE001
        return []
    if not row or not row["video_path"]:
        return []
    d = Path(row["video_path"]).parent
    try:
        spec = json.loads((d / "spec.json").read_text())
        durs = json.loads((d / "durations.json").read_text())
    except (OSError, ValueError):
        return []
    out, t = [], 0.0
    for sc, dur in zip(spec.get("scenes") or [], durs):
        out.append((sc.get("type", "?"), t, t + float(dur),
                    (sc.get("narration") or "").strip()))
        t += float(dur)
    return out


def _scene_at(timeline, second: float):
    for item in timeline:
        if item[1] <= second < item[2]:
            return item
    return timeline[-1] if timeline else None


def build_notes(rows: list[dict], curve_of, timeline_of=narrated_timeline,
                today: date | None = None, top: int = 10,
                min_views: int = 30) -> dict:
    """Per-video findings and channel-level lessons from analytics rows.

    `rows` are analytics.by_video() rows (video, title, length_s, views).
    `curve_of(video_id)` returns the 100-point curve; injected so tests and
    the CLI share one code path without touching Google.
    """
    from .analytics import EARLY_SECONDS, _at, biggest_drop

    today = today or date.today()
    picks = [r for r in rows if (r.get("views") or 0) >= min_views
             and r.get("length_s")][:top]
    videos = []
    for r in picks:
        curve = curve_of(r["video"])
        if not curve:
            continue
        length = float(r["length_s"])
        early = _at(curve, min(1.0, EARLY_SECONDS / length))
        end = _at(curve, 1.0)
        drop = biggest_drop(curve, length)
        v = {"video": r["video"], "title": r.get("title", ""),
             "views": int(r.get("views") or 0), "length_s": length,
             "stayed_3s": round(early, 3) if early is not None else None,
             "stayed_end": round(end, 3) if end is not None else None}
        if drop:
            v["drop_from_s"], v["drop_to_s"] = round(drop[0], 1), round(drop[1], 1)
            v["drop_share"] = round(drop[2], 3)
            hit = _scene_at(timeline_of(r["video"]), drop[0])
            if hit:
                v["drop_scene"], v["drop_line"] = hit[0], hit[3]
        videos.append(v)

    held = [v["stayed_3s"] for v in videos if v.get("stayed_3s") is not None]
    ends = [v["stayed_end"] for v in videos if v.get("stayed_end") is not None]
    blame: dict[str, int] = {}
    for v in videos:
        if v.get("drop_scene"):
            blame[v["drop_scene"]] = blame.get(v["drop_scene"], 0) + 1
    worst_lines = sorted((v for v in videos if v.get("drop_line")),
                         key=lambda v: -v.get("drop_share", 0))[:EXAMPLE_LINES]
    best_hooks = sorted((v for v in videos if v.get("stayed_3s") is not None),
                        key=lambda v: -v["stayed_3s"])[:2]
    return {
        "updated": today.isoformat(),
        "videos": videos,
        "median_stayed_3s": round(statistics.median(held), 3) if held else None,
        "median_stayed_end": round(statistics.median(ends), 3) if ends else None,
        "drop_scenes": dict(sorted(blame.items(), key=lambda kv: -kv[1])),
        "worst_lines": [{"line": mask_numbers(v["drop_line"]),
                         "scene": v.get("drop_scene"),
                         "lost": v["drop_share"]} for v in worst_lines],
        "best_hooks": [{"title": mask_numbers(v["title"]),
                        "stayed_3s": v["stayed_3s"]} for v in best_hooks],
    }


def save(notes: dict, path: Path | None = None) -> None:
    path = path or NOTES
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(notes, indent=2, ensure_ascii=False))


def load(path: Path | None = None) -> dict | None:
    path = path or NOTES
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _age_days(notes: dict, today: date) -> int | None:
    try:
        return (today - datetime.strptime(notes["updated"], "%Y-%m-%d").date()).days
    except (KeyError, TypeError, ValueError):
        return None


def prompt_block(notes: dict | None = None, today: date | None = None) -> str:
    """The few lines the script writer sees, or "" when there is nothing sound."""
    try:
        notes = load() if notes is None else notes
        today = today or date.today()
        if not notes:
            return ""
        age = _age_days(notes, today)
        if age is None or age > RETENTION_FRESH_DAYS:
            return ""
        vids = notes.get("videos") or []
        if len(vids) < RETENTION_MIN_VIDEOS:
            return ""
        lines = [f"Viewer behaviour from this channel's last {len(vids)} "
                 f"videos (YouTube Analytics, {notes['updated']}). These are "
                 "lessons about pacing, NOT facts: never quote them or reuse "
                 "their wording."]
        m3 = notes.get("median_stayed_3s")
        if m3 is not None:
            # Over 1.0 means replays outweigh the early swipes, common on Shorts.
            share = ("Most viewers" if m3 >= 1 else
                     f"Typically {round(100 * m3)}% of viewers")
            lines.append(f"- {share} are still watching at 3 seconds. The hook "
                         "must earn the next second: name the car or the key "
                         "number at once.")
        scenes = notes.get("drop_scenes") or {}
        kind, k = next(iter(scenes.items())) if scenes else (None, 0)
        if k >= 2:                    # one video is an anecdote
            lines.append(f"- The most viewers leave during {kind} scenes "
                         f"({k} of {len(vids)} videos). Keep those short and "
                         "make each one say something new.")
        worst = notes.get("worst_lines") or []
        if worst:
            quoted = "; ".join(f"\"{w['line'][:90]}\"" for w in worst)
            lines.append(f"- Lines on screen when the most viewers left: {quoted}. "
                         "Don't pace or open scenes like these.")
        best = notes.get("best_hooks") or []
        if best:
            quoted = "; ".join(f"\"{b['title'][:70]}\"" for b in best)
            lines.append(f"- Videos whose openings held best: {quoted}.")
        text = "\n".join(lines)
        return (text[:BRIEF_MAX_CHARS].rsplit("\n", 1)[0]
                if len(text) > BRIEF_MAX_CHARS else text) + "\n\n"
    except Exception:                                 # noqa: BLE001
        return ""


def refresh(force: bool = False, today: date | None = None) -> str:
    """Re-read Analytics if the notes are a week old. Returns what happened.

    Called by the nightly pipeline before tonight's scripts are written.
    """
    today = today or date.today()
    old = load()
    age = _age_days(old, today) if old else None
    if not force and age is not None and age < REFRESH_EVERY_DAYS:
        return f"retention notes are {age} day(s) old; next refresh in " \
               f"{REFRESH_EVERY_DAYS - age}"
    from . import analytics
    rows = analytics.by_video(28)
    if not rows:
        return "no Analytics rows came back; retention notes left as they were"
    notes = build_notes(rows, analytics.retention_curve, today=today,
                        top=analytics.RETENTION_TOP,
                        min_views=analytics.RETENTION_MIN_VIEWS)
    if not notes["videos"]:
        return "no video had enough views for a curve; notes left as they were"
    save(notes)
    return f"retention notes refreshed from {len(notes['videos'])} video(s)"


if __name__ == "__main__":
    if "--show" not in sys.argv:
        print(refresh(force=True))
    block = prompt_block()
    print("\nWhat the script writer sees:\n")
    print(block or "(nothing: notes missing, stale, or under "
          f"{RETENTION_MIN_VIDEOS} videos)")
