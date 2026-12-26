"""Comment replies: drafted at night, posted only on a click.

    python tests/test_comments.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import comments as C        # noqa: E402
from autoedits import db as D              # noqa: E402

ME = "UCme"


class _Exec:
    def __init__(self, value):
        self.value = value

    def execute(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class FakeYT:
    """Just enough of the YouTube Data API for these tests."""

    def __init__(self, threads, replies=None, videos=None):
        self.threads, self.replies = threads, replies or {}
        self.videos_ = videos or {}
        self.inserted = []

    def channels(self):
        return self

    def commentThreads(self):
        return _Threads(self)

    def comments(self):
        return _Comments(self)

    def videos(self):
        return _Videos(self)

    def list(self, **kw):                  # channels().list
        return _Exec({"items": [{"id": ME}]})


class _Threads:
    def __init__(self, yt):
        self.yt = yt

    def list(self, **kw):
        assert kw["allThreadsRelatedToChannelId"] == ME
        return _Exec({"items": self.yt.threads})


class _Comments:
    def __init__(self, yt):
        self.yt = yt

    def list(self, **kw):
        return _Exec({"items": self.yt.replies.get(kw["parentId"], [])})

    def insert(self, **kw):
        self.yt.inserted.append(kw["body"]["snippet"])
        return _Exec({"id": f"reply-{len(self.yt.inserted)}"})


class _Videos:
    def __init__(self, yt):
        self.yt = yt

    def list(self, **kw):
        ids = kw["id"].split(",")
        return _Exec({"items": [{"id": i, "snippet": {"title": t, "description": d}}
                                for i, (t, d) in self.yt.videos_.items() if i in ids]})


def _thread(cid, text, author="UCviewer", video="vid1", replies=(), total=None):
    return {"id": cid, "snippet": {
        "videoId": video, "totalReplyCount": len(replies) if total is None else total,
        "topLevelComment": {"id": cid, "snippet": {
            "authorChannelId": {"value": author}, "authorDisplayName": "Viewer",
            "textDisplay": text, "publishedAt": "2026-12-23T10:00:00Z"}}},
        "replies": {"comments": [{"snippet": {"authorChannelId": {"value": a}}}
                                 for a in replies]}}


def _with_db(fn):
    tmp = tempfile.TemporaryDirectory()
    old = D.DB_PATH
    D.DB_PATH = Path(tmp.name) / "t.db"
    try:
        D.init()
        fn()
    finally:
        D.DB_PATH = old
        tmp.cleanup()


def test_triage():
    assert C.triage("RULES") == "rules"
    assert C.triage("rules please") == "rules"
    assert C.triage("check my channel www.spam.com") == "spam"
    assert C.triage("whatsapp +971 50 123 4567") == "spam"
    assert C.triage("2018 - 2023 Mustangs too?") == "question", "years are not a phone number"
    assert C.triage("How much is the Tekton?") == "question"
    assert C.triage("Great video") == "other"


def test_invented_numbers_are_caught():
    assert C.invented_numbers("From 71,900, with 153 hp", "price?", "Tekton", "AED 71,900") == ["153"]
    assert C.invented_numbers("Thanks for watching!", "nice") == []


def test_fetch_skips_answered_own_and_known_threads():
    def run():
        yt = FakeYT([
            _thread("c1", "Nice car"),
            _thread("c2", "Answered already", replies=[ME]),
            _thread("c3", "Mine", author=ME),
            _thread("c4", "Answered on page two", total=7),
        ], replies={"c4": [{"snippet": {"authorChannelId": {"value": ME}}}]})
        got = [r["comment_id"] for r in C.fetch(yt)]
        assert got == ["c1"], got
        C.ensure()
        C.save_new([{"comment_id": "c1", "text": "Nice car"}])
        assert C.fetch(yt) == [], "a comment already in the table came back"
    _with_db(run)


def test_nightly_drafts_but_never_posts():
    def run():
        yt = FakeYT([_thread("c1", "RULES"), _thread("c2", "Love it"),
                     _thread("c3", "promo www.x.com")],
                    videos={"vid1": ("Myth or Fact", "desc")})
        res = C.fetch_and_draft(yt, drafter=lambda r, d: ("Thanks!", ""))
        assert res == {"ready": True, "new": 3, "drafted": 2}, res
        assert yt.inserted == [], "the nightly step posted something"
        rows = {r["comment_id"]: r for r in C.waiting_rows()}
        assert rows["c1"]["kind"] == "rules"
        assert rows["c2"]["draft"] == "Thanks!"
        assert "c3" not in rows, "spam should not wait for a reply"
    _with_db(run)


def test_rules_gets_the_fixed_reply_without_a_model_call():
    draft, note = C.draft_for({"text": "RULES", "kind": "rules"})
    assert C.CHECKLIST_URL in draft and note == ""


def test_draft_limit_leaves_the_rest_for_later():
    def run():
        yt = FakeYT([_thread(f"c{i}", "Nice") for i in range(5)])
        res = C.fetch_and_draft(yt, limit=2, drafter=lambda r, d: ("Thanks!", ""))
        assert res["drafted"] == 2
        st = sorted(r["status"] for r in C.waiting_rows())
        assert st == ["drafted", "drafted", "new", "new", "new"], st
    _with_db(run)


def test_not_connected_does_nothing():
    def run():
        old = C.service
        C.service = lambda interactive=False: None
        try:
            assert C.fetch_and_draft()["ready"] is False
        finally:
            C.service = old
    _with_db(run)


def test_post_reply_posts_once_and_records_it():
    def run():
        C.ensure()
        C.save_new([{"comment_id": "c1", "text": "Nice", "status": "drafted",
                     "draft": "Thanks!"}])
        yt = FakeYT([])
        rid = C.post_reply("c1", "Thanks, glad you liked it!", yt=yt)
        assert rid == "reply-1"
        assert yt.inserted == [{"parentId": "c1", "textOriginal": "Thanks, glad you liked it!"}]
        assert C.waiting_rows() == [], "a posted reply is still waiting"
        try:
            C.post_reply("c2", "   ", yt=yt)
        except ValueError:
            pass
        else:
            raise AssertionError("an empty reply was posted")
    _with_db(run)


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
