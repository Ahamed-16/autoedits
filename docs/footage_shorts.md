# Real-footage Shorts

Added 15 Dec 2026. `autoedits/footage_shorts.py` builds a Short from your own
filmed footage, a voiceover and captions, and puts it in the review queue as a
draft, like any other video. Approve it in the review app and the normal upload
step publishes it.

## Why

| Kind | Views each | Stayed to watch |
|---|---|---|
| Price-card Shorts (nightly run) | about 100 | — |
| Real-footage Shorts (Expo, allocation, homologation) | about 1,000 | 26–38.5% |

## What stays with you

- **The script and the facts.** You (or Claude in chat) write the spec, with a
  source for every claim. A spec with no sources is refused.
- **Approval.** Nothing is published without the review app.

## What it does for you

- Finds the clips of each car you name in `data/footage_index.json`
  (165 clips, 93 cars from the Grand 12 and 4x4 Expo long videos).
- Uses only sources marked `"blurred": true` (finished videos that already went
  through the plate and face blur). It never touches raw footage.
- Voices each line (your Chatterbox voice by default, `--voice kokoro` for the
  quick George voice), changes the picture about every 2.5 s, puts the caption
  at the top and the car's name at the bottom, and adds the end card.
- Refuses anything over 34 s and warns over 28 s (the 15 Dec check: viewers drop
  at 4–8 s and fewer finish long Shorts).
- Writes the description with the sources and the follow line, and lists every
  claim, source and car name in the review app, so you check them before approving.

## Commands

Run from the autoedits folder, inside the virtualenv:

```
python -m autoedits.footage_shorts clips escort          # which clips exist for a car
python -m autoedits.footage_shorts check example-homologation
python -m autoedits.footage_shorts build example-homologation --voice kokoro
python -m autoedits.footage_shorts queue                 # build every spec with "ready": true
python -m pytest tests/test_footage_shorts.py
```

A spec lives at `work/<slug>/footage.json`. `work/example-homologation/footage.json`
is a complete example (it is marked `"ready": false`, so the queue skips it).

## Nightly

Off by default. To let the nightly run build one ready spec each night, add this
to config.yaml:

```yaml
footage_shorts:
  nightly: 1
```

## Adding new footage

Only add a source after it has been blurred (finish the long video first). Then
add it to `sources` in `data/footage_index.json` with `"blurred": true`, and add
its clips (car, start and end seconds). The tests check that no two clips
overlap and that every source is marked blurred.

## Word-by-word captions

Every footage Short now shows the voiceover as subtitles, 1–3 words at a time,
with the word being spoken in orange. They sit just above the car name. Turn
them off for one Short with `"word_captions": false` in its spec.

Word timings are worked out from the voice audio (pauses pin the punctuation,
syllables share out the rest), so no extra download is needed. To show digits
instead of spoken numbers, give a line a `"show"` with the same number of words
as `"say"`; a `+` joins a spoken word to the one before:

```json
{"say": "Three dates in twenty twenty-seven change UAE driving.",
 "show": "Three dates in 2027 + change UAE driving."}
```

Captions and car names also have a dark outline now, so they stay readable over
bright sky or pale paint.

## Writing the script

- Every sentence adds something new or moves the story on. Never say the same
  fact twice in different words.
- Simple words anyone can follow, said the way you'd say them to a friend.
- Each line leads into the next; cut filler and long explanations.
- Keep every important fact and its meaning, just say it more clearly.
