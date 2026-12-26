"""Real-footage Shorts: the footage index, the spec gate and the shot plan.

These run without rendering anything: the plan and the checks are where a
wrong car or an unsourced claim would get in, so that is what is tested.
"""
import json

import pytest

from autoedits import footage_shorts as F


@pytest.fixture(scope="module")
def idx():
    return F.load_index()


def spec(**over):
    s = {
        "title": "Escort Cosworth, Delta Integrale, Evo VI – why carmakers HAD to build these",
        "description": "These road cars exist because rally rules forced them to.",
        "tags": ["homologation"],
        "sources": [{"claim": "Group A: 5,000 cars in 12 months", "url": "https://en.wikipedia.org/wiki/Group_A"}],
        "lines": [
            {"say": "These road cars exist because racing rules forced them to.",
             "caption": "THE RULES|MADE THEM DO IT", "cars": ["evo vi", "delta"]},
            {"say": "Ford built two and a half thousand Escort Cosworths.", "cars": ["escort"]},
            {"say": "Escort, Delta or Evo?", "cars": ["escort", "delta"]},
        ],
        "end": ["Escort, Delta", "or Evo?"],
        "pinned_comment": "Escort, Delta or Evo?",
    }
    s.update(over)
    return s


# ------------------------------------------------------------------ index --

def test_every_source_is_already_blurred(idx):
    assert idx["sources"]
    assert all(s["blurred"] is True for s in idx["sources"].values())


def test_unblurred_source_is_refused(tmp_path, idx):
    bad = json.loads(json.dumps(idx))
    bad["sources"]["grand12"]["blurred"] = False
    p = tmp_path / "i.json"; p.write_text(json.dumps(bad))
    with pytest.raises(F.SpecError, match="blurred"):
        F.load_index(p)


def test_clips_are_usable_and_ids_unique(idx):
    ids = [c["id"] for c in idx["clips"]]
    assert len(ids) == len(set(ids))
    for c in idx["clips"]:
        assert c["source"] in idx["sources"]
        assert c["t1"] - c["t0"] >= 0.8, c["id"]


def test_clips_do_not_overlap_within_a_source(idx):
    for key in idx["sources"]:
        cl = sorted((c for c in idx["clips"] if c["source"] == key), key=lambda c: c["t0"])
        for a, b in zip(cl, cl[1:]):
            assert a["t1"] <= b["t0"], (a["id"], b["id"])


def test_find_clips_by_partial_name(idx):
    assert {c["car"] for c in F.find_clips(idx, "escort")} == {"Ford Escort RS Cosworth"}
    assert F.find_clips(idx, "patrol y61")
    assert not F.find_clips(idx, "koenigsegg")


# ------------------------------------------------------------------- spec --

def test_good_spec_passes(idx):
    assert F.validate(spec(), idx) == []


def test_spec_without_sources_is_refused(idx):
    with pytest.raises(F.SpecError, match="sources"):
        F.validate(spec(sources=[]), idx)
    with pytest.raises(F.SpecError, match="sources"):
        F.validate(spec(sources=[{"claim": "x", "url": "not a link"}]), idx)


def test_car_with_no_footage_is_refused(idx):
    s = spec(); s["lines"][1]["cars"] = ["koenigsegg jesko"]
    with pytest.raises(F.SpecError, match="no footage"):
        F.validate(s, idx)


def test_unknown_clip_id_is_refused(idx):
    s = spec(); s["lines"][1] = {"say": "x y z", "clips": ["grand12:nope:1"]}
    with pytest.raises(F.SpecError, match="No clip"):
        F.validate(s, idx)


def test_too_long_is_refused_and_long_is_warned(idx):
    long_line = {"say": " ".join(["word"] * 30), "cars": ["delta"]}
    with pytest.raises(F.SpecError, match="cut it"):
        F.validate(spec(lines=[long_line] * 4), idx)
    mid = {"say": " ".join(["word"] * 14), "cars": ["delta"]}
    assert any("aim under" in w for w in F.validate(spec(lines=[mid] * 5), idx))


def test_three_row_caption_is_refused(idx):
    s = spec(); s["lines"][0]["caption"] = "A|B|C"
    with pytest.raises(F.SpecError, match="two rows"):
        F.validate(s, idx)


# ------------------------------------------------------------------- plan --

def test_plan_fills_the_whole_video_and_never_runs_past_a_clip(idx):
    durs = [3.6, 3.0, 2.0]
    shots, starts, total = F.plan(spec(), idx, durs)
    assert abs(sum(s["dur"] for s in shots) - total) < 1e-6
    assert starts[0] == F.LEAD and starts == sorted(starts)
    by_id = {c["id"]: c for c in idx["clips"]}
    for sh in shots:
        c = by_id[sh["clip"]]
        assert c["t0"] <= sh["t_in"] < c["t1"]
        assert sh["t_in"] + sh["avail"] <= c["t1"] + 1e-6


def test_each_line_gets_at_least_two_shots_and_the_right_car(idx):
    shots, _, _ = F.plan(spec(), idx, [3.6, 3.0, 2.0])
    for i in range(3):
        assert len([s for s in shots if s["line"] == i]) >= 2
    assert {s["label"] for s in shots if s["line"] == 1} == {"Ford Escort RS Cosworth"}


def test_review_scenes_list_every_source_and_every_car(idx):
    shots, _, _ = F.plan(spec(), idx, [3.6, 3.0, 2.0])
    sc = F.scenes_for_review(spec(), shots)
    assert [s["source"] for s in sc if s["type"] == "stat"] == ["https://en.wikipedia.org/wiki/Group_A"]
    cars = {s["label"] for s in sc if s["type"] == "clip"}
    assert "Ford Escort RS Cosworth" in cars and "Lancia Delta Integrale" in cars


def test_description_carries_sources_and_the_ask():
    from autoedits import theme as T
    d = F.describe(spec())
    assert "https://en.wikipedia.org/wiki/Group_A" in d
    assert d.endswith(T.END_CTA)


def test_nightly_is_off_by_default(monkeypatch):
    monkeypatch.setattr(F, "CFG", {})
    called = []
    monkeypatch.setattr(F, "queue", lambda limit=None, engine=None: called.append(limit) or [])
    assert F.nightly() == [] and called == []
    monkeypatch.setattr(F, "CFG", {"footage_shorts": {"nightly": 1}})
    F.nightly()
    assert called == [1]


# ---------------------------------------------------------- word captions --

def _speech_like(path, bursts, gap=0.25, rate=16000):
    """A wav of tone bursts (seconds each) separated by silent gaps."""
    import math, struct, wave
    frames = bytearray()
    for k, sec in enumerate(bursts):
        frames += b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * 220 * i / rate)))
                           for i in range(int(sec * rate)))
        if k < len(bursts) - 1:
            frames += b"\0\0" * int(gap * rate)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(rate); w.writeframes(bytes(frames))


def test_word_times_cover_the_line_in_order_and_pin_to_pauses(tmp_path):
    from autoedits import wordcaps
    wav = tmp_path / "line.wav"
    _speech_like(wav, [1.0, 1.0])
    words = "Residents get two cars. Each extra one costs a fee."
    t = wordcaps.word_times(wav, words)
    assert [w for w, _, _ in t] == words.split()
    assert all(a < b for _, a, b in t)
    assert all(t[k][2] <= t[k + 1][1] + 1e-9 for k in range(len(t) - 1))
    # "cars." ends at the pause, "Each" starts after it
    assert abs(t[3][2] - 1.0) < 0.05 and abs(t[4][1] - 1.25) < 0.05
    assert t[-1][2] <= 2.26


def test_chunks_break_on_punctuation_and_join_plus_tokens():
    from autoedits import wordcaps
    timed = [(w, i, i + 1) for i, w in enumerate("Three dates in twenty twenty-seven change UAE driving.".split())]
    ch = wordcaps.chunks(timed, "Three dates in 2027 + change UAE driving.".split())
    shown = [[w for w, _, _ in c] for c in ch]
    assert shown == [["Three", "dates", "in"], ["2027", "change", "UAE"], ["driving."]]
    assert ch[1][0][1:] == (3, 5)  # "2027" spans both spoken words


def test_show_text_must_match_the_spoken_words(idx):
    s = spec()
    s["lines"][0]["show"] = "These cars exist"
    with pytest.raises(F.SpecError):
        F.validate(s, idx)
    s["lines"][0]["show"] = "These road cars exist because racing rules forced them to."
    F.validate(s, idx)
