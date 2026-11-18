"""Analytics: retention curves and thumbnail impressions, with Google stubbed.

    python tests/test_analytics.py
"""

from __future__ import annotations

import io
import json
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import analytics as A          # noqa: E402
from autoedits import db as D                 # noqa: E402


def _curve(values):
    """100 points; values is a function of the ratio 0.01..1.00."""
    return [{"elapsedVideoTimeRatio": i / 100, "audienceWatchRatio": values(i / 100)}
            for i in range(1, 101)]


class _Query:
    def __init__(self, rows=None, fail=None):
        self.rows, self.fail, self.calls = rows or [], fail, []

    def reports(self):
        return self

    def query(self, **kw):
        self.calls.append(kw)
        if self.fail and self.fail(kw):
            from googleapiclient.errors import HttpError
            import httplib2
            raise HttpError(httplib2.Response({"status": 400}), b"bad metrics pair")
        cols = ["elapsedVideoTimeRatio"] + kw["metrics"].split(",")
        rows = [[r["elapsedVideoTimeRatio"]] + [r.get(c, 0.5) for c in cols[1:]]
                for r in self.rows]
        return _Exec({"columnHeaders": [{"name": c} for c in cols], "rows": rows})


class _Exec:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


def test_the_steepest_drop_is_found_and_timed():
    # Half the viewers leave between 2 and 5 seconds of a 30 s Short.
    curve = _curve(lambda x: 1.0 if x < 0.07 else (0.5 if x > 0.17 else 1.0 - 5 * (x - 0.07)))
    a, b, lost = A.biggest_drop(curve, 30)
    assert 1.5 <= a <= 3.0 and lost >= 0.45, (a, b, lost)
    assert abs(A._at(curve, 0.5) - 0.5) < 1e-9


def test_a_drop_is_blamed_on_the_scene_that_was_on_screen():
    """The point of the curve: which scene type people leave on."""
    tmp = tempfile.TemporaryDirectory()
    old = D.DB_PATH
    try:
        D.DB_PATH = Path(tmp.name) / "t.db"
        D.init()
        slug = Path(tmp.name) / "work" / "honda"
        slug.mkdir(parents=True)
        (slug / "spec.json").write_text(json.dumps({"scenes": [
            {"type": "hook"}, {"type": "stat"}, {"type": "compare"},
            {"type": "verdict"}, {"type": "question"}]}))
        (slug / "durations.json").write_text(json.dumps([3.5, 4.0, 7.0, 5.0, 6.0]))
        with D.conn() as c:
            c.execute("INSERT INTO videos(status,title,video_path,youtube_id,created_at) "
                      "VALUES ('published','Honda',?,'yt1','2026-11-08')",
                      (str(slug / "honda.mp4"),))
        tl = A.scene_timeline("yt1")
        assert [k for k, _, _ in tl] == ["hook", "stat", "compare", "verdict", "question"]
        assert A.scene_at(tl, 1.0) == "hook"
        assert A.scene_at(tl, 9.0) == "compare"
        assert A.scene_timeline("not-ours") == []
    finally:
        D.DB_PATH = old
        tmp.cleanup()


def test_the_report_prints_one_line_per_video_and_saves_the_curve():
    curve = _curve(lambda x: 0.9 - 0.6 * x)
    q = _Query(curve)
    real_client, real_out, real_tl = A._client, A.RETENTION_OUT, A.scene_timeline
    with tempfile.TemporaryDirectory() as tmp:
        try:
            A._client = lambda: q
            A.RETENTION_OUT = Path(tmp) / "retention.csv"
            A.scene_timeline = lambda vid: [("hook", 0, 4), ("compare", 4, 30)]
            rows = [{"video": "v1", "title": "Land Cruiser 70", "views": 292, "length_s": 28},
                    {"video": "v2", "title": "Tyres", "views": 12, "length_s": 30}]
            out = io.StringIO()
            with redirect_stdout(out):
                saved = A.retention_report(rows)
            text = out.getvalue()
            assert "Land Cruiser 70" in text and "Tyres" not in text, text
            assert "at 3s" in text and "at the end" in text, text
            assert len(saved) == 100 and A.RETENTION_OUT.exists()
            assert q.calls[0]["filters"] == "video==v1"
            assert q.calls[0]["dimensions"] == "elapsedVideoTimeRatio"
        finally:
            A._client, A.RETENTION_OUT, A.scene_timeline = real_client, real_out, real_tl


def test_a_refused_metric_pair_falls_back_to_watch_ratio_alone():
    q = _Query(_curve(lambda x: 0.8), fail=lambda kw: "relative" in kw["metrics"])
    real = A._client
    try:
        A._client = lambda: q
        curve = A.retention_curve("v1")
    finally:
        A._client = real
    assert len(curve) == 100 and len(q.calls) == 2, len(q.calls)


REACH_CSV = (
    "date,channel_id,video_id,video_thumbnail_impressions,video_thumbnail_impressions_ctr\n"
    "20261110,UC1,v1,1000,0.05\n"
    "20261111,UC1,v1,3000,0.03\n"
    "20261111,UC1,v2,500,4.0\n"          # a percentage, not a fraction
    "20261001,UC1,v1,99999,0.9\n")       # outside the window


def test_impressions_are_summed_and_ctr_is_weighted_by_impressions():
    acc = A.parse_reach(REACH_CSV, "2026-11-01", "2026-11-14")
    imp, clicks = acc["v1"]
    assert imp == 4000 and abs(clicks / imp - 0.035) < 1e-9, (imp, clicks)
    assert abs(acc["v2"][1] / acc["v2"][0] - 0.04) < 1e-9


class _Reporting:
    def __init__(self, jobs, reports=(), fail=None):
        self._jobs, self._reports, self.fail, self.created = list(jobs), list(reports), fail, []

    def jobs(self):
        return self

    def list(self, **kw):
        if self.fail:
            from googleapiclient.errors import HttpError
            import httplib2
            raise HttpError(httplib2.Response({"status": 403}),
                            b'{"error": {"errors": [{"reason": "accessNotConfigured"}]}}')
        if "jobId" in kw:
            return _Exec({"reports": self._reports})
        return _Exec({"jobs": self._jobs})

    def create(self, body):
        self.created.append(body)
        return _Exec({"id": "job9", **body})

    def reports(self):
        return self


def test_setup_creates_the_job_once():
    rep = _Reporting([])
    real = A._reporting
    try:
        A._reporting = lambda: rep
        with redirect_stdout(io.StringIO()):
            assert A.reach_setup() == 0
        assert rep.created == [{"reportTypeId": "channel_reach_basic_a1",
                                "name": "autoedits reach"}]
        rep2 = _Reporting([{"id": "job9", "reportTypeId": "channel_reach_basic_a1"}])
        A._reporting = lambda: rep2
        with redirect_stdout(io.StringIO()):
            assert A.reach_setup() == 0
        assert rep2.created == []
    finally:
        A._reporting = real


def test_impressions_say_what_to_do_when_not_set_up_or_not_enabled():
    real = A._reporting
    try:
        for rep, expect in ((_Reporting([]), "--reach-setup"),
                            (_Reporting([], fail=True), "enable \"YouTube Reporting API\"")):
            A._reporting = lambda rep=rep: rep
            out = io.StringIO()
            with redirect_stdout(out):
                assert A.reach_by_video(14) == {}
            assert expect in out.getvalue(), out.getvalue()
    finally:
        A._reporting = real


def test_daily_files_are_downloaded_once_and_read_from_disk_after():
    rep = _Reporting([{"id": "job9", "reportTypeId": "channel_reach_basic_a1"}],
                     [{"id": "r1", "startTime": "2026-11-10T08:00:00Z",
                       "downloadUrl": "https://example/r1"}])
    fetched = []
    real_rep, real_dl, real_dir, real_range = A._reporting, A._download, A.REACH_DIR, A._range
    with tempfile.TemporaryDirectory() as tmp:
        try:
            A._reporting = lambda: rep
            A._download = lambda url: fetched.append(url) or REACH_CSV
            A.REACH_DIR = Path(tmp)
            A._range = lambda days: ("2026-11-01", "2026-11-14")
            with redirect_stdout(io.StringIO()):
                first = A.reach_by_video(14)
                second = A.reach_by_video(14)
        finally:
            A._reporting, A._download, A.REACH_DIR, A._range = real_rep, real_dl, real_dir, real_range
    assert fetched == ["https://example/r1"], fetched
    assert first == second and first["v1"][0] == 4000, first


if __name__ == "__main__":
    bad = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok    {name}")
            except AssertionError as exc:
                bad += 1
                print(f"FAIL  {name}  {exc}")
    raise SystemExit(bad)
