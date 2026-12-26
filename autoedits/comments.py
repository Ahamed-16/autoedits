"""
Replies to YouTube comments, drafted for you and posted only when you say so.

    python -m autoedits.comments --auth     # once: sign in for comment access
    python -m autoedits.comments --fetch    # pull new comments, draft replies
    python -m autoedits.comments --list     # what is waiting for your OK

The nightly pipeline runs the --fetch step. Nothing is ever posted from the
command line or the nightly run: a reply goes up only when you press "Post
reply" on the review app's Comments tab, after reading (and editing) it.

Why a separate login. Posting a reply needs the youtube.force-ssl scope.
Adding it to publish.SCOPES would invalidate token.json and stop the nightly
uploads until you re-authorised, so comments get their own token file,
token_comments.json (gitignored, like token.json). Until you run --auth the
nightly step prints one line and does nothing.

How drafts are made:
  * "RULES" comments get the fixed reply with the checklist link (YouTube
    doesn't make links in Shorts comments tappable, so it says to copy it).
  * Links, phone numbers and "DM me" comments are marked spam and never
    drafted; hide or delete those yourself in Studio.
  * Everything else gets a short draft from the same Groq model the scripts
    use, told to thank, answer only from the video's own title and
    description, and never guess a price or a rule. A draft containing a
    number that appears in neither the comment nor the video is flagged so
    you check it before posting.
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime, timezone

from . import db
from .config import CFG, ROOT

TOKEN = ROOT / "token_comments.json"
SCOPES = ["https://www.googleapis.com/auth/youtube.force-ssl"]

CHECKLIST_URL = "ahamed-16.github.io/autoedits/rules/"
RULES_REPLY = (f"Here's every 2027 UAE driving change in one list: {CHECKLIST_URL} "
               "(copy it into your browser, YouTube doesn't let links in Shorts "
               "comments be tapped). Thanks for watching!")

NIGHTLY_DRAFTS = int((CFG.get("comments") or {}).get("nightly_drafts", 10))
REPLY_MAX_CHARS = 280

SCHEMA = """
CREATE TABLE IF NOT EXISTS comment_replies (
    comment_id   TEXT PRIMARY KEY,
    video_id     TEXT,
    video_title  TEXT,
    author       TEXT,
    text         TEXT,
    published_at TEXT,
    kind         TEXT,          -- rules | spam | question | other
    draft        TEXT,
    note         TEXT,
    status       TEXT DEFAULT 'new',   -- new | drafted | posted | skipped | failed
    reply_id     TEXT,
    updated_at   TEXT
);
"""


def ensure() -> None:
    with db.conn() as c:
        c.executescript(SCHEMA)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ login --

def credentials(interactive: bool = False):
    """The comment login, or None. Never opens a browser unless interactive."""
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    creds = None
    if TOKEN.exists():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN), SCOPES)
        except (ValueError, OSError):
            creds = None
    if creds and not creds.valid and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            TOKEN.write_text(creds.to_json())
        except RefreshError:
            creds = None
    if creds and creds.valid:
        return creds
    if not interactive:
        return None
    from google_auth_oauthlib.flow import InstalledAppFlow
    from .publish import SECRETS
    creds = InstalledAppFlow.from_client_secrets_file(
        str(SECRETS), SCOPES).run_local_server(port=0)
    TOKEN.write_text(creds.to_json())
    return creds


def service(interactive: bool = False):
    creds = credentials(interactive)
    if creds is None:
        return None
    from googleapiclient.discovery import build
    return build("youtube", "v3", credentials=creds)


# ----------------------------------------------------------------- triage --

_RULES = re.compile(r"\brules\b", re.I)
_SPAM = re.compile(
    r"https?://|www\.|\.com\b|t\.me/|telegram|whats\s*app|wa\.me|\bdm me\b|"
    r"\bcontact me\b|\bpromot(e|ion)\b|\bcrypto\b|\bbitcoin\b|\bforex\b", re.I)
_PHONE = re.compile(r"\+?\d[\d\s()-]{7,}\d")
_QUESTION = re.compile(r"\?|^(how|what|which|why|where|when|is|are|can|does|do)\b", re.I)


def triage(text: str) -> str:
    t = (text or "").strip()
    if _SPAM.search(t) or any(sum(ch.isdigit() for ch in m) >= 9
                              for m in _PHONE.findall(t)):
        return "spam"
    if _RULES.search(t) and len(t.split()) <= 6:
        return "rules"
    if _QUESTION.search(t):
        return "question"
    return "other"


_NUM = re.compile(r"\d[\d,.]*\d|\d")


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "").rstrip(".") for n in _NUM.findall(text or "")}


def invented_numbers(reply: str, *context: str) -> list[str]:
    """Numbers in the draft that the comment and the video never mention."""
    known = set().union(*(_numbers(c) for c in context)) if context else set()
    return sorted(n for n in _numbers(reply) if n not in known)


# ---------------------------------------------------------------- drafting --

REPLY_SYSTEM = """You reply to YouTube comments for The Auto Edits, a UAE car \
channel run by one person who films Dubai car meets and explains UAE prices \
and driving rules. Write the reply the channel would post.

Rules:
- One or two short sentences, under 200 characters. Plain, friendly English.
- Thank people for kind words. Answer a question only if the answer is in the \
video title or description you are given. Never guess a price, fine, rule, \
spec or date; if you don't have it, say you'll look into it or point them to \
the dealer or the official source.
- No numbers unless they appear in the comment, title or description.
- No links, no hashtags, at most one emoji. Never mention AI.
- If the comment is rude, stay calm and brief. If it disagrees with a fact, \
thank them and say you'll double-check.
- Ending with a short question back is good when it fits."""

REPLY_SCHEMA = {"type": "object", "additionalProperties": False,
                "properties": {"reply": {"type": "string"}},
                "required": ["reply"]}


def draft_for(row: dict, description: str = "") -> tuple[str, str]:
    """(draft, note) for one comment row."""
    kind = row.get("kind") or triage(row.get("text", ""))
    if kind == "rules":
        return RULES_REPLY, ""
    from .script import _groq_json
    prompt = (f"Video title: {row.get('video_title', '')}\n"
              f"Video description: {(description or '')[:1200]}\n\n"
              f"Comment by {row.get('author', 'a viewer')}: {row.get('text', '')}\n\n"
              "Return JSON: {\"reply\": \"...\"}")
    raw = _groq_json(prompt, REPLY_SCHEMA, "comment_reply", want=400,
                     system=REPLY_SYSTEM)
    reply = (json.loads(raw).get("reply") or "").strip()[:REPLY_MAX_CHARS]
    extra = invented_numbers(reply, row.get("text", ""),
                             row.get("video_title", ""), description)
    note = (f"Check before posting: {', '.join(extra)} isn't in the comment or "
            "the video." if extra else "")
    return reply, note


# ---------------------------------------------------------------- fetching --

def _channel_id(yt) -> str:
    return yt.channels().list(part="id", mine=True).execute()["items"][0]["id"]


def _we_replied(yt, thread: dict, me: str) -> bool:
    """Has the channel already answered this thread (in YouTube or Studio)?"""
    shown = (thread.get("replies") or {}).get("comments") or []
    if any(((c.get("snippet") or {}).get("authorChannelId") or {}).get("value") == me
           for c in shown):
        return True
    total = (thread.get("snippet") or {}).get("totalReplyCount") or 0
    if total > len(shown):
        page = yt.comments().list(part="snippet", maxResults=100,
                                  parentId=thread["id"], textFormat="plainText").execute()
        return any(((c.get("snippet") or {}).get("authorChannelId") or {}).get("value") == me
                   for c in page.get("items") or [])
    return False


def fetch(yt, max_threads: int = 50) -> list[dict]:
    """New top-level comments on the channel that nobody from it answered."""
    ensure()
    me = _channel_id(yt)
    resp = yt.commentThreads().list(
        part="snippet,replies", allThreadsRelatedToChannelId=me,
        order="time", maxResults=max_threads, textFormat="plainText").execute()
    with db.conn() as c:
        known = {r["comment_id"] for r in c.execute(
            "SELECT comment_id FROM comment_replies")}
    out = []
    for th in resp.get("items") or []:
        top = th["snippet"]["topLevelComment"]
        sn = top["snippet"]
        if top["id"] in known:
            continue
        if (sn.get("authorChannelId") or {}).get("value") == me:
            continue
        if _we_replied(yt, th, me):
            continue
        out.append({"comment_id": top["id"], "video_id": th["snippet"].get("videoId"),
                    "author": sn.get("authorDisplayName", ""),
                    "text": sn.get("textDisplay") or sn.get("textOriginal") or "",
                    "published_at": sn.get("publishedAt", "")})
    return out


def _video_meta(yt, ids: list[str]) -> dict[str, tuple[str, str]]:
    out = {}
    ids = [i for i in ids if i]
    for i in range(0, len(ids), 50):
        resp = yt.videos().list(part="snippet", id=",".join(ids[i:i + 50])).execute()
        for it in resp.get("items") or []:
            out[it["id"]] = (it["snippet"].get("title", ""),
                             it["snippet"].get("description", ""))
    return out


def save_new(rows: list[dict]) -> None:
    with db.conn() as c:
        for r in rows:
            c.execute(
                "INSERT OR IGNORE INTO comment_replies (comment_id, video_id, "
                "video_title, author, text, published_at, kind, draft, note, "
                "status, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (r["comment_id"], r.get("video_id"), r.get("video_title", ""),
                 r.get("author", ""), r.get("text", ""), r.get("published_at", ""),
                 r.get("kind"), r.get("draft"), r.get("note"),
                 r.get("status", "new"), _now()))


def fetch_and_draft(yt=None, limit: int = NIGHTLY_DRAFTS, drafter=draft_for) -> dict:
    """The nightly step. Reads and drafts; never posts."""
    ensure()
    yt = yt or service()
    if yt is None:
        return {"ready": False, "new": 0, "drafted": 0}
    rows = fetch(yt)
    meta = _video_meta(yt, sorted({r["video_id"] for r in rows if r.get("video_id")}))
    drafted = 0
    for r in rows:
        title, desc = meta.get(r.get("video_id"), ("", ""))
        r["video_title"] = title
        r["kind"] = triage(r["text"])
        if r["kind"] == "spam":
            r["status"], r["note"] = "skipped", "Looks like spam or self-promotion; hide or delete it in Studio."
            continue
        if drafted >= limit:
            continue                      # left as 'new'; drafted on a later night
        try:
            r["draft"], r["note"] = drafter(r, desc)
            r["status"] = "drafted"
            drafted += 1
        except Exception as exc:          # noqa: BLE001
            r["note"] = f"Draft failed ({type(exc).__name__}); write this one yourself."
    save_new(rows)
    return {"ready": True, "new": len(rows), "drafted": drafted}


def nightly() -> None:
    res = fetch_and_draft()
    if not res["ready"]:
        print("\nComments: not connected. Run `python -m autoedits.comments --auth` "
              "once to get reply drafts in the review app.")
        return
    waiting = len(waiting_rows())
    print(f"\nComments: {res['new']} new, {res['drafted']} drafted tonight; "
          f"{waiting} waiting for your OK on the review app's Comments tab.")


# ------------------------------------------------------------ review + post --

def waiting_rows() -> list:
    ensure()
    with db.conn() as c:
        return c.execute(
            "SELECT * FROM comment_replies WHERE status IN ('drafted', 'new', 'failed') "
            "ORDER BY published_at DESC").fetchall()


def set_status(comment_id: str, status: str, note: str | None = None,
               reply_id: str | None = None, draft: str | None = None) -> None:
    with db.conn() as c:
        c.execute("UPDATE comment_replies SET status=?, note=COALESCE(?, note), "
                  "reply_id=COALESCE(?, reply_id), draft=COALESCE(?, draft), "
                  "updated_at=? WHERE comment_id=?",
                  (status, note, reply_id, draft, _now(), comment_id))


def post_reply(comment_id: str, text: str, yt=None) -> str:
    """Post one approved reply. Called only from the review app's button."""
    text = (text or "").strip()
    if not text:
        raise ValueError("empty reply")
    yt = yt or service()
    if yt is None:
        raise RuntimeError("Not connected. Run `python -m autoedits.comments --auth` first.")
    try:
        resp = yt.comments().insert(part="snippet", body={
            "snippet": {"parentId": comment_id, "textOriginal": text}}).execute()
    except Exception as exc:              # noqa: BLE001
        set_status(comment_id, "failed", note=f"Posting failed: {str(exc)[:160]}",
                   draft=text)
        raise
    set_status(comment_id, "posted", reply_id=resp.get("id"), draft=text, note="")
    return resp.get("id", "")


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--auth" in args:
        yt = service(interactive=True)
        name = yt.channels().list(part="snippet", mine=True).execute()["items"][0]["snippet"]["title"]
        print(f"Comment access connected for: {name}. Token saved to {TOKEN.name}.")
        raise SystemExit(0)
    if "--fetch" in args:
        nightly()
        raise SystemExit(0)
    for r in waiting_rows():
        print(f"[{r['status']}] {r['video_title'][:40]} | {r['author']}: {r['text'][:80]}")
        if r["draft"]:
            print(f"   reply: {r['draft']}")
        if r["note"]:
            print(f"   note: {r['note']}")
    raise SystemExit(0)
