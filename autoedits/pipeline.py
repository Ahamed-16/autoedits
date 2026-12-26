"""
The nightly run: topic -> script -> voice -> render -> draft in the queue.

Nothing is ever published from here. Every run ends with drafts waiting for
you in the review app, which is the whole design: production is automated,
judgement is not.
"""

from __future__ import annotations

import json
from datetime import date
import re
import traceback

from . import cars, db, render as R, script, voice
from .config import CFG, DRAFTS_PER_NIGHT, WORK

# One of the nightly drafts is a motorcycle topic when one is covered. A
# reserved slot rather than a shared queue, because by score alone the car
# topics win every night: there are 1,500 of them and a few dozen bike ones.
BIKE_SLOTS = int(CFG["pipeline"].get("bike_slots_per_night", 1))

# Pulls matching rows from your curated data, excluding anything flagged
# CONFLICT or gone stale. See autoedits/cars.py.
facts_for = cars.facts_for


def slugify(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60]


def make_one(topic_row) -> int | None:
    """Produce a single draft. Returns the video id, or None if it was skipped."""
    query = topic_row["query"]
    slug = slugify(query)
    print(f"  → {query}")

    spec = script.generate(query, facts=facts_for(query))

    # Rescue scenes whose figures trace back to cars.csv but where the model
    # forgot to cite them. Only genuinely untraceable numbers block a build.
    rescued = script.attach_sources(spec)
    if rescued:
        print(f"    auto-cited {rescued} scene(s) from cars.csv")

    missing = script.unsourced(spec)
    if missing and CFG["pipeline"]["require_sources"]:
        print(f"    skipped: numbers with no traceable source in {missing}")
        db.mark_topic_used(topic_row["id"])
        return None

    # The writer sometimes returns only hook/verdict/question — a video that
    # asserts something and shows nothing. Leave the topic unused so it can be
    # retried, rather than burning it on an empty script.
    if not script.has_evidence(spec):
        print(f"    skipped: {len(script.substance(spec))} of the "
              f"{script.MIN_SUBSTANCE} stat/compare/bullets scenes a 20-30 "
              f"second video needs")
        return None

    out_dir = WORK / slug
    out_dir.mkdir(parents=True, exist_ok=True)
    # Save the script before the expensive part. Voice takes ~15 minutes on a
    # CPU-only box; if rendering then fails, `--rebuild <slug>` reuses both.
    (out_dir / "spec.json").write_text(json.dumps(spec, indent=2))

    audio, durations = voice.narrate(script.spoken(spec), slug)
    (out_dir / "durations.json").write_text(json.dumps(durations))
    scenes = script.to_scenes(spec, durations)

    # -shortest cuts the voice to the length of the video, so a scene budget
    # the narration overran means the end of the script is simply gone. The
    # checks in script.py are meant to prevent this before the voice is even
    # generated; this is the backstop for when the length estimate is wrong,
    # and it refuses rather than shipping a video that stops mid-sentence.
    lost = script.truncation_seconds(scenes, durations)
    if lost > 0.25:
        raise RuntimeError(
            f"the narration is {sum(durations):.1f}s but the scenes only hold "
            f"{sum(sc.duration for sc in scenes):.1f}s, so {lost:.1f}s of "
            f"voiceover would be cut and the video would end mid-sentence.\n"
            f"  Re-roll the script — the length checks should catch this "
            f"before the voice is generated — or raise the budget for the "
            f"long scene in script.SCENE_BUDGET.")

    video_path = out_dir / f"{slug}.mp4"
    poster_path = out_dir / f"{slug}.jpg"
    R.render(scenes, str(audio), str(video_path))
    R.thumbnail(scenes, str(poster_path), at=2.0)

    vid = db.add_video(topic_row["id"], spec["title"], script.describe(spec),
                       spec.get("tags", []), spec["scenes"],
                       str(video_path), str(poster_path))
    db.mark_topic_used(topic_row["id"])
    print(f"    draft #{vid}  {video_path.name}  "
          f"{sum(s.duration for s in scenes):.0f}s")
    # Advisory hook score and title checks (autoedits/hooks.py); never blocks.
    try:
        from . import hooks
        print(f"    {hooks.report(spec)}")
    except Exception:                                 # noqa: BLE001
        pass
    return vid


def prefer_named(candidates: list, n: int, mine: set[str] | None = None,
                 today: date | None = None) -> list:
    """Pick the car slots: topics that name a car first.

    October's analytics: videos naming a specific car drew about 3x the views
    of category and rules videos, and over half of all views came from search,
    where people type a car's name. Rules and costs still get a slot every
    other night, so the channel keeps answering them. A topic you added by
    hand always goes first; you asked for it by name.
    """
    mine = mine or set()
    today = today or date.today()
    added = [r for r in candidates if r["query"] in mine]
    rest = [r for r in candidates if r["query"] not in mine]
    named = [r for r in rest if cars.names_a_car(r["query"])]
    other = [r for r in rest if not cars.names_a_car(r["query"])]
    picked = added[:n]
    if len(picked) < n and other and today.toordinal() % 2 == 0:
        picked.append(other.pop(0))           # the rules/costs night
    for r in named + other:
        if len(picked) >= n:
            break
        picked.append(r)
    return picked


# A video needs two stat/compare/bullets scenes (script.MIN_SUBSTANCE), and
# one row cannot carry a comparison. "shark abu dhabi" matched only the BYD
# Shark 6 row: it was written, rate-limited, rewritten and skipped on 3 Nov,
# and because a skipped topic stays queued for a retry it would have taken a
# slot every night. It now waits in the list below until a second row exists.
MIN_ROWS = 2


def run(n: int | None = None) -> list[int]:
    db.init()
    n = n or DRAFTS_PER_NIGHT

    # Prefer topics your data can actually support. A script whose figures
    # can't be cited is discarded, and on a CPU-only box that discard costs
    # six minutes of writing — so it's worth spending a millisecond up front
    # checking whether cars.csv has anything to say about the subject.
    #
    # The check has to happen BEFORE the queue's 400-topic window is cut, not
    # after. On 28 Oct, 349 of the top 400 were repeats of videos already
    # made and the 51 left were mostly phrases with no data, so the run
    # built no car video for five nights while 495 buildable topics sat
    # further down. Harvested phrases must also pass cars.junk_reason, or the
    # window fills with "car insurance uae login" instead.
    is_bike = cars.is_bike_query
    mine = db.hand_written()

    def rows(q: str) -> int:
        return len(facts_for(q).splitlines())

    def buildable(q: str) -> bool:
        return rows(q) >= MIN_ROWS and (q in mine or not cars.junk_reason(q))

    if (warn := cars.expiry_warning()):
        print(f"WARNING: {warn}")

    # The plain queue, before the data check: what the rows-to-add list below
    # is drawn from, and how an empty queue is told apart from a full one
    # with nothing buildable in it.
    plain = db.next_topics(n * 10, match=lambda q: not is_bike(q))
    candidates = db.next_topics(n * 10, match=lambda q: not is_bike(q) and buildable(q))
    bike_cands = (db.next_topics(10, match=lambda q: is_bike(q) and buildable(q))
                  if BIKE_SLOTS else [])
    if not plain and not candidates and not bike_cands:
        print("No topics queued. Run: python -m autoedits.topics")
        return []

    # Bikes first, so the reserved slot is filled from the bike queue; the
    # car topics then take what is left. If no bike topic has data the slot
    # goes back to the cars — a covered car video is not a hollow one.
    bikes = [r for r in bike_cands if rows(r["query"]) >= MIN_ROWS][:min(BIKE_SLOTS, n)]
    if BIKE_SLOTS:
        if bikes:
            print(f"Bike slot: {bikes[0]['query']!r}")
        else:
            print(f"Bike slot: none of {len(bike_cands)} queued motorcycle "
                  f"topics have data in bikes.csv or bike_rules.csv; the slot "
                  f"goes to a car topic tonight.")
    n_cars = n - len(bikes)

    # A topic with no rows in cars.csv gives the writer nothing to stand on.
    # It does not fail loudly — it produces a script that gestures at figures
    # it never states ("this figure", "those fees") and invents a verdict to
    # fill the required field. That is what 74 binned drafts looked like.
    #
    # So the quota does NOT get topped up. Fewer drafts beats hollow ones.
    covered = candidates          # every candidate passed buildable()
    # The rows-to-add list below is drawn from the plain queue, highest
    # demand first, as before: those are the subjects worth adding data for.
    # Junk is left out of it, or it would ask for rows about "login".
    uncovered = [r["query"] + (" (1 row)" if rows(r["query"]) == 1 else "")
                 for r in plain
                 if rows(r["query"]) < MIN_ROWS
                 and (r["query"] in mine or not cars.junk_reason(r["query"]))]
    topics = bikes + prefer_named(covered, n_cars, mine)

    if topics:
        print(f"{len(covered)} buildable car topic{'' if len(covered) == 1 else 's'} "
              f"in the queue; building {len(topics)}"
              + (f", {len(bikes)} of them a motorcycle topic." if bikes else "."))
        if len(topics) < n:
            print(f"    ({n - len(topics)} fewer than the nightly target — the "
                  f"rest have no supporting data and were left queued.)")
    else:
        print(f"No queued topic has data in cars.csv and clears the repeat "
              f"guards, so nothing was built — a script with no figures is "
              f"not worth the render time.\n"
              f"  Add rows to data/cars.csv for a subject you have queued, or "
              f"queue topics your data covers: python -m autoedits.topics")

    # A count was all this printed, which told you a number and gave you
    # nothing to do with it. The queue holds ~1,500 phrases; knowing that 38
    # of the top 50 have no data does not tell you WHICH, and the ones worth
    # acting on are always at the top. Naming them turns a statistic into a
    # list of rows to add. It is printed on the way out too, because a night
    # that built nothing is exactly when you need it.
    if uncovered:
        print(f"\n  Too little data for {len(uncovered)}, highest-demand first:")
        for q in uncovered[:8]:
            print(f"    · {q}")
        if len(uncovered) > 8:
            print(f"    … and {len(uncovered) - 8} more")
        print(f"  Why one of them matched nothing:\n"
              f"    python -m autoedits.cars --why {uncovered[0].removesuffix(' (1 row)')!r}")

    # This `return` used to be the tail of the `else` above. Inserting the
    # uncovered listing between the `if` and its `else` silently re-bound
    # that `else` to `if uncovered:` — Python accepts it, since either `if`
    # can own an `else`. The run then printed the list of topics it could not
    # build, skipped the sentence explaining what to do about it, and fell
    # through to iterate an empty list. Two nights produced nothing with no
    # usable diagnosis.
    if not topics:
        return []

    made = []
    for row in topics:
        vid = None
        try:
            vid = make_one(row)
            if vid:
                made.append(vid)
        except RuntimeError as exc:
            # Our own errors already say what to do — a 60-line traceback
            # buries that.
            print(f"    failed: {exc}")
        except Exception as exc:                      # noqa: BLE001
            print(f"    failed on '{row['query']}': "
                  f"{type(exc).__name__}: {str(exc)[:200]}")
            if CFG["pipeline"].get("debug"):
                traceback.print_exc()
        if not vid:
            try:
                n = db.note_topic_failure(row["id"])
            except Exception as exc:                  # noqa: BLE001
                print(f"    (could not record the failure: {exc})")
                n = 0
            source = row["source"] if "source" in row.keys() else None
            if n >= db.REST_AFTER and source != "added":
                print(f"    '{row['query']}' has failed {n} times in "
                      f"{db.REST_DAYS} days; resting it for {db.REST_DAYS} days "
                      f"so the slot goes to a fresh topic.")
    print(f"\n{len(made)} draft(s) ready. Review: streamlit run review_app.py")
    return made


def _spec_facts(spec: dict, slug: str) -> str:
    """The facts a saved spec is checked against.

    A spec saved by `script --probe --save` records its query. Older ones
    don't, but their folder name is the slugified query, and a hand-written
    one at least has a title. Every distinct row any of them finds is used,
    so a figure is not called invented just because one phrasing missed it.
    """
    seen, rows = set(), []
    for q in (spec.get("query"), slug.replace("-", " "), spec.get("title")):
        for line in (facts_for(q) if q else "").splitlines():
            if line and line not in seen:
                seen.add(line)
                rows.append(line)
    return "\n".join(rows)


def _passes_checks(spec: dict, slug: str) -> bool:
    """The checkpoints a generated script passes, applied to a saved one.

    --from-spec ran only the sourcing gate, and --rebuild ran nothing, so a
    script edited by hand after it was saved reached a render without the
    narration checks or the description check. There is no repair pass here
    — the script is yours to edit — so a failing line refuses the build and
    says which line and why.
    """
    facts = _spec_facts(spec, slug)
    bad = script._narration_faults(spec, facts)
    if bad:
        print(f"  refused: {len(bad)} line(s) fail the narration checks. "
              f"Edit work/{slug}/spec.json and run it again:")
        for b in bad:
            print(f"    {b[:160]}")
        return False
    dropped = script.clean_description(spec, facts)
    if dropped:
        print(f"  description: dropped {len(dropped)} sentence(s) that failed "
              f"the figure checks")
        for d in dropped:
            print(f"    {d[:150]}")
    return True


def from_spec(slug: str, engine: str | None = None) -> int | None:
    """Build a draft from a spec.json you wrote by hand.

    make_one() runs the topic through the local writer. That is right for the
    nightly queue and wrong whenever the angle is the whole point — a 7B model
    asked about a fines table writes "here are the fines", which is the exact
    shape of video this channel's own retention data says dies. This path skips
    the model and keeps everything after it: voice, render, sourcing check,
    draft in the review queue. The script is yours; the machinery is shared.

        mkdir -p work/my-slug && $EDITOR work/my-slug/spec.json
        python -m autoedits.pipeline --from-spec my-slug
    """
    d = WORK / slug
    spec_path = d / "spec.json"
    if not spec_path.exists():
        print(f"No script at {spec_path}")
        return None

    spec = json.loads(spec_path.read_text())

    # A hand-written script gets the same sourcing gate as a generated one.
    # Writing it yourself is not evidence.
    script.attach_sources(spec)
    missing = script.unsourced(spec)
    if missing and CFG["pipeline"]["require_sources"]:
        print(f"  refused: numbers with no traceable source in {missing}")
        return None

    if not script.has_evidence(spec):
        print(f"  refused: {len(script.substance(spec))} of the "
              f"{script.MIN_SUBSTANCE} stat/compare/bullets scenes a 20-30 "
              f"second video needs")
        return None

    if not _passes_checks(spec, slug):
        return None

    print(f"  → {spec['title']}")
    audio, durations = voice.narrate(script.spoken(spec), slug, engine)
    (d / "durations.json").write_text(json.dumps(durations))
    scenes = script.to_scenes(spec, durations)

    # -shortest cuts the voice to the length of the video, so a scene budget
    # the narration overran means the end of the script is simply gone. The
    # checks in script.py are meant to prevent this before the voice is even
    # generated; this is the backstop for when the length estimate is wrong,
    # and it refuses rather than shipping a video that stops mid-sentence.
    lost = script.truncation_seconds(scenes, durations)
    if lost > 0.25:
        raise RuntimeError(
            f"the narration is {sum(durations):.1f}s but the scenes only hold "
            f"{sum(sc.duration for sc in scenes):.1f}s, so {lost:.1f}s of "
            f"voiceover would be cut and the video would end mid-sentence.\n"
            f"  Re-roll the script — the length checks should catch this "
            f"before the voice is generated — or raise the budget for the "
            f"long scene in script.SCENE_BUDGET.")

    video_path, poster_path = d / f"{slug}.mp4", d / f"{slug}.jpg"
    R.render(scenes, str(audio), str(video_path))
    R.thumbnail(scenes, str(poster_path), at=2.0)

    db.init()
    db.supersede(str(video_path))
    vid = db.add_video(None, spec["title"], script.describe(spec),
                       spec.get("tags", []), spec["scenes"],
                       str(video_path), str(poster_path))
    print(f"draft #{vid} → {video_path}")
    return vid


def rebuild(slug: str) -> int | None:
    """Re-render a draft from saved script + existing voice track.

    For when the render fails after the voice is already generated — which
    costs a quarter of an hour you should not have to spend twice.
    """
    d = WORK / slug
    spec_path, audio = d / "spec.json", d / "voice.mp3"
    if not spec_path.exists():
        print(f"No saved script at {spec_path}")
        return None
    if not audio.exists():
        print(f"No voice track at {audio}")
        return None

    spec = json.loads(spec_path.read_text())
    # The voice track was recorded from this narration, so a line that fails
    # a check now is already IN the audio. Re-rendering would ship it again.
    if not _passes_checks(spec, slug):
        return None
    dur_path = d / "durations.json"
    durations = json.loads(dur_path.read_text()) if dur_path.exists() else None

    scenes = script.to_scenes(spec, durations)
    video_path, poster_path = d / f"{slug}.mp4", d / f"{slug}.jpg"
    R.render(scenes, str(audio), str(video_path))
    R.thumbnail(scenes, str(poster_path), at=2.0)

    db.init()
    # The rebuild overwrote the same .mp4, so the older draft row now points
    # at footage nobody reviewed. from_spec already retired it; this did not,
    # and each rebuild left a duplicate in the review queue.
    db.supersede(str(video_path))
    vid = db.add_video(None, spec["title"], script.describe(spec),
                       spec.get("tags", []), spec["scenes"],
                       str(video_path), str(poster_path))
    print(f"rebuilt draft #{vid} → {video_path}")
    return vid


# Instagram used to be posted only from the Upload button, straight after a
# YouTube upload. Six videos published 2-9 Nov (#151-#158) never reached
# Instagram and the database shows no attempt at all, so that one moment was
# not enough. The nightly run now posts whatever is still waiting, a couple a
# night so a backlog does not land on the feed at once. Oldest first.
IG_NIGHTLY = int((CFG.get("instagram") or {}).get("nightly_posts", 2))


def instagram_catch_up(limit: int | None = None) -> list[tuple[int, str]]:
    """Post Reels that reached YouTube but not Instagram. Never raises."""
    from . import instagram
    limit = IG_NIGHTLY if limit is None else limit
    if not instagram.ENABLED or limit <= 0:
        return []
    waiting = db.ig_pending()
    if not waiting:
        return []
    print(f"\nInstagram: {len(waiting)} published video(s) not on Instagram "
          f"yet; posting up to {limit} tonight, oldest first.")
    try:
        done = instagram.post_pending(limit=limit)
    except Exception as exc:                          # noqa: BLE001
        # The drafts above are built either way; a dead tunnel or token must
        # not turn a good night into a crash.
        print(f"  Instagram step failed: {type(exc).__name__}: {str(exc)[:200]}")
        return []
    for vid, media in done:
        print(f"  draft #{vid} posted to Instagram (media {media})")
    left = len(db.ig_pending())
    if left:
        print(f"  {left} still waiting; the next runs will post them.")
    return done


if __name__ == "__main__":
    import sys

    if "--from-spec" in sys.argv:
        i = sys.argv.index("--from-spec")
        if i + 1 >= len(sys.argv):
            print("usage: python -m autoedits.pipeline --from-spec <slug>")
            raise SystemExit(2)
        eng = None
        if "--voice" in sys.argv:
            j = sys.argv.index("--voice")
            eng = sys.argv[j + 1] if j + 1 < len(sys.argv) else None
        raise SystemExit(0 if from_spec(sys.argv[i + 1], eng) else 1)

    if "--rebuild" in sys.argv:
        i = sys.argv.index("--rebuild")
        if i + 1 >= len(sys.argv):
            print("usage: python -m autoedits.pipeline --rebuild <slug>")
            print("slugs available:")
            for p in sorted(WORK.glob("*/spec.json")):
                print(f"  {p.parent.name}")
            raise SystemExit(1)
        raise SystemExit(0 if rebuild(sys.argv[i + 1]) else 1)

    # "A vs B" topics from the price file, so the car slots never run short
    # of the format that does best. A failure here must not cost the night.
    try:
        from . import topics as _topics
        _topics.top_up_comparisons()
    except Exception as exc:                          # noqa: BLE001
        print(f"  (comparison top-up skipped: {type(exc).__name__}: {str(exc)[:120]})")
    # The retention loop: once a week, read where viewers left recent videos
    # so tonight's scripts are written with it (autoedits/retention.py). Off
    # with `retention: {nightly: false}` in config.yaml. Never costs the night.
    if (CFG.get("retention") or {}).get("nightly", True):
        try:
            from . import retention
            print(f"\nRetention: {retention.refresh()}")
        except Exception as exc:                      # noqa: BLE001
            print(f"  (retention notes skipped: {type(exc).__name__}: {str(exc)[:120]})")
    run()
    instagram_catch_up()
    # Reply drafts for new YouTube comments, waiting on the review app's
    # Comments tab. Reads and drafts only; nothing is posted without your
    # click. Off with `comments: {nightly: false}`. Never costs the night.
    if (CFG.get("comments") or {}).get("nightly", True):
        try:
            from . import comments
            comments.nightly()
        except Exception as exc:                      # noqa: BLE001
            print(f"  (comment drafts skipped: {type(exc).__name__}: {str(exc)[:120]})")
    # Real-footage Shorts from work/*/footage.json specs marked "ready".
    # Off unless config.yaml has `footage_shorts: {nightly: 1}`; see
    # autoedits/footage_shorts.py. A failure here must not cost the night.
    try:
        from . import footage_shorts
        footage_shorts.nightly()
    except Exception as exc:                          # noqa: BLE001
        print(f"  (footage Shorts skipped: {type(exc).__name__}: {str(exc)[:120]})")
