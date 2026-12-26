"""The retention loop: viewer data in, a short fact-free brief out.

    python tests/test_retention.py
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import retention as RT     # noqa: E402
from autoedits import script as S         # noqa: E402

TODAY = date(2026, 12, 23)


def _curve(drop_at: float, depth: float = 0.4):
    """100 points; flat at 1.0, falls by `depth` just after `drop_at`."""
    return [{"elapsedVideoTimeRatio": i / 100,
             "audienceWatchRatio": 1.0 if i / 100 < drop_at else 1.0 - depth}
            for i in range(1, 101)]


ROWS = [{"video": f"v{i}", "title": f"Car {i} price in UAE AED {i}9,900",
         "length_s": 30, "views": 500 - i} for i in range(4)]
CURVES = {"v0": _curve(0.5, 0.5), "v1": _curve(0.2, 0.2),
          "v2": _curve(0.8, 0.3), "v3": _curve(0.5, 0.1)}
TIMELINES = {
    "v0": [("hook", 0, 5, "Car zero costs AED 89,900"),
           ("stat", 5, 20, "It costs 89,900 and makes 150 hp"),
           ("verdict", 20, 30, "Buy it")],
    "v1": [("hook", 0, 10, "Quick one"), ("stat", 10, 30, "Price 70,000")],
}


def _notes():
    return RT.build_notes(ROWS, CURVES.get, lambda v: TIMELINES.get(v, []),
                          today=TODAY)


def test_the_drop_is_tied_to_the_scene_and_line_on_screen():
    notes = _notes()
    v0 = next(v for v in notes["videos"] if v["video"] == "v0")
    assert v0["drop_scene"] == "stat", v0
    assert v0["drop_line"].startswith("It costs"), v0
    v1 = next(v for v in notes["videos"] if v["video"] == "v1")
    assert v1["drop_scene"] == "hook", v1
    assert notes["drop_scenes"] == {"stat": 1, "hook": 1}, notes["drop_scenes"]
    v2 = next(v for v in notes["videos"] if v["video"] == "v2")
    assert "drop_line" not in v2, "a video with no spec got a made-up line"


def test_numbers_never_reach_the_writer():
    notes = _notes()
    block = RT.prompt_block(notes, today=TODAY)
    assert block, "a fresh brief from 4 videos should not be empty"
    assert "89,900" not in block and "89900" not in block, block
    assert not any(ch.isdigit() for w in notes["worst_lines"] for ch in w["line"]), \
        notes["worst_lines"]
    assert "NOT facts" in block


def test_worst_line_first():
    notes = _notes()
    assert notes["worst_lines"][0]["lost"] >= notes["worst_lines"][-1]["lost"]


def test_stale_or_thin_notes_say_nothing():
    notes = _notes()
    assert RT.prompt_block(notes, today=date(2027, 2, 1)) == "", "stale notes leaked"
    thin = dict(notes, videos=notes["videos"][:2])
    assert RT.prompt_block(thin, today=TODAY) == "", "two videos is not a pattern"
    assert RT.prompt_block({}, today=TODAY) == ""
    assert RT.prompt_block({"updated": "garbage"}, today=TODAY) == ""


def test_low_view_videos_are_left_out():
    rows = ROWS + [{"video": "tiny", "title": "x", "length_s": 30, "views": 5}]
    curves = dict(CURVES, tiny=_curve(0.1, 0.9))
    notes = RT.build_notes(rows, curves.get, lambda v: [], today=TODAY)
    assert "tiny" not in {v["video"] for v in notes["videos"]}


def test_refresh_skips_fresh_notes(tmp_path=None):
    import tempfile
    with tempfile.TemporaryDirectory() as tmp:
        old = RT.NOTES
        RT.NOTES = Path(tmp) / "notes.json"
        try:
            RT.save(dict(_notes(), updated="2026-12-20"), RT.NOTES)
            msg = RT.refresh(today=TODAY)
            assert "next refresh" in msg, msg      # no Analytics call was made
        finally:
            RT.NOTES = old


def test_the_script_prompt_carries_the_brief_and_survives_a_broken_one():
    real = RT.prompt_block
    try:
        RT.prompt_block = lambda: "VIEWER BRIEF\n\n"
        assert S._retention_brief() == "VIEWER BRIEF\n\n"

        def boom():
            raise RuntimeError("bad notes")
        RT.prompt_block = boom
        assert S._retention_brief() == "", "a broken brief must not break the night"
    finally:
        RT.prompt_block = real


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
