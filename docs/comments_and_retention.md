# Comment replies and the retention loop (added 23 Dec 2026)

Two nightly steps, both inside a `try` so a failure never costs the night.

## Retention loop — `autoedits/retention.py`

- **What it does:** once a week (the first nightly run 7+ days after the last
  refresh), reads YouTube Analytics for the last 28 days: for the top 10 videos
  with 30+ views, how many viewers were still watching at 3 s and at the end,
  and the 10% of the video where the most of them left. For videos the
  pipeline built, it also records the scene type and the spoken line on screen
  at that moment. Saved to `data/retention_notes.json` (gitignored).
- **What the script writer gets:** a few lines in the prompt (not in SYSTEM):
  the typical 3-second hold, the scene type where viewers most often leave
  (only if 2+ videos agree), up to 3 lines that lost the most viewers with
  every number replaced by `#`, and the 2 titles whose openings held best.
  It is labelled "lessons about pacing, NOT facts: never quote them".
- **When it stays silent:** notes older than 21 days, fewer than 3 videos, or
  an unreadable file. Then the prompt is exactly as before.
- **By hand:** `python -m autoedits.retention` (refresh now and print the
  brief), `python -m autoedits.retention --show` (print only).
- **Off switch:** `retention: {nightly: false}` in config.yaml.
- **Needs:** nothing new. It uses the existing YouTube login and the
  Analytics API that `python -m autoedits.analytics` already uses.

## Comment replies — `autoedits/comments.py` + review app "Comments" tab

- **One-time setup:** `python -m autoedits.comments --auth`. A browser opens;
  sign in with the channel's Google account. This creates
  `token_comments.json` (gitignored). It is a separate login on purpose:
  posting replies needs the `youtube.force-ssl` permission, and adding it to
  the upload login would have broken the nightly uploads until re-authorised.
- **Nightly:** reads new comments (newest 50 threads), skips any the channel
  already answered, marks spam (links, phone numbers, "DM me", crypto) as
  skipped, and drafts up to 10 replies:
  - "RULES" → the fixed reply with the checklist address.
  - Anything else → a 1–2 sentence draft from the Groq model, told to answer
    only from the video's title and description and never guess a price, fine,
    rule or date. A draft with a number that isn't in the comment or the video
    is flagged "Check before posting".
- **Posting:** only from the review app (`streamlit run review_app.py`) →
  Comments tab → edit if needed → **Post reply**. **Skip** hides one for good.
  Nothing is ever posted by the nightly run or the command line.
- **By hand:** `python -m autoedits.comments --fetch` (same as the nightly
  step), `python -m autoedits.comments --list`.
- **Off switch:** `comments: {nightly: false}` in config.yaml;
  `comments: {nightly_drafts: N}` changes the 10.
- **Quota:** reading costs a few units; each posted reply costs 50 of the
  10,000 daily units (an upload costs 1,600).

## Tests

`tests/test_retention.py` (7) and `tests/test_comments.py` (8). Each new test
was checked by breaking the code it guards and confirming exactly one test
failed. Full suite on 23 Dec: 220 pass; the 4 failures in
`tests/test_retrieval.py` are older and unrelated (price rows from September
that expired, e.g. Defender, Tucson, Jetour T1/G700).

## Hook score and title checks — `autoedits/hooks.py` (added 23 Dec 2026)

Borrowed from youtube-agent-skill's hook score and title lint. Five checks on
each draft's hook, 20 points each: car or number in the first 3 spoken words;
a price, fine or gap in the hook; a question or contrast; short (spoken line
14 words max, on-screen 8); no throat-clearing opener ("you're wondering",
"find out", "ever wondered"). Title checks: under 70 characters, a car or
number in the first 40 (what a phone shows), no hype words, no shouting, and
the on-screen hook must not just repeat the title.

**Advisory only.** Shown in the review app (an expander on each draft, open
when the hook scores under 60 or the title has a note) and in the nightly log.
It never blocks or rewrites a draft: against the 9 pipeline Shorts with 30+
views and Analytics data, the score showed no relationship with how much was
watched, so it hasn't earned a gate yet. Re-check it once the retention notes
cover more videos. Try one by hand:
`python -m autoedits.hooks "Title" "*On-screen hook*" "Spoken first line"`.
Tests: `tests/test_hooks.py` (6).
