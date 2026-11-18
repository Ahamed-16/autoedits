"""
Pull YouTube Analytics into the repo, so the numbers stop living in screenshots.

    python -m autoedits.analytics            # last 28 days
    python -m autoedits.analytics 90         # last 90 days

Views, likes and comments come from the Data API and are already handled by
`publish.py --metrics`. Everything that actually tells you whether a video
worked — how far people watch, and where they arrived from — lives in the
*Analytics* API, which is a separate service and a separate OAuth scope.

That scope was added to publish.SCOPES, which invalidates the token you have.
Before this works, once:

    1. In Google Cloud Console, enable "YouTube Analytics API" on the same
       project as your existing OAuth client.
    2. python -m autoedits.publish --auth

Written to data/analytics.csv so it can be diffed week to week.

Two more sections since 17 Nov 2026:

  Where people leave   The retention curve of each top video (100 points),
                       read for the second it loses the most viewers and the
                       scene that was on screen then. Saved to
                       data/retention.csv.
  Impressions and CTR  How often each thumbnail was shown and how often it
                       was tapped. These exist only in the separate YouTube
                       Reporting API, as daily files, so once:
                         1. In Google Cloud Console, enable "YouTube Reporting
                            API" on the same project. The login you have
                            already covers it; no re-authorising.
                         2. python -m autoedits.analytics --reach-setup
                       The first daily files appear within about two days.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from . import db
from .audit import _seconds
from .config import ROOT
from .publish import credentials, service, SCOPES

OUT = ROOT / "data" / "analytics.csv"

# averageViewPercentage is the closest API equivalent of the "stayed to watch"
# figure Studio shows on a Short. It is the one number worth watching.
VIDEO_METRICS = ("views,estimatedMinutesWatched,averageViewDuration,"
                 "averageViewPercentage,likes,comments,subscribersGained")


def _client():
    return build("youtubeAnalytics", "v2", credentials=credentials())


def _range(days: int) -> tuple[str, str]:
    end = date.today() - timedelta(days=1)      # today is always incomplete
    return (end - timedelta(days=days)).isoformat(), end.isoformat()


def by_video(days: int = 28) -> list[dict]:
    start, end = _range(days)
    try:
        resp = _client().reports().query(
            ids="channel==MINE", startDate=start, endDate=end,
            metrics=VIDEO_METRICS, dimensions="video",
            sort="-views", maxResults=200).execute()
    except HttpError as exc:
        print(f"  (per-video report unavailable: {str(exc)[:80]})")
        return []

    cols = [h["name"] for h in resp.get("columnHeaders", [])]
    rows = [dict(zip(cols, r)) for r in resp.get("rows", [])]

    # Analytics returns ids and nothing else. Reading the local database only
    # names the handful this pipeline published, which left 133 rows as raw
    # ids — a report you cannot act on. Names come from the Data API instead.
    meta = _meta([r["video"] for r in rows if r.get("video")])
    for r in rows:
        title, length = meta.get(r.get("video"), ("", 0))
        r["title"] = title
        r["length_s"] = length
        # A Short that loops counts the replay, so averageViewPercentage runs
        # past 100. That is not an error — it is the strongest signal in here.
        r["loops"] = round((r.get("averageViewDuration") or 0) / length, 2) \
            if length else ""
    return rows


def _meta(ids: list[str]) -> dict[str, tuple[str, int]]:
    """Title and length for each video id, from the Data API."""
    yt, out = service(), {}
    for i in range(0, len(ids), 50):
        resp = yt.videos().list(part="snippet,contentDetails",
                                id=",".join(ids[i:i + 50])).execute()
        for it in resp.get("items", []):
            out[it["id"]] = (it["snippet"]["title"],
                             _seconds(it["contentDetails"].get("duration", "")))
    return out


def traffic(days: int = 28) -> list[dict]:
    """Views by traffic source.

    subscribersGained is NOT a supported metric alongside
    insightTrafficSourceType — the API rejects the whole query rather than
    dropping the column, and that refusal used to kill the entire run. Which
    source converts has to be inferred from the per-video table instead.
    """
    start, end = _range(days)
    try:
        resp = _client().reports().query(
            ids="channel==MINE", startDate=start, endDate=end,
            metrics="views,estimatedMinutesWatched",
            dimensions="insightTrafficSourceType", sort="-views").execute()
    except HttpError as exc:
        print(f"  (traffic-source report unavailable: {str(exc)[:80]})")
        return []
    cols = [h["name"] for h in resp.get("columnHeaders", [])]
    return [dict(zip(cols, r)) for r in resp.get("rows", [])]


# ------------------------------------------------------------- retention --

RETENTION_OUT = ROOT / "data" / "retention.csv"
RETENTION_MIN_VIEWS = 30     # below this the curve is a handful of people
RETENTION_TOP = 10           # how many videos get a curve per run
EARLY_SECONDS = 3            # the swipe-away window on a Short


def retention_curve(video_id: str, days: int = 90) -> list[dict]:
    """The 100-point retention curve of one video.

    audienceWatchRatio is the share of viewers still watching at each point,
    and on a Short it passes 1.0 where people rewatch. The window is wide on
    purpose: a curve covers the video's whole life, not the report window.
    relativeRetentionPerformance (0-1, 0.5 = median for videos of that
    length) is asked for too, and dropped if the API refuses the pair.
    """
    start, end = _range(days)
    for metrics in ("audienceWatchRatio,relativeRetentionPerformance",
                    "audienceWatchRatio"):
        try:
            resp = _client().reports().query(
                ids="channel==MINE", startDate=start, endDate=end,
                metrics=metrics, dimensions="elapsedVideoTimeRatio",
                filters=f"video=={video_id}").execute()
        except HttpError as exc:
            if metrics == "audienceWatchRatio":
                print(f"  (retention for {video_id} unavailable: {str(exc)[:80]})")
                return []
            continue
        cols = [h["name"] for h in resp.get("columnHeaders", [])]
        return [dict(zip(cols, r)) for r in resp.get("rows", [])]
    return []


def _at(curve: list[dict], ratio: float) -> float | None:
    """audienceWatchRatio at a point in the video, interpolated."""
    pts = sorted((float(p["elapsedVideoTimeRatio"]), float(p["audienceWatchRatio"]))
                 for p in curve if p.get("audienceWatchRatio") is not None)
    if not pts:
        return None
    if ratio <= pts[0][0]:
        return pts[0][1]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= ratio <= x1:
            return y0 + (y1 - y0) * (ratio - x0) / ((x1 - x0) or 1)
    return pts[-1][1]


def biggest_drop(curve: list[dict], length_s: float) -> tuple[float, float, float] | None:
    """(from_s, to_s, share lost) for the steepest fall over any 10% of the video.

    One point to the next is too noisy at 100 points; a tenth of the video is
    about three seconds of a Short, which is the scale a scene works at.
    """
    pts = sorted((float(p["elapsedVideoTimeRatio"]), float(p["audienceWatchRatio"]))
                 for p in curve if p.get("audienceWatchRatio") is not None)
    if len(pts) < 2 or not length_s:
        return None
    best = None
    for i, (x0, y0) in enumerate(pts):
        j = next((k for k in range(i + 1, len(pts)) if pts[k][0] - x0 >= 0.1), None)
        if j is None:
            break
        loss = y0 - pts[j][1]
        if best is None or loss > best[2]:
            best = (x0 * length_s, pts[j][0] * length_s, loss)
    return best


def scene_timeline(youtube_id: str) -> list[tuple[str, float, float]]:
    """(scene type, start s, end s) for a video this pipeline made, else []."""
    with db.conn() as c:
        row = c.execute("SELECT video_path FROM videos WHERE youtube_id=?",
                        (youtube_id,)).fetchone()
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
        out.append((sc.get("type", "?"), t, t + float(dur)))
        t += float(dur)
    return out


def scene_at(timeline: list[tuple[str, float, float]], second: float) -> str | None:
    for kind, a, b in timeline:
        if a <= second < b:
            return kind
    return timeline[-1][0] if timeline else None


def retention_report(rows: list[dict], top: int = RETENTION_TOP) -> list[dict]:
    """Print where each top video loses people; return rows for the CSV."""
    picks = [r for r in rows if (r.get("views") or 0) >= RETENTION_MIN_VIEWS
             and r.get("length_s")][:top]
    if not picks:
        return []
    print(f"\nWhere people leave (top {len(picks)} with {RETENTION_MIN_VIEWS}+ views):")
    saved, blame = [], {}
    for r in picks:
        curve = retention_curve(r["video"])
        if not curve:
            continue
        length = float(r["length_s"])
        early = _at(curve, min(1.0, EARLY_SECONDS / length))
        end = _at(curve, 1.0)
        drop = biggest_drop(curve, length)
        where = ""
        if drop:
            kind = scene_at(scene_timeline(r["video"]), drop[0])
            if kind:
                blame[kind] = blame.get(kind, 0) + 1
            where = (f"; steepest drop {drop[0]:.0f}-{drop[1]:.0f}s"
                     + (f" ({kind})" if kind else ""))
        print(f"  {100 * (early or 0):4.0f}% at {EARLY_SECONDS}s  "
              f"{100 * (end or 0):4.0f}% at the end{where}  "
              f"{(r.get('title') or r['video'])[:40]}")
        for p in curve:
            saved.append({"video": r["video"], "title": r.get("title", ""),
                          "ratio": p.get("elapsedVideoTimeRatio"),
                          "second": round(float(p["elapsedVideoTimeRatio"]) * length, 2),
                          "audienceWatchRatio": p.get("audienceWatchRatio"),
                          "relativeRetentionPerformance":
                              p.get("relativeRetentionPerformance", "")})
    if blame:
        order = ", ".join(f"{k} {v}" for k, v in sorted(blame.items(), key=lambda kv: -kv[1]))
        print(f"  Scene on screen at the steepest drop: {order}")
    if saved:
        RETENTION_OUT.parent.mkdir(parents=True, exist_ok=True)
        with RETENTION_OUT.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(saved[0]))
            w.writeheader(); w.writerows(saved)
    return saved


# --------------------------------------------- impressions (Reporting API) --

REACH_TYPE = "channel_reach_basic_a1"
REACH_DIR = ROOT / "data" / "reach"
_NOT_ENABLED = ("The YouTube Reporting API is not enabled for this project. In "
                "Google Cloud Console, open the project your client_secret.json "
                "belongs to, enable \"YouTube Reporting API\", then run this again.")


def _disabled(exc: HttpError) -> bool:
    """Google's answer when an API is switched off for the project. The reason
    sits in the response body, which str(exc) does not always include."""
    body = (getattr(exc, "content", b"") or b"").decode("utf-8", "replace")
    text = f"{exc} {body}"
    return "accessNotConfigured" in text or "has not been used" in text \
        or "SERVICE_DISABLED" in text


def _reporting():
    return build("youtubereporting", "v1", credentials=credentials())


def _reach_job(client) -> dict | None:
    resp = client.jobs().list().execute()
    return next((j for j in resp.get("jobs", []) if j.get("reportTypeId") == REACH_TYPE),
                None)


def reach_setup() -> int:
    """Ask YouTube to start writing the daily impressions file. Run once."""
    try:
        client = _reporting()
        job = _reach_job(client)
        if job:
            print(f"Already set up (job {job['id']}, since {job.get('createTime', '')[:10]}).")
            return 0
        job = client.jobs().create(body={"reportTypeId": REACH_TYPE,
                                         "name": "autoedits reach"}).execute()
    except HttpError as exc:
        print(_NOT_ENABLED if _disabled(exc)
              else f"Could not set up the impressions report: {str(exc)[:200]}")
        return 1
    print(f"Set up (job {job['id']}). YouTube writes one file a day; the first "
          f"appear within about two days. Then run: python -m autoedits.analytics")
    return 0


def _download(url: str) -> str:
    from google.auth.transport.requests import AuthorizedSession
    resp = AuthorizedSession(credentials()).get(url, timeout=60)
    resp.raise_for_status()
    return resp.text


def parse_reach(text: str, start: str, end: str, into: dict | None = None) -> dict:
    """Add one daily file's rows into {video_id: [impressions, clicks]}."""
    into = {} if into is None else into
    lo, hi = start.replace("-", ""), end.replace("-", "")
    for row in csv.DictReader(io.StringIO(text)):
        day = (row.get("date") or "").replace("-", "")
        vid = row.get("video_id")
        if not vid or (day and not lo <= day <= hi):
            continue
        try:
            imp = float(row.get("video_thumbnail_impressions") or 0)
            ctr = float(row.get("video_thumbnail_impressions_ctr") or 0)
        except ValueError:
            continue
        if ctr > 1:                  # a percentage rather than a fraction
            ctr /= 100
        acc = into.setdefault(vid, [0.0, 0.0])
        acc[0] += imp
        acc[1] += imp * ctr
    return into


def reach_by_video(days: int = 28) -> dict[str, tuple[int, float]]:
    """{video_id: (impressions, click-through rate)} over the window, or {}."""
    start, end = _range(days)
    try:
        client = _reporting()
        job = _reach_job(client)
        if not job:
            print("  (impressions not set up yet: python -m autoedits.analytics --reach-setup)")
            return {}
        after = (datetime.fromisoformat(start) - timedelta(days=1)).isoformat() + "Z"
        reports, token = [], None
        while True:
            resp = client.jobs().reports().list(
                jobId=job["id"], startTimeAtOrAfter=after, pageToken=token).execute()
            reports += resp.get("reports", [])
            token = resp.get("nextPageToken")
            if not token:
                break
    except HttpError as exc:
        print("  (" + (_NOT_ENABLED if _disabled(exc)
                       else f"impressions unavailable: {str(exc)[:80]}") + ")")
        return {}
    if not reports:
        print("  (impressions set up; YouTube has not written the first daily file yet)")
        return {}
    REACH_DIR.mkdir(parents=True, exist_ok=True)
    acc: dict = {}
    for rep in reports:
        # Saved once, read from disk after: a daily file never changes, and a
        # later file for the same day (a re-issue) replaces it.
        name = f"{rep.get('startTime', '')[:10]}_{rep.get('id', '')}.csv"
        path = REACH_DIR / name
        try:
            text = path.read_text() if path.exists() else _download(rep["downloadUrl"])
        except Exception as exc:                      # noqa: BLE001
            print(f"  (could not fetch the {name} impressions file: {str(exc)[:80]})")
            continue
        if not path.exists():
            path.write_text(text)
        parse_reach(text, start, end, acc)
    return {v: (int(i), (c / i if i else 0.0)) for v, (i, c) in acc.items()}


def run(days: int = 28) -> int:
    start, end = _range(days)
    print(f"\nYouTube Analytics — {start} to {end}\n")

    src = traffic(days)
    if src:
        total = sum(r["views"] for r in src) or 1
        print("Where the views came from:")
        for r in src:
            print(f"  {r['insightTrafficSourceType']:<24} {r['views']:>7,}  "
                  f"{100 * r['views'] / total:5.1f}%")

    rows = by_video(days)
    if not rows:
        print("\nNo per-video rows returned for this window.")
        return 0

    reach = reach_by_video(days)
    for r in rows:
        if r.get("video") in reach:
            r["impressions"], r["impressions_ctr"] = reach[r["video"]]

    print(f"\nTop videos by views ({len(rows)} in the window):")
    head = f"  {'views':>7}  {'watched':>7}  {'loops':>5} {'subs':>5} {'/1k':>6}"
    if reach:
        head += f"  {'shown':>7} {'ctr':>5}"
    print(head + "  title")
    for r in rows[:20]:
        pct = r.get("averageViewPercentage") or 0
        loops = r.get("loops") or 0
        subs = r.get("subscribersGained", 0) or 0
        per1k = 1000 * subs / r["views"] if r["views"] else 0
        name = (r.get("title") or r.get("video", ""))[:46]
        extra = ""
        if reach:
            imp, ctr = r.get("impressions"), r.get("impressions_ctr")
            extra = (f"  {imp:>7,} {100 * ctr:>4.1f}%" if imp is not None
                     else f"  {'-':>7} {'-':>5}")
        print(f"  {r['views']:>7,}  {pct:>6.1f}%  {loops:>5.2f} {subs:>5} "
              f"{per1k:>6.2f}{extra}  {name}")

    # The number this channel actually turns on. A video can be watched to the
    # end and still convert nobody: retention says the video worked, subs per
    # thousand says the CHANNEL worked. They are different problems with
    # different fixes, and only one of them is about the video you just made.
    conv = [r for r in rows if r["views"] >= 30]
    if conv:
        best = max(conv, key=lambda r: (r.get("subscribersGained", 0) or 0) / r["views"])
        b = (best.get("subscribersGained", 0) or 0)
        print(f"\nBest converter (30+ views): {1000 * b / best['views']:.2f} "
              f"subs per 1,000 — {(best.get('title') or '')[:44]}")
        dead = sum(1 for r in conv if not r.get("subscribersGained"))
        print(f"{dead} of {len(conv)} videos with 30+ views gained no "
              f"subscribers at all.")

    retention_report(rows)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=sorted({k for r in rows for k in r}))
        w.writeheader(); w.writerows(rows)
    print(f"\nFull table: {OUT}")
    print("Anything under about 30% stayed is the format failing, not the "
          "topic.\n")
    return 0


if __name__ == "__main__":
    if "yt-analytics.readonly" not in " ".join(SCOPES):
        print("The analytics scope is missing from publish.SCOPES.")
        raise SystemExit(1)
    if "--reach-setup" in sys.argv:
        raise SystemExit(reach_setup())
    n = next((int(a) for a in sys.argv[1:] if a.isdigit()), 28)
    raise SystemExit(run(n))
