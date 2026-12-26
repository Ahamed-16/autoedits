"""Regression tests for topic selection and the nightly run's reporting.

Both bugs here produced the same symptom — "0 draft(s) ready" for two nights
running — and neither raised anything. One starved the queue; the other threw
away the sentence that would have explained it.

    python tests/test_queue.py
"""

from __future__ import annotations

import io
import sys
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import db as D                      # noqa: E402
from autoedits import pipeline as P                # noqa: E402


def _sim(query: str, title: str) -> float:
    a, b = D._subject(query), D._subject(title)
    return D._similarity(a, b, D._idf([a, b]))


def test_a_one_word_subject_is_not_swallowed_by_a_longer_title():
    """The bug that starved the queue.

    "cheapest cars in uae" reduces to {cheapest} once stopwords go. Dividing
    by the shorter subject made containment automatic, so it scored 1.00
    against any title containing the word — and 305 of the top 400 queued
    topics were refused this way while 1,186 topics with data sat behind the
    guard.
    """
    s = _sim("cheapest cars in uae",
             "Toyota GR prices in UAE - which one is cheapest")
    assert s < D.SAME_TOPIC, (
        f"a one-word subject scored {s:.2f} against an unrelated title; "
        f"anything >= {D.SAME_TOPIC} blocks it")


def test_a_genuine_rephrasing_is_still_refused():
    """The behaviour the guard exists for, which the fix must not weaken."""
    for q in ("black points uae", "how to check black points in uae"):
        s = _sim(q, "How to Check Black Points in UAE")
        assert s >= D.SAME_TOPIC, f"{q!r} scored only {s:.2f}; it is the same video"


class _Stop(Exception):
    pass


def _render_spec(spec, entry="from_spec", voice_exists=False):
    """Run a render path on a spec in a throwaway work dir. Returns
    (what it printed, whether the voice step was reached, superseded paths)."""
    import json, tempfile
    from autoedits import pipeline as Pm, voice as V
    reached, superseded = [], []
    real = (Pm.WORK, V.narrate, Pm.R.render, Pm.db.supersede, Pm.db.add_video,
            Pm.R.thumbnail, Pm.db.init)
    with tempfile.TemporaryDirectory() as tmp:
        Pm.WORK = Path(tmp)
        d = Path(tmp) / "slug"
        d.mkdir()
        (d / "spec.json").write_text(json.dumps(spec))
        if voice_exists:
            (d / "voice.mp3").write_bytes(b"x")

        def narrate(*a, **k):
            reached.append("voice")
            raise _Stop()
        V.narrate = narrate
        Pm.R.render = lambda *a, **k: reached.append("render")
        Pm.R.thumbnail = lambda *a, **k: None
        Pm.db.init = lambda: None
        Pm.db.supersede = lambda p, *a, **k: superseded.append(p) or 0
        Pm.db.add_video = lambda *a, **k: 1
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                getattr(Pm, entry)("slug")
        except _Stop:
            pass
        finally:
            (Pm.WORK, V.narrate, Pm.R.render, Pm.db.supersede, Pm.db.add_video,
             Pm.R.thumbnail, Pm.db.init) = real
    return buf.getvalue(), reached, superseded


_GOOD = {"title": "Toyota Hilux 2027 price in UAE", "tags": [], "scenes": [
    {"type": "hook", "text": "Hilux price?", "narration": "What does a Hilux cost?"},
    {"type": "stat", "label": "Hilux from", "value": 120900, "prefix": "AED",
     "source": "https://www.toyota.ae/en/new-cars/hilux",
     "narration": "The Hilux starts at 120,900 dirhams."},
    {"type": "compare", "title": "Hilux price range", "prefix": "AED",
     "rows": [{"name": "Hilux GL", "value": 120900}, {"name": "Hilux top trim", "value": 164900}],
     "source": "https://www.toyota.ae/en/new-cars/hilux",
     "narration": "The Hilux runs from 120,900 to 164,900 dirhams across its trims."},
    {"type": "verdict", "text": "Start with the GL.", "narration": "Start with the GL."},
    {"type": "question", "text": "Petrol or diesel?", "narration": "Petrol or diesel?"}]}


def test_from_spec_refuses_a_failing_script_before_the_voice():
    """--from-spec ran only the sourcing gate, so a hand-edited spec with a
    template line in it went straight to the voice and the render."""
    import copy
    bad = copy.deepcopy(_GOOD)
    bad["scenes"][4]["narration"] = "Answer in four words."
    text, reached, _ = _render_spec(bad)
    assert "refused" in text and "four words" in text, text
    assert reached == [], f"reached {reached} with a failing script"


def test_from_spec_lets_a_clean_script_through():
    text, reached, _ = _render_spec(_GOOD)
    assert reached == ["voice"], (reached, text)


def test_rebuild_checks_and_retires_the_old_draft():
    import copy
    bad = copy.deepcopy(_GOOD)
    bad["scenes"][4]["narration"] = "Answer in four words."
    text, reached, _ = _render_spec(bad, "rebuild", voice_exists=True)
    assert "refused" in text and reached == [], (text, reached)
    text, reached, superseded = _render_spec(_GOOD, "rebuild", voice_exists=True)
    assert reached == ["render"], (reached, text)
    assert superseded, "the rebuilt draft did not retire the old one"


def test_a_price_in_a_title_does_not_hide_a_repeat():
    """#137 "Best budget car in the UAE under 40,000 dirhams" and #138 "best
    budget car in uae dubai" were built on consecutive nights. The price
    words diluted #137's subject to 0.20 against a cooldown of 0.28."""
    s = _sim("best budget car in uae dubai",
             "Best budget car in the UAE under 40,000 dirhams")
    assert s >= D.TOO_SOON, f"only {s:.2f}; these are the same video"
    s = _sim("best budget car in uae dubai", "Best budget car in UAE Dubai under 40k")
    assert s >= D.TOO_SOON, f"only {s:.2f} with a '40k' price"


def test_a_bike_topic_is_not_a_repeat_of_a_car_video():
    """Dropping "motorcycle" as a stopword turned "motorcycle licence age in
    uae" into {licence, age}, refused as a repeat of a black-points video."""
    s = _sim("motorcycle licence age in uae",
             "How to Check Black Points on License in Dubai")
    assert s < D.TOO_SOON, f"scored {s:.2f} against an unrelated car video"
    s = _sim("motorcycle insurance cost in uae", "Car insurance cost in UAE")
    assert s < D.SAME_TOPIC, f"a bike topic scored {s:.2f} against its car twin"


def _queue_db(fn):
    """Run fn against a throwaway database."""
    import tempfile
    old = D.DB_PATH
    with tempfile.TemporaryDirectory() as tmp:
        D.DB_PATH = Path(tmp) / "t.db"
        try:
            D.init()
            return fn()
        finally:
            D.DB_PATH = old


def _made(title):
    with D.conn() as c:
        c.execute("INSERT INTO videos(topic_id,status,title,description,tags,"
                  "scenes,video_path,poster_path,created_at) "
                  "VALUES (0,'draft',?,'','[]','[]','','',?)", (title, D.now()))


def _history():
    """A history shaped like the channel's: "cost" in many titles, "licence"
    in one — which is what makes the shared word decide. 30 cost videos also
    push the licence video out of the ten-night cooldown."""
    _made("Motorcycle licence age in UAE")
    for i in range(30):
        _made(f"Car model {i} running cost in UAE")


def test_an_evergreen_line_skips_only_the_permanent_guard():
    """"motorcycle licence cost" is a different video from "licence age",
    but scored 0.56 on the shared word and would never have been built."""
    def run():
        _history()
        D.promote_topic("motorcycle licence cost in dubai", "evergreen", 900)
        return [r["query"] for r in D.next_topics(5)], \
            D.why_blocked("motorcycle licence cost in dubai")
    picked, why = _queue_db(run)
    assert "motorcycle licence cost in dubai" in picked, picked
    assert why is None, why


def test_an_autocomplete_line_keeps_the_permanent_guard():
    def run():
        _history()
        D.promote_topic("motorcycle licence cost in dubai", "autocomplete", 900)
        return [r["query"] for r in D.next_topics(5)]
    assert "motorcycle licence cost in dubai" not in _queue_db(run)


def test_an_evergreen_line_still_waits_out_the_cooldown():
    def run():
        _made("Motorcycle licence age in UAE")
        D.promote_topic("motorcycle licence cost in dubai", "evergreen", 900)
        return [r["query"] for r in D.next_topics(5)]
    assert "motorcycle licence cost in dubai" not in _queue_db(run)


def test_loading_the_list_names_a_true_repeat():
    def run():
        _made("How to Check Black Points in UAE")
        return D.repeats_of(["black points uae", "motorcycle helmet fine in uae"])
    found = _queue_db(run)
    assert [q for q, _, _ in found] == ["black points uae"], found


def test_the_evergreen_loader_prints_the_warning():
    """Runs the real loader. No other test imported topics.py, and a broken
    string literal in this warning once got past the whole suite."""
    from autoedits import topics as T
    def run():
        _made("How to Check Black Points in UAE")
        real = T.load_evergreen
        T.load_evergreen = lambda: ["black points uae", "motorcycle helmet fine in uae"]
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                T.seed_evergreen(verbose=True)
            return buf.getvalue()
        finally:
            T.load_evergreen = real
    text = _queue_db(run)
    assert "already made" in text and "black points uae" in text, text
    assert "helmet" not in text.split("already made", 1)[1], text


def test_different_bike_topics_are_not_near_repeats():
    """The pool marker is not a subject word. Counted, it made every pair of
    bike topics look related, and one bike video blocked the bike queue."""
    for q in ("motorcycle helmet fine in uae", "motorcycle insurance cost in uae",
              "motorcycle red light fine in uae", "ducati prices in uae"):
        s = _sim(q, "Motorcycle licence age in UAE")
        assert s < D.TOO_SOON, f"{q!r} scored {s:.2f} against an unrelated bike video"


def test_two_wordings_of_one_bike_topic_still_match():
    s = _sim("bike licence age uae", "Motorcycle licence age in UAE")
    assert s >= D.SAME_TOPIC, f"only {s:.2f}; these are the same video"


def test_an_unrelated_topic_scores_nothing():
    assert _sim("budget suv in uae", "Tyre tread law in UAE: avoid fines") == 0.0


def _run_with(topics, covered):
    """Run the nightly selection with the queue and coverage stubbed out."""
    text, out, _ = _run_built(topics, covered, 5)
    return text, out


def _run_built(topics, covered, n, mine=()):
    """As _run_with, also returning the queries make_one was handed, in order."""
    real_next, real_facts, real_make = D.next_topics, P.facts_for, P.make_one
    real_mine, real_fail = D.hand_written, D.note_topic_failure
    D.note_topic_failure = lambda topic_id: 0
    D.hand_written = lambda: set(mine)
    built = []
    D.next_topics = lambda k, match=None: [
        {"id": i, "query": q} for i, q in enumerate(topics)
        if match is None or match(q)][:k]
    P.facts_for = lambda q: "a row\nanother row" if q in covered else ""
    P.make_one = lambda row: built.append(row["query"])
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            out = P.run(n)
        return buf.getvalue(), out, built
    finally:
        D.next_topics, P.facts_for, P.make_one = real_next, real_facts, real_make
        D.hand_written, D.note_topic_failure = real_mine, real_fail


# Real phrases: a made-up one like "car topic 3 in uae" is now, correctly,
# skipped as junk ("topic" names nothing in the data).
CAR_TOPICS = ["toyota land cruiser price in uae", "nissan patrol price in uae",
              "byd seal price in uae", "hyundai tucson price in uae",
              "kia sportage price in uae"]


def test_one_slot_a_night_goes_to_a_covered_bike_topic(monkeypatch):
    """Bike topics sit far below the car topics by score. The reserved slot
    is the only way one is ever built."""
    # config.yaml sets bike_slots_per_night: 0 since 22 Dec 2026; this test is
    # about the slot itself, so pin it on rather than read the live setting.
    monkeypatch.setattr(P, "BIKE_SLOTS", 1)
    cars = CAR_TOPICS
    text, _, built = _run_built(cars + ["cheapest motorcycle in uae"],
                                set(cars) | {"cheapest motorcycle in uae"}, 3)
    assert built[0] == "cheapest motorcycle in uae", built
    assert built[1:] == cars[:2], f"the car slots were not filled in order: {built}"


def test_an_unbacked_bike_slot_goes_back_to_the_cars(monkeypatch):
    monkeypatch.setattr(P, "BIKE_SLOTS", 1)
    cars = CAR_TOPICS
    text, _, built = _run_built(cars + ["yamaha r1 price in uae"], set(cars), 3)
    assert built == cars[:3], built
    assert "slot goes to a car topic" in text, text


def test_a_night_with_nothing_to_build_says_what_to_do():
    """The `else` that got re-bound.

    Inserting the uncovered listing between `if topics:` and its `else` moved
    that `else` onto `if uncovered:` — valid Python, silently wrong. The run
    printed the topics it could not build, skipped the sentence explaining
    what to do, and fell through instead of returning.
    """
    text, made = _run_with(["chevrolet tahoe price in dubai", "ford mustang price in dubai"],
                           covered=set())
    assert "nothing was built" in text, (
        "a night that built nothing never said so:\n" + text)
    assert "Add rows to data/cars.csv" in text, "no next step was offered"
    assert "Too little data for 2" in text, "the uncovered topics were not named"
    assert made == [], made


def test_a_productive_night_reports_what_it_built():
    text, _ = _run_with(["cheapest cars in uae", "ford mustang price in dubai"],
                        covered={"cheapest cars in uae"})
    assert "1 buildable car topic in the queue" in text, text
    assert "nothing was built" not in text, "claimed failure on a working night"
    assert "Too little data for 1" in text, "did not name the one it skipped"


def test_a_topic_with_one_row_is_not_built_but_is_listed():
    """3 Nov: 'shark abu dhabi' matched one row, could not make the two
    evidence scenes, was skipped and left queued to take a slot again."""
    real_next, real_facts, real_make = D.next_topics, P.facts_for, P.make_one
    real_mine, real_fail = D.hand_written, D.note_topic_failure
    D.note_topic_failure = lambda topic_id: 0
    D.hand_written = lambda: set()
    built = []
    topics = ["byd shark 6 price in uae", "toyota land cruiser price in uae"]
    D.next_topics = lambda k, match=None: [
        {"id": i, "query": q} for i, q in enumerate(topics)
        if match is None or match(q)][:k]
    P.facts_for = lambda q: "one row" if "shark" in q else "a row\nanother row"
    P.make_one = lambda row: built.append(row["query"])
    try:
        buf = io.StringIO()
        with redirect_stdout(buf):
            P.run(3)
    finally:
        D.next_topics, P.facts_for, P.make_one = real_next, real_facts, real_make
        D.hand_written, D.note_topic_failure = real_mine, real_fail
    text = buf.getvalue()
    assert built == ["toyota land cruiser price in uae"], built
    assert "byd shark 6 price in uae (1 row)" in text, text


def test_a_buildable_topic_below_the_window_is_found():
    """28 Oct: the window of 400 was cut BEFORE the data check. 349 of the top
    400 were repeats and the rest mostly had no data, so the run built no car
    video for five nights while 495 buildable topics sat further down."""
    import tempfile
    old = D.DB_PATH
    real_facts, real_make = P.facts_for, P.make_one
    built = []
    with tempfile.TemporaryDirectory() as tmp:
        D.DB_PATH = Path(tmp) / "t.db"
        try:
            D.init()
            for i in range(400):
                D.add_topic(f"nodata subject{i} in uae", demand=10.0 + i)
            D.add_topic("toyota land cruiser price in uae", demand=1.0)
            P.facts_for = lambda q: "a row\nanother" if q.startswith("toyota") else ""
            P.make_one = lambda row: built.append(row["query"])
            with redirect_stdout(io.StringIO()):
                P.run(2)
        finally:
            D.DB_PATH = old
            P.facts_for, P.make_one = real_facts, real_make
    assert built == ["toyota land cruiser price in uae"], built


def test_junk_is_never_built_but_your_own_phrase_is():
    topics = ["car insurance uae login", "best family car in uae kannada",
              "toyota land cruiser price in uae"]
    _, _, built = _run_built(topics, set(topics), 3)
    assert built == ["toyota land cruiser price in uae"], built
    _, _, built = _run_built(topics, set(topics), 3,
                             mine={"car insurance uae login"})
    assert "car insurance uae login" in built, "a phrase you added was filtered"


def test_junk_reason_on_real_queue_phrases():
    from autoedits.cars import junk_reason
    junk = ["car insurance uae login", "best family car in uae kannada",
            "car maintenance cost dubai airlines", "hybrid car in uae zip",
            "car tyres uae uae", "best first car in uae vlog"]
    fine = ["land cruiser 70 series uae", "toyota rav4 hybrid 2025 uae review",
            "petrol price uae", "cheapest motorcycle in uae",
            "dubai food delivery bike rider", "byd seal 7 price uae",
            "best affordable car in uae"]
    for q in junk:
        assert junk_reason(q), f"kept junk: {q!r}"
    for q in fine:
        assert junk_reason(q) is None, f"{q!r}: {junk_reason(q)}"


def test_named_cars_take_the_car_slots_with_a_rules_night_every_other_day():
    from datetime import date
    rows = [{"query": q} for q in [
        "car loan uae banks", "toyota hilux price in uae", "uae seat belt fine",
        "nissan patrol price in uae", "land cruiser 70 series uae"]]
    odd = date.fromordinal(739000 + 1)
    even = date.fromordinal(739000)
    picked = [r["query"] for r in P.prefer_named(rows, 2, set(), odd)]
    assert picked == ["toyota hilux price in uae", "nissan patrol price in uae"], picked
    picked = [r["query"] for r in P.prefer_named(rows, 2, set(), even)]
    assert picked == ["car loan uae banks", "toyota hilux price in uae"], picked
    # A topic you added by hand goes first, named or not.
    picked = [r["query"] for r in P.prefer_named(rows, 2, {"uae seat belt fine"}, odd)]
    assert picked[0] == "uae seat belt fine", picked
    # With no named topics left, the slots still fill.
    picked = P.prefer_named([{"query": "car loan uae banks"}], 2, set(), odd)
    assert len(picked) == 1


def test_names_a_car():
    from autoedits.cars import names_a_car
    for q in ["land cruiser 70 series uae", "toyota rav4 uae off road", "hilux price uae",
              "mercedes-benz g class uae"]:
        assert names_a_car(q), q
    for q in ["car loan uae banks", "best affordable car in uae", "city car in dubai",
              "free parking dubai", "car insurance uae"]:
        assert not names_a_car(q), q



def test_seeding_named_cars_leaves_config_and_evergreen_alone():
    """--seed harvests only the seeds given, and spends no YouTube quota."""
    import tempfile
    from autoedits import topics as T
    old, real = D.DB_PATH, (T.expand, T.seed_evergreen, T.competition)
    asked, comp = [], []
    with tempfile.TemporaryDirectory() as tmp:
        D.DB_PATH = Path(tmp) / "t.db"
        try:
            T.expand = lambda seed: (asked.append(seed) or
                                     {f"{seed} price": 9.0, f"{seed} review": 8.0})
            T.seed_evergreen = lambda verbose=True: (_ for _ in ()).throw(
                AssertionError("the evergreen list was reloaded"))
            T.competition = lambda q: comp.append(q)
            with redirect_stdout(io.StringIO()):
                n = T.refresh(check_competition=False, seeds=["audi q5 uae"])
            assert asked == ["audi q5 uae"], asked
            assert n == 2 and not comp
            with D.conn() as c:
                got = {r["query"] for r in c.execute("SELECT query FROM topics")}
            assert got == {"audi q5 uae price", "audi q5 uae review"}, got
        finally:
            D.DB_PATH = old
            T.expand, T.seed_evergreen, T.competition = real

def _compare(q, score=1500):
    with D.conn() as c:
        c.execute("INSERT INTO topics(query,source,demand,competition,score,created_at)"
                  " VALUES (?,?,?,?,?,?)", (q, "compare", score, 0.0, score, D.now()))


def test_a_rivalry_is_not_a_repeat_of_a_video_about_one_of_its_cars():
    """14 Nov 2026: all ten comparison topics were refused, on "price" against
    "2026 hybrid car prices UAE" and on "kicks" against "Nissan Patrol vs Kicks"."""
    def run():
        _made("Nissan Patrol vs Kicks")
        _made("2026 hybrid car prices UAE")
        for i in range(5):
            _made(f"Car model {i} running cost in UAE")
        _compare("nissan kicks vs suzuki grand vitara price in uae")
        return [r["query"] for r in D.next_topics(5)], \
            D.why_blocked("nissan kicks vs suzuki grand vitara price in uae")
    picked, why = _queue_db(run)
    assert "nissan kicks vs suzuki grand vitara price in uae" in picked, picked
    assert why is None, why


def test_a_rivalry_already_made_is_not_made_again():
    def run():
        _made("Toyota Land Cruiser vs Nissan Patrol 2026 price in UAE")
        for i in range(5):
            _made(f"Car model {i} running cost in UAE")
        _compare("nissan patrol vs toyota land cruiser price in uae")
        return [r["query"] for r in D.next_topics(5)], \
            D.why_blocked("nissan patrol vs toyota land cruiser price in uae")
    picked, why = _queue_db(run)
    assert picked == [], picked
    assert why and "already a video" in why, why


def test_one_car_is_not_in_two_comparisons_on_one_night():
    def run():
        _compare("nissan kicks vs toyota urban cruiser price in uae", 1500)
        _compare("nissan kicks vs suzuki grand vitara price in uae", 1499)
        _compare("hyundai accent vs kia k3 price in uae", 1498)
        return [r["query"] for r in D.next_topics(3)]
    picked = _queue_db(run)
    assert picked == ["nissan kicks vs toyota urban cruiser price in uae",
                      "hyundai accent vs kia k3 price in uae"], picked


def test_comparison_top_up_fills_the_gap_once_and_respects_your_topics():
    from autoedits import topics as T, cars
    first = cars.comparison_query(*cars.comparison_pairs(1)[0])
    def run():
        D.promote_topic(first, "added", 2000)        # you already asked for it
        got = T.top_up_comparisons(target=5)
        again = T.top_up_comparisons(target=5)
        with D.conn() as c:
            src = c.execute("SELECT source FROM topics WHERE query=?", (first,)).fetchone()[0]
            n = c.execute("SELECT COUNT(*) FROM topics WHERE source='compare'").fetchone()[0]
        return got, again, src, n
    out = io.StringIO()
    with redirect_stdout(out):
        got, again, src, n = _queue_db(run)
    assert len(got) == 5 and again == [] and n == 5, (got, again, n)
    assert first not in got and src == "added", (first, src)


def test_a_topic_that_fails_twice_in_a_week_rests():
    """"best first car in uae bmw" took six slots in two weeks and built once."""
    from datetime import datetime, timedelta, timezone
    def run():
        D.promote_topic("best first car in uae bmw", "autocomplete", 50)
        D.promote_topic("kia sportage price in uae", "autocomplete", 40)
        with D.conn() as c:
            tid = c.execute("SELECT id FROM topics WHERE query=?",
                            ("best first car in uae bmw",)).fetchone()[0]
        first = D.note_topic_failure(tid)
        after_one = [r["query"] for r in D.next_topics(5)]
        second = D.note_topic_failure(tid)
        after_two = [r["query"] for r in D.next_topics(5)]
        why = D.why_blocked("best first car in uae bmw")
        # A week later it is back, and a new failure starts a fresh count
        # instead of resting it again straight away.
        old = (datetime.now(timezone.utc) - timedelta(days=D.REST_DAYS + 1)).isoformat()
        with D.conn() as c:
            c.execute("UPDATE topics SET last_failed=? WHERE id=?", (old, tid))
        back = [r["query"] for r in D.next_topics(5)]
        fresh = D.note_topic_failure(tid)
        return first, after_one, second, after_two, why, back, fresh
    first, after_one, second, after_two, why, back, fresh = _queue_db(run)
    assert first == 1 and "best first car in uae bmw" in after_one, after_one
    assert second == 2 and "best first car in uae bmw" not in after_two, after_two
    assert why and why.startswith("resting after 2 failed builds"), why
    assert "best first car in uae bmw" in back and fresh == 1, (back, fresh)


def test_a_topic_you_added_is_never_rested():
    def run():
        D.promote_topic("land cruiser fj vs jetour t2", "added", 2000)
        with D.conn() as c:
            tid = c.execute("SELECT id FROM topics").fetchone()[0]
        for _ in range(3):
            D.note_topic_failure(tid)
        return [r["query"] for r in D.next_topics(5)]
    assert _queue_db(run) == ["land cruiser fj vs jetour t2"]


def test_the_nightly_run_records_a_failed_build():
    noted = []
    real = (D.next_topics, P.facts_for, P.make_one, D.note_topic_failure, D.hand_written)
    try:
        D.hand_written = lambda: set()
        D.next_topics = lambda k, match=None: [
            {"id": 7, "query": "kia sportage price in uae", "source": "autocomplete"}
        ] if match is None or match("kia sportage price in uae") else []
        P.facts_for = lambda q: "a row\nanother row"
        def boom(row):
            raise RuntimeError("narration still fails its checks")
        P.make_one = boom
        D.note_topic_failure = lambda tid: noted.append(tid) or 2
        buf = io.StringIO()
        with redirect_stdout(buf):
            P.run(1)
    finally:
        (D.next_topics, P.facts_for, P.make_one, D.note_topic_failure,
         D.hand_written) = real
    assert noted == [7], noted
    assert "resting it for 7 days" in buf.getvalue(), buf.getvalue()[-300:]


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn(); print(f"ok    {name}")
            except AssertionError as exc:
                bad += 1
                print(f"FAIL  {name}\n      {exc}")
    raise SystemExit(bad)
