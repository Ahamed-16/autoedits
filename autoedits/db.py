"""SQLite store: topic queue, video drafts, published history, performance.

Deliberately boring and file-based — it survives reboots, you can open it in
any SQLite browser, and nothing depends on a service being up.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    id           INTEGER PRIMARY KEY,
    query        TEXT UNIQUE NOT NULL,   -- the actual search phrase people type
    source       TEXT,                   -- autocomplete | manual | related
    demand       REAL DEFAULT 0,         -- suggestion rank, higher = more typed
    competition  REAL,                   -- 0-1, lower is better
    score        REAL DEFAULT 0,
    used_at      TEXT,                   -- set once a video ships for it
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS videos (
    id           INTEGER PRIMARY KEY,
    topic_id     INTEGER REFERENCES topics(id),
    status       TEXT NOT NULL,          -- draft|approved|rejected|published|failed
    title        TEXT,
    description  TEXT,
    tags         TEXT,                   -- json list
    scenes       TEXT,                   -- json, the script as scene dicts
    video_path   TEXT,
    poster_path  TEXT,
    youtube_id   TEXT,
    note         TEXT,                   -- rejection reason / failure detail
    created_at   TEXT NOT NULL,
    decided_at   TEXT,
    published_at TEXT
);

CREATE TABLE IF NOT EXISTS metrics (
    id           INTEGER PRIMARY KEY,
    video_id     INTEGER REFERENCES videos(id),
    checked_at   TEXT NOT NULL,
    views        INTEGER,
    likes        INTEGER,
    comments     INTEGER
);

-- Instagram numbers, kept apart from YouTube's so neither overwrites the
-- other. Any column may be NULL: views, reach, saves, shares and watch time
-- need the instagram_business_manage_insights permission, and Meta returns
-- nothing at all for a Reel's first day or so instead of a zero.
CREATE TABLE IF NOT EXISTS ig_metrics (
    id           INTEGER PRIMARY KEY,
    video_id     INTEGER REFERENCES videos(id),
    checked_at   TEXT NOT NULL,
    views        INTEGER,
    reach        INTEGER,
    likes        INTEGER,
    comments     INTEGER,
    saved        INTEGER,
    shares       INTEGER,
    avg_watch_ms INTEGER
);

CREATE INDEX IF NOT EXISTS idx_videos_status ON videos(status);
CREATE INDEX IF NOT EXISTS idx_topics_score  ON topics(score DESC);
"""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


BUSY_TIMEOUT_S = 30


@contextmanager
def conn():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Wait up to 30 s for another writer (a publish run, the metrics sync)
    # instead of SQLite's default 5 s, which is what crashed the review app
    # with "database is locked" on 1 Dec.
    c = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_S)
    c.row_factory = sqlite3.Row
    try:
        yield c
        c.commit()
    finally:
        c.close()


# Columns added after the first release. CREATE TABLE IF NOT EXISTS never
# alters an existing table, so they are added here when missing.
INSTAGRAM_COLUMNS = (("instagram_id", "TEXT"),
                     ("ig_status", "TEXT"),     # posted|posting|failed|skipped|NULL
                     ("ig_note", "TEXT"))

# A topic that fails to build stays queued for a retry, which is right once
# and wasteful after that: in the two weeks to 13 Nov "best first car in uae
# bmw" and "best family car in uae market" took 12 of 36 nightly slots and
# built one draft each, and "cfmoto prices in uae" took 5 and built none.
# Two failures inside REST_DAYS rest a topic for REST_DAYS.
TOPIC_COLUMNS = (("fail_count", "INTEGER DEFAULT 0"),
                 ("last_failed", "TEXT"))
REST_AFTER = 2
REST_DAYS = 7


def use_wal() -> None:
    """Switch the file to WAL mode, once; it stays set inside the file.

    In WAL mode the review app can read while a publish or metrics run is
    writing, rather than queueing behind it. SQLite keeps two helper files
    beside the database (autoedits.db-wal, autoedits.db-shm); back up all
    three together, or copy the .db while nothing is running. If another
    program has the file open the switch is skipped and tried again on the
    next start.
    """
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT_S)
    try:
        if c.execute("PRAGMA journal_mode").fetchone()[0].lower() != "wal":
            c.execute("PRAGMA journal_mode=WAL")
    except sqlite3.OperationalError:
        pass
    finally:
        c.close()


def init() -> None:
    use_wal()
    with conn() as c:
        c.executescript(SCHEMA)
        have = {r["name"] for r in c.execute("PRAGMA table_info(videos)")}
        new = [(n, t) for n, t in INSTAGRAM_COLUMNS if n not in have]
        for name, kind in new:
            c.execute(f"ALTER TABLE videos ADD COLUMN {name} {kind}")
        have_t = {r["name"] for r in c.execute("PRAGMA table_info(topics)")}
        for name, kind in TOPIC_COLUMNS:
            if name not in have_t:
                c.execute(f"ALTER TABLE topics ADD COLUMN {name} {kind}")
        if new:
            # The back catalogue stays off Instagram. Sixty videos landing on
            # a brand-new account in one evening reads as spam, and some of
            # them (#134) should not be reposted at all. One can still be sent
            # on purpose: python -m autoedits.instagram --post <id>
            c.execute("UPDATE videos SET ig_status='skipped', "
                      "ig_note='published before Instagram was set up' "
                      "WHERE status='published'")


# ------------------------------------------------------------------ topics --

def add_topic(query: str, source: str = "autocomplete", demand: float = 0.0,
              competition: float | None = None) -> None:
    score = demand * (1.0 - (competition or 0.5))
    with conn() as c:
        c.execute(
            "INSERT OR IGNORE INTO topics(query,source,demand,competition,score,"
            "created_at) VALUES (?,?,?,?,?,?)",
            (query.strip().lower(), source, demand, competition, score, now()))


def promote_topic(query: str, source: str, score: float) -> None:
    """Add a topic at an explicit score, raising it if it is already queued.

    `add_topic` derives score from autocomplete demand, and INSERT OR IGNORE
    means a phrase harvested last week keeps whatever rank it landed on. The
    evergreen list has to be able to outrank that — it is a deliberate content
    plan, not a demand signal — so it sets its own score and wins ties.
    """
    with conn() as c:
        c.execute(
            "INSERT INTO topics(query,source,demand,competition,score,created_at)"
            " VALUES (?,?,?,?,?,?)"
            " ON CONFLICT(query) DO UPDATE SET"
            "   score  = MAX(topics.score, excluded.score),"
            "   source = excluded.source",
            (query.strip().lower(), source, score, 0.0, score, now()))


# How close is too close. Both are IDF-weighted overlap between the subject
# words of two phrases, so sharing "insurance" counts for little and sharing
# "depreciation" counts for a lot.
SAME_TOPIC = 0.50        # against everything ever made: a straight repeat
TOO_SOON = 0.28          # against the last few: right subject, wrong week
COOLDOWN = 10            # how many recent videos the cooldown looks back over


PRICE_WORDS = {"dirham", "dhs"}
_PRICE = re.compile(
    r"(?:\b(?:under|over|below|above|less than|around|about|up to|upto"
    r"|from|at)\s+)?(?:\b(?:aed|dhs?)\s*)?\d[\d,]*(?:\.\d+)?\s*"
    r"(?:k\b|dirhams?\b|aed\b)"
    r"|\b(?:under|over|below|above)\s+\d[\d,]{3,}"
    r"|\b(?:aed|dhs?)\s*\d[\d,]*(?:\.\d+)?", re.I)


def _subject(text: str) -> set[str]:
    """The words in a phrase that actually carry its subject.

    "motorcycle" is a stopword for retrieval — it is in nearly every bike
    rule and ranks nothing — but for dedupe it is the whole difference.
    Stripped, "motorcycle licence age in uae" became {licence, age} and was
    refused as a repeat of "How to Check Black Points on License in Dubai".
    So every motorcycle phrase carries one marker, however it was worded:
    "bike licence" and "motorbike licence" still match each other, and
    neither matches a car video.
    """
    from .cars import _tokens, STOPWORDS, is_bike_query   # late: import cycle
    # A price says how much, not what about. "Best budget car in the UAE
    # under 40,000 dirhams" counted 40, 000, under and dirham as subject
    # words, which diluted it to 0.20 against "best budget car in uae dubai"
    # and let the same video through on consecutive nights (#137, #138).
    # Model codes keep their digits: x50 and x70 are different cars.
    #
    # Only the PRICE goes, not every number: dropping all digits turned
    # "byd seal 7" into "byd seal" and "7 seater ... girl" into "seater",
    # blocking real models and letting junk through. Model years go too —
    # "nissan patrol 2025 uae" is the Patrol video.
    text = _PRICE.sub(" ", text or "")
    text = re.sub(r"\b(?:19|20)\d\d\b", " ", text)
    subj = _tokens(text) - STOPWORDS - PRICE_WORDS
    return subj | {"motorcycle"} if is_bike_query(text) else subj


_PAIR_GENERIC = {"price", "prices", "review", "cost", "spec", "specs"}


def _pair_sides(query: str) -> tuple[set[str], set[str]] | None:
    """The subject words of each car in "A vs B", without "price" and the like."""
    from .cars import compare_sides                # late: import cycle
    sides = compare_sides(query)
    if not sides:
        return None
    a, b = (_subject(x) - _PAIR_GENERIC for x in sides)
    return (a, b) if a and b else None


def _similarity(a: set[str], b: set[str], idf: dict[str, float]) -> float:
    """How much of the smaller subject the larger one already covers.

    Dividing by the SHORTER subject is deliberate: it catches a rephrasing.
    "black points uae" sits entirely inside "How to Check Black Points in
    UAE", scores 1.00, and is correctly refused as the same video twice.

    But when the shorter subject is a single word, containment is automatic
    and means nothing. "cheapest cars in uae" reduces to {cheapest} once the
    stopwords go, and scored a perfect 1.00 against "Toyota GR prices in UAE
    - which one is cheapest" purely because that title happens to contain the
    word. They are not the same video.

    That is not a rare edge: short generic phrases are most of what
    autocomplete harvests, and every video published adds more words that can
    swallow one. At 120 videos it blocked 305 of the top 400 queued topics,
    and the nightly run went two days building nothing while 1,186 topics
    with data sat behind the guard.

    So a one-word subject has to clear the LARGER bar instead — it can still
    block, but only against something nearly as short and as specific.

    A motorcycle subject and a car subject are never the same video, however
    many words they share. Containment made "Car insurance cost in UAE" sit
    wholly inside "motorcycle insurance cost in uae" and score 1.00.
    """
    if ("motorcycle" in a) != ("motorcycle" in b):
        return 0.0
    # The marker has done its job once it has picked the pool. Left in the
    # score it is a shared word between ANY two bike topics: 0.24 on its own
    # against a TOO_SOON of 0.28, so "motorcycle helmet fine" (0.34) and
    # "motorcycle insurance cost" (0.31) were refused as near-repeats of
    # "motorcycle licence age", and one bike video would have blocked most of
    # the bike queue for the next ten nights.
    a, b = a - {"motorcycle"}, b - {"motorcycle"}
    inter = a & b
    if not inter:
        return 0.0
    wi = sum(idf.get(w, 1.0) for w in inter)
    wa = sum(idf.get(w, 1.0) for w in a) or 1.0
    wb = sum(idf.get(w, 1.0) for w in b) or 1.0
    denom = min(wa, wb) if min(len(a), len(b)) >= 2 else max(wa, wb)
    return wi / denom


def _idf(docs: list[set[str]]) -> dict[str, float]:
    import math
    df: dict[str, int] = {}
    for d in docs:
        for w in d:
            df[w] = df.get(w, 0) + 1
    n = max(1, len(docs))
    return {w: math.log(1 + n / (1 + c)) for w, c in df.items()}


_RESTING = ("source IS NOT 'added' AND COALESCE(fail_count, 0) >= %d "
            "AND last_failed > ?" % REST_AFTER)


def _rest_cutoff() -> str:
    return (datetime.now(timezone.utc) - timedelta(days=REST_DAYS)).isoformat(
        timespec="seconds")


def note_topic_failure(topic_id: int) -> int:
    """Count a failed build. Returns the failures inside the current window."""
    with conn() as c:
        row = c.execute("SELECT fail_count, last_failed FROM topics WHERE id=?",
                        (topic_id,)).fetchone()
        if row is None:
            return 0
        recent = (row["last_failed"] or "") > _rest_cutoff()
        n = (row["fail_count"] or 0) + 1 if recent else 1
        c.execute("UPDATE topics SET fail_count=?, last_failed=? WHERE id=?",
                  (n, now(), topic_id))
        return n


def next_topics(n: int, match=None) -> list[sqlite3.Row]:
    """Highest-scoring topics that are not a repeat of something already made.

    `used_at IS NULL` was the only guard, and it compares whole strings. But
    autocomplete harvests near-misses by design: "cheapest car insurance in
    dubai", "cheap car insurance uae" and "minimum car insurance price uae" are
    three distinct rows about one video. Six of the fifteen most-watched videos
    on this channel turned out to be insurance.

    So two guards now, both on subject words rather than whole strings:

      SAME_TOPIC   against every title ever made — a straight repeat
      TOO_SOON     against the last COOLDOWN videos — right subject, wrong week

    The second is what actually breaks the clustering. Insurance topics do not
    stop being made; they stop being made four nights running.

    `match`, when given, is a predicate on the query text that a topic must
    pass BEFORE the 400-row window is cut. The bike slot needs it: motorcycle
    topics are a few dozen rows in a queue of 1,500 car phrases, and would
    otherwise never reach the top 400 to be considered at all.
    """
    with conn() as c:
        rows = c.execute(
            "SELECT * FROM topics WHERE used_at IS NULL "
            "AND NOT (" + _RESTING + ") "
            "ORDER BY score DESC, demand DESC", (_rest_cutoff(),)).fetchall()
        # Stop at 400: `match` may be expensive (the pipeline passes a data
        # check), and nothing past the window is looked at anyway.
        cands = []
        for r in rows:
            if match is None or match(r["query"]):
                cands.append(r)
                if len(cands) == 400:
                    break
        history = [r["title"] for r in c.execute(
            "SELECT title FROM videos ORDER BY id DESC").fetchall()]

    if not cands:
        return []

    hist_subj = [_subject(t) for t in history]
    cand_subj = {r["id"]: _subject(r["query"]) for r in cands}
    idf = _idf(hist_subj + list(cand_subj.values()))
    recent = hist_subj[:COOLDOWN]

    picked: list[sqlite3.Row] = []
    picked_subj: list[set[str]] = []
    for r in cands:
        if len(picked) >= n:
            break
        subj = cand_subj[r["id"]]
        if not subj:
            continue
        # A topic you typed by hand skips all three guards. They exist to stop
        # autocomplete's near-misses becoming four insurance videos in a row,
        # which is a judgement the harvester cannot make and you already have.
        #
        # They were also wrong often enough to be unusable for hand-added
        # topics. _similarity divides by min(wa, wb), so a SHORT new phrase is
        # blocked by any longer title sharing most of its words:
        # "land cruiser fj uae price" scored 0.6 against "Land Cruiser GR
        # Sport price vs Prado and Hybrid in UAE" on {land, cruiser, price}
        # alone — and `fj`, the one word that makes it a different car, is
        # what got outvoted.
        #
        # An evergreen line is hand-written too, so it skips SAME_TOPIC — but
        # only that one. It keeps the ten-night cooldown and the batch guard.
        # The permanent guard was refusing lines that are plainly different
        # videos on one shared word: "motorcycle licence cost" scored 0.56
        # against "motorcycle licence age", and "motorcycle insurance cost"
        # 0.53 against "licence cost" on the word "cost". The protection it
        # gave — catching an evergreen line that repeats a past video — now
        # happens where you can see it: `topics --evergreen` warns at load.
        if r["source"] == "compare":
            # A rivalry is its own subject. Scored as words, "nissan kicks vs
            # suzuki grand vitara" was refused as a repeat of "Nissan Patrol
            # vs Kicks", and every pair as a repeat of "2026 hybrid car prices
            # UAE" on the word "price": all ten queued on 14 Nov were blocked.
            # So: refused only if a past title already names BOTH cars, or if
            # either car was in one of the last three videos or is already in
            # tonight's batch.
            sides = _pair_sides(r["query"])
            if sides is None or any(sides[0] <= h and sides[1] <= h for h in hist_subj):
                continue
            if any(side <= h for side in sides for h in hist_subj[:3]):
                continue
            if any(side & q and side <= q for side in sides for q in picked_subj):
                continue
            picked.append(r)
            picked_subj.append(subj)
            continue
        if r["source"] != "added":
            if r["source"] != "evergreen" and any(
                    _similarity(subj, h, idf) >= SAME_TOPIC for h in hist_subj):
                continue
            if any(_similarity(subj, h, idf) >= TOO_SOON for h in recent):
                continue
            # And no two in the same batch, or three nights of insurance
            # becomes one night of three insurance videos.
            if any(_similarity(subj, q, idf) >= TOO_SOON for q in picked_subj):
                continue
        picked.append(r)
        picked_subj.append(subj)
    return picked


def hand_written() -> set[str]:
    """Queued phrases you wrote yourself: added by hand or evergreen."""
    with conn() as c:
        return {r["query"] for r in c.execute(
            "SELECT query FROM topics WHERE used_at IS NULL "
            "AND source IN ('added','evergreen')").fetchall()}


def repeats_of(queries: list[str]) -> list[tuple[str, float, str]]:
    """(query, score, title) for each unused query that the permanent
    SAME_TOPIC guard would call a repeat of a video already made.

    Evergreen lines no longer stop at that guard, so this is how a line that
    genuinely duplicates a past video still gets caught: it is named when the
    list is loaded, and you decide.
    """
    with conn() as c:
        used = {r["query"] for r in c.execute(
            "SELECT query FROM topics WHERE used_at IS NOT NULL").fetchall()}
        history = [r["title"] for r in c.execute(
            "SELECT title FROM videos ORDER BY id DESC").fetchall()]
    todo = [q.strip().lower() for q in queries if q.strip().lower() not in used]
    hist_subj = [_subject(t) for t in history]
    idf = _idf(hist_subj + [_subject(q) for q in todo])
    out = []
    for q in todo:
        subj = _subject(q)
        if not subj:
            continue
        best = max(((_similarity(subj, hs, idf), t)
                    for hs, t in zip(hist_subj, history)), default=(0.0, ""))
        if best[0] >= SAME_TOPIC:
            out.append((q, best[0], best[1]))
    return out


def why_blocked(query: str) -> str | None:
    """None if next_topics() would consider this phrase, else the reason.

    Four things can stop a topic reaching a render, and until this existed
    only the first announced itself. The other three are quiet by design —
    they exist to stop the channel making the same video four nights running
    — so a phrase you add by hand and never see again looks identical to a
    phrase the queue simply has not reached yet.

    The guards are applied in the same order and at the same thresholds as
    next_topics(), from the same helpers, so this cannot drift away from the
    behaviour it describes.
    """
    q = query.strip().lower()
    with conn() as c:
        row = c.execute("SELECT used_at, source FROM topics WHERE query=?",
                        (q,)).fetchone()
        history = [r["title"] for r in c.execute(
            "SELECT title FROM videos ORDER BY id DESC").fetchall()]
        queued = [r["query"] for r in c.execute(
            "SELECT query FROM topics WHERE used_at IS NULL AND query<>? "
            "ORDER BY score DESC LIMIT 400", (q,)).fetchall()]

    if row is None:
        return "not in the queue at all — add it first"
    if row["used_at"]:
        return f"already used, on {row['used_at'][:10]}"
    with conn() as c:
        rest = c.execute("SELECT last_failed FROM topics WHERE query=? AND "
                         + _RESTING, (q, _rest_cutoff())).fetchone()
    if rest:
        back = (datetime.fromisoformat(rest["last_failed"])
                + timedelta(days=REST_DAYS)).date().isoformat()
        return (f"resting after {REST_AFTER} failed builds in {REST_DAYS} days; "
                f"it comes back on {back}")

    subj = _subject(q)
    if not subj:
        return ("every word in it is a stopword, so it has no subject to "
                "match rows on")

    hist_subj = [_subject(t) for t in history]
    idf = _idf(hist_subj + [_subject(x) for x in queued] + [subj])

    # Mirrors the exemption in next_topics(): nothing blocks a topic you
    # asked for by name. near_misses() is what reports the overlap instead.
    if row["source"] == "added":
        return None

    # Mirrors next_topics(): a rivalry is judged as a pair of cars.
    if row["source"] == "compare":
        sides = _pair_sides(q)
        if sides is None:
            return "not a two-car comparison any more"
        for title, hs in zip(history, hist_subj):
            if sides[0] <= hs and sides[1] <= hs:
                return f"this pair is already a video: {title!r}"
        for title, hs in zip(history[:3], hist_subj[:3]):
            if any(side <= hs for side in sides):
                return (f"one of these cars was in a video three or fewer "
                        f"drafts ago, {title!r}")
        return None

    # Mirrors next_topics(): an evergreen line skips the permanent guard and
    # keeps the cooldown. The repeat is reported when the list is loaded.
    for title, hs in zip(history, hist_subj):
        if row["source"] != "evergreen" and _similarity(subj, hs, idf) >= SAME_TOPIC:
            return f"too close to a video you already made: {title!r}"
    for title, hs in zip(history[:COOLDOWN], hist_subj[:COOLDOWN]):
        if _similarity(subj, hs, idf) >= TOO_SOON:
            return (f"same subject as a recent video, {title!r} — it clears "
                    f"the cooldown after {COOLDOWN} more drafts")
    return None


def near_misses(query: str, limit: int = 3) -> list[tuple[float, str]]:
    """Videos already made that share this phrase's subject, worst first.

    Advice rather than a verdict. A hand-added topic is built whatever this
    returns, so the point is to let you see the overlap before the render
    rather than after it.
    """
    subj = _subject(query)
    if not subj:
        return []
    with conn() as c:
        history = [r["title"] for r in c.execute(
            "SELECT title FROM videos ORDER BY id DESC").fetchall()]
    hist_subj = [_subject(t) for t in history]
    idf = _idf(hist_subj + [subj])
    scored = [(_similarity(subj, h, idf), t)
              for t, h in zip(history, hist_subj)]
    return sorted((s for s in scored if s[0] >= TOO_SOON), reverse=True)[:limit]


def mark_topic_used(topic_id: int) -> None:
    with conn() as c:
        c.execute("UPDATE topics SET used_at=? WHERE id=?", (now(), topic_id))


# ------------------------------------------------------------------ videos --

def add_video(topic_id: int, title: str, description: str, tags: list[str],
              scenes: list[dict], video_path: str, poster_path: str) -> int:
    with conn() as c:
        cur = c.execute(
            "INSERT INTO videos(topic_id,status,title,description,tags,scenes,"
            "video_path,poster_path,created_at) VALUES (?,'draft',?,?,?,?,?,?,?)",
            (topic_id, title, description, json.dumps(tags),
             json.dumps(scenes), video_path, poster_path, now()))
        return int(cur.lastrowid)


def supersede(video_path: str, note: str = "superseded by a rebuild") -> int:
    """Retire earlier, unpublished rows that point at a file we are rewriting.

    Rebuilding a Short overwrites the same .mp4, so a row left in the queue
    from the previous build now points at *different footage* than the one it
    was reviewed as. Leaving both is how you end up approving the version you
    checked and publishing the version you didn't.

    Published rows are never touched — those are history.
    """
    with conn() as c:
        cur = c.execute(
            "UPDATE videos SET status='rejected', note=?, decided_at=? "
            "WHERE video_path=? AND status IN ('draft','approved','failed')",
            (note, now(), video_path))
        return int(cur.rowcount)


def drafts() -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute(
            "SELECT * FROM videos WHERE status='draft' ORDER BY created_at"
        ).fetchall()


# A post claims its row before it starts ("posting since <time>"), so two runs
# at once (the nightly upload and a manual --pending) cannot both send it. A
# claim older than this is a run that died part-way; the row becomes eligible
# again, and instagram.find_existing() checks the account before re-posting.
CLAIM_STALE = timedelta(minutes=30)
_CLAIM = "posting since "


def _claim_cutoff() -> str:
    return _CLAIM + (datetime.now(timezone.utc) - CLAIM_STALE).isoformat(timespec="seconds")


def ig_pending() -> list[sqlite3.Row]:
    """Published to YouTube, not yet on Instagram, and nobody posting it now."""
    with conn() as c:
        return c.execute(
            "SELECT * FROM videos WHERE status='published' AND instagram_id IS NULL "
            "AND (ig_status IS NULL OR (ig_status='posting' AND ig_note < ?)) "
            "ORDER BY published_at", (_claim_cutoff(),)).fetchall()


def claim_instagram(video_id: int, also: tuple[str, ...] = ()) -> bool:
    """Mark a video as being posted. False if it is posted or another run has it.

    One UPDATE, so the check and the claim cannot be split by another process.
    `also` lets a manual --post take a failed or skipped video.
    """
    stamp = _CLAIM + datetime.now(timezone.utc).isoformat(timespec="seconds")
    extra = "".join(" OR ig_status=?" for _ in also)
    with conn() as c:
        cur = c.execute(
            "UPDATE videos SET ig_status='posting', ig_note=? WHERE id=? "
            "AND instagram_id IS NULL AND (ig_status IS NULL" + extra +
            " OR (ig_status='posting' AND ig_note < ?))",
            (stamp, video_id, *also, _claim_cutoff()))
        return cur.rowcount == 1


def mark_instagram(video_id: int, status: str, media_id: str | None = None,
                   note: str | None = None) -> None:
    with conn() as c:
        c.execute("UPDATE videos SET ig_status=?, instagram_id=?, ig_note=? "
                  "WHERE id=?", (status, media_id, note, video_id))


def approved() -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute(
            "SELECT * FROM videos WHERE status='approved' ORDER BY decided_at"
        ).fetchall()


def get_video(video_id: int) -> sqlite3.Row | None:
    with conn() as c:
        return c.execute("SELECT * FROM videos WHERE id=?", (video_id,)).fetchone()


def set_status(video_id: int, status: str, note: str | None = None) -> None:
    with conn() as c:
        c.execute("UPDATE videos SET status=?, note=?, decided_at=? WHERE id=?",
                  (status, note, now(), video_id))


def note_video(video_id: int, note: str) -> None:
    """Record why something happened without changing the video's status."""
    with conn() as c:
        c.execute("UPDATE videos SET note=? WHERE id=?", (note, video_id))


def failed() -> list[sqlite3.Row]:
    with conn() as c:
        return c.execute("SELECT * FROM videos WHERE status='failed' "
                         "ORDER BY id").fetchall()


def update_meta(video_id: int, title: str, description: str) -> None:
    with conn() as c:
        c.execute("UPDATE videos SET title=?, description=? WHERE id=?",
                  (title, description, video_id))


def mark_published(video_id: int, youtube_id: str) -> None:
    with conn() as c:
        c.execute("UPDATE videos SET status='published', youtube_id=?, "
                  "published_at=? WHERE id=?", (youtube_id, now(), video_id))


def record_metrics(video_id: int, views: int, likes: int, comments: int) -> None:
    with conn() as c:
        c.execute("INSERT INTO metrics(video_id,checked_at,views,likes,comments)"
                  " VALUES (?,?,?,?,?)", (video_id, now(), views, likes, comments))


def performance() -> list[sqlite3.Row]:
    """Latest metrics per published video — what the review screen shows you so
    you learn which hooks actually worked."""
    with conn() as c:
        return c.execute("""
            SELECT v.id, v.title, v.youtube_id, v.published_at,
                   m.views, m.likes, m.comments, m.checked_at,
                   ROUND(100.0 * m.likes / NULLIF(m.views,0), 2) AS like_rate
            FROM videos v
            LEFT JOIN metrics m ON m.id = (
                SELECT id FROM metrics WHERE video_id = v.id
                ORDER BY checked_at DESC LIMIT 1)
            WHERE v.status='published'
            ORDER BY v.published_at DESC
        """).fetchall()


IG_FIELDS = ("views", "reach", "likes", "comments", "saved", "shares",
             "avg_watch_ms")


def ig_posted() -> list[sqlite3.Row]:
    """Everything on Instagram, including back-catalogue videos sent by hand."""
    with conn() as c:
        return c.execute("SELECT * FROM videos WHERE instagram_id IS NOT NULL "
                         "ORDER BY id").fetchall()


def record_ig_metrics(video_id: int, stats: dict) -> None:
    with conn() as c:
        c.execute(f"INSERT INTO ig_metrics(video_id,checked_at,{','.join(IG_FIELDS)})"
                  f" VALUES (?,?,{','.join('?' * len(IG_FIELDS))})",
                  (video_id, now(), *(stats.get(k) for k in IG_FIELDS)))


def ig_performance() -> list[sqlite3.Row]:
    """Latest Instagram numbers per posted video, newest post first."""
    with conn() as c:
        return c.execute("""
            SELECT v.id, v.title, v.instagram_id, v.published_at,
                   m.views, m.reach, m.likes, m.comments, m.saved, m.shares,
                   m.avg_watch_ms, m.checked_at,
                   ROUND(100.0 * m.likes / NULLIF(m.views,0), 2) AS like_rate
            FROM videos v
            LEFT JOIN ig_metrics m ON m.id = (
                SELECT id FROM ig_metrics WHERE video_id = v.id
                ORDER BY checked_at DESC, id DESC LIMIT 1)
            WHERE v.instagram_id IS NOT NULL
            ORDER BY v.id DESC
        """).fetchall()
