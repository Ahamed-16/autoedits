# Auto Edits

A Python pipeline behind [The Auto Edits](https://www.youtube.com/@TheAutoEdits), a UAE car channel. It turns a checked set of UAE car prices and traffic rules into short videos: topic, script, voiceover, render, upload.

A person approves every video before it ships.

## How it works

1. **Topic.** A queue built from search demand and an evergreen list.
2. **Script.** A writer model (Groq by default; Ollama and Anthropic are options, set in `config.yaml`) is given only rows from the data files. Checks reject scripts that state a number or a law it was not given.
3. **Voice.** Chatterbox clones the creator's own voice and is the engine in the default config. Kokoro is free and fast on a CPU, so it is used for timing tests. Piper is also supported.
4. **Render.** Frames drawn with Pillow and piped into ffmpeg.
5. **Review.** A Streamlit app: read the script, check each claim against its source, approve, then upload to YouTube. Approved videos are also posted to Instagram.

## Facts come from sources

Every price and rule row records where it came from and when it was checked. A claim about what the law requires has to come from an official source, not a news article or a car blog. The test suite covers the data checks and the script checks.

## What it makes

Typographic motion graphics rendered frame by frame from Python, plus Shorts built from your own photos and footage. No stock footage and no third-party clips. Six scene types: hook, stat, comparison bars, bullets, verdict, closing question.

Rendering a 25-second video takes about 15 seconds on a modern CPU, and 40–60 seconds on the low-power desktop it runs on (a Lenovo M710t). Rendering is not the bottleneck.

## Setup

**→ [SETUP.md](SETUP.md)** — voice options, config.yaml line by line,
API keys, YouTube OAuth.
**→ [TROUBLESHOOTING.md](TROUBLESHOOTING.md)** — every error hit during setup
and its actual fix. Check here first; most of these errors point nowhere near
their real cause.

The short version:

```bash
bash install.sh                    # installs everything, then checks itself
python -m autoedits.doctor         # re-run any time; tells you what's missing
```

The writer needs either a free [Groq](https://groq.com) API key in `.env`, or a local Ollama model, so no paid service is required to start. Voice runs locally.

The **writer** (Groq, Ollama or Anthropic — turns a topic into a script) and the
**voice** (Chatterbox, Kokoro or Piper — turns the script into speech) are
entirely separate systems. Ollama does not do text-to-speech.

## Daily use

```bash
source .venv/bin/activate               # first, always

python -m autoedits.photo_short --all --draft   # shorts from your own photos

streamlit run review_app.py             # daily:  approve, then Upload
python -m autoedits.publish             # daily:  ship what you approved
python -m autoedits.publish --check     # weekly: is the YouTube token alive?
python -m autoedits.publish --metrics   # weekly: pull views/likes back in
python -m autoedits.analytics           # weekly: retention + traffic sources
python -m autoedits.retention --show    # what the viewer-retention brief says
python -m autoedits.comments --list     # comment replies waiting for review
python -m autoedits.audit               # rarely:  list the whole back catalogue
python -m autoedits.topics              # weekly: refresh the topic queue
python -m autoedits.topics --evergreen  # after editing evergreen_topics.txt
python -m autoedits.pipeline            # nightly (cron does this): build drafts
```

Diagnostics, all of which skip the slow parts:

```bash
python -m autoedits.doctor              # is everything installed?
python -m autoedits.topics --probe      # is the search endpoint alive?
python -m autoedits.script "a topic"    # generate a script, render nothing
python -m autoedits.cars                # data health + conflicts
python -m autoedits.cars "a topic"      # what the writer will see
python -m autoedits.hooks "Title" "*On-screen hook*" "Spoken line"   # hook and title checks
python -m autoedits.pipeline --rebuild <slug>   # re-render, reuse the voice
python -m pytest -q                     # the test suite
```

Cron it:

```cron
0  3 * * *  cd ~/autoedits && .venv/bin/python -m autoedits.pipeline >> cron.log 2>&1
0  4 * * 1  cd ~/autoedits && .venv/bin/python -m autoedits.topics   >> cron.log 2>&1
```

Uploading is deliberately **not** in cron. The machine builds; a person decides what
ships.

## Shorts from your own photographs

The data shorts are typography on black. That is claim-proof and cheap, but it
gives a viewer very little to look at. `photo_short.py` fixes that with the one
asset no automation can produce: pictures you took.

    python -m autoedits.photo_short --all --draft

Each file in `data/meets/` is a plain-text manifest — a title, a closing
question, then one photo or clip per line with an optional caption. The build
renders a vertical Short and drops it into the same review queue as everything
else, so it ships through the same Approve → Upload path.

A line ending `@1.2+3.0` takes three seconds of video starting at 1.2s. Mixing
one or two clips into a set of stills is worth doing: motion is what stops a
thumb.

Two rules. Caption only cars you can actually name — a wrong model costs more
than a silent frame. And leave most frames uncaptioned, or it reads as a
slideshow rather than an edit. There is no music; add it in Studio from the
Audio Library with attribution set to "not required".

## How topics are chosen

`topics.py` queries YouTube's own autocomplete — the literal phrases people
type — and alphabet-expands each seed to pull hundreds of suggestions out of an
endpoint that returns ten at a time. Phrases are scored by suggestion rank
(demand) against how many top results already target them exactly
(competition).

YouTube search is the largest source of views for the channel, so titles are phrased like a question a
person types. That is the pattern this module industrialises.

### Evergreen first

Autocomplete has one blind spot: it reports what is being searched *now*. That
is how the queue filled with fuel prices and model-year pricing — real demand,
but demand whose answers expire. A video built on September's diesel price is
wrong in October, and re-shooting it is time that is better spent elsewhere.

So the queue has a second source. `data/evergreen_topics.txt` is a hand-written
list of questions about UAE law and regulation — insurance excess caps, black
points, the Central Bank's car-loan limits — loaded at a score above anything
harvested:

    python -m autoedits.topics --evergreen

Those answers have been true for years and will be true next year. The file is
in priority order, so **reordering it reorders the channel**. `python -m
autoedits.topics` loads it first and then harvests, which is the intended
balance: a durable spine, with trending phrasing layered on top.

## The numbers problem

The single way this pipeline fails badly is by confidently publishing a price
that is wrong. Three defences:

1. The data files in `data/` are curated by hand. Anything in them is fed to
   the writer as verified fact, so it reaches for that data before its own
   memory.
2. Every stat and comparison must carry a `source`. With
   `pipeline.require_sources: true`, a script that can't source its numbers is
   discarded rather than published.
3. The review app lists each claim and its source next to the video. **This is
   what the human check is for.** A wrong dirham figure on a buying-advice
   channel costs trust that is hard to rebuild.

### Data files and their shelf lives

| File | Holds | Expires |
|---|---|---|
| `data/cars.csv` | UAE new-car prices by brand and model | 90 days |
| `data/cars_parked.csv` | rows held back from the writer: not on the brand's official UAE site, or sources that disagree | never loaded |
| `data/bikes.csv` | UAE motorcycle prices | 90 days |
| `data/bike_rules.csv` | motorcycle licence, fees, helmets, offences | per row |
| `data/insurance.csv` | the regulated premium tariff bands | 90 days |
| `data/ownership.csv` | registration, Salik, fuel | per row — fuel is 31 days |
| `data/rules.csv` | the law and the regulations | 730 days |
| `data/heat.csv` | what 50-degree summers do to a car | 730 days |
| `data/sources.csv` | which sources count as official, and for what | — |

A row can set its own `stale_days`; the default is 90. The pipeline stops using a figure before it becomes a lie rather than after.

`rules.csv` is the one that pays rent. "Your insurer may not charge more than
AED 1,000 excess on a car worth AED 200,000" comes from a 2016 regulation and
is still true; a price is true until the next model year. Treat the expiry dates
as the safety net, not the content plan.

`cars_parked.csv` is not read by anything that writes a script. A row lands there when the brand's own UAE site no longer lists the model, or when the sources for its price disagree. Move a row back once the brand site confirms it.

`heat.csv` is the same idea aimed at the one thing about driving here that no
global car channel has any reason to explain: tyre limits, what 70 degrees
inside a parked car does to a battery, the tint limit and the fine for
exceeding it. The climate is not going to change, so neither is any of it.

Figures in `rules.csv` are not all money, so every row names its unit, and the
writer must set `stat_unit` / `compare_unit` to match. "4" black points drawn
as "AED 4" is a false statement on screen, not a formatting slip.

### Sources for legal claims

`data/sources.csv` ranks sources in tiers. A claim about what the law requires
must come from a primary source (the legislation itself) or an official one (the
body that administers it). Press is fine for saying *that* a rule changed, never
for what it says. `python -m autoedits.pricecheck` checks prices against the
brands' own UAE sites.

## Feedback loops

- **Retention.** `retention.py` reads the channel's own viewer-retention curves once a week and gives the script writer a short pacing brief. It treats the numbers as pacing hints, never as facts to state.
- **Hook and title checks.** `hooks.py` scores each hook on five checks and each title on a few more. They are advisory: a low score is shown in the review app, and nothing is blocked.
- **Comments.** `comments.py` drafts replies to YouTube comments. A reply is posted only when you click "Post reply" in the review app.

## Running cost

| Setup | Monthly |
|---|---|
| Groq writer (free tier) + Chatterbox or Kokoro voice | **$0** |
| Ollama writer + Chatterbox or Kokoro voice | **$0** |
| Anthropic writer + Kokoro voice | ~$3 |
| Anthropic writer + ElevenLabs voice | ~$8 |

Kokoro is free, Apache-2.0 and comfortably real-time on a CPU, so there is
no good reason to pay for voice. Chatterbox (MIT) clones your own voice for
free if you'd rather narrate as yourself — slow on a GPU-less box, irrelevant
for a 3am cron.

The one place money could buy something real is the writer. A small local
model hedges instead of taking a position, and the verdict scene is what earns
comments.

## What this does not fix

Automation cannot manufacture a reason to care. What it buys is the ability
to test twenty real opinions a month instead of three — and the feedback loop
to tell which ones landed.

That loop is the Performance tab. Once ~20 videos are through, sort by like
rate, read the best three hooks, and write the next batch like those.

Also worth knowing: YouTube's inauthentic-content policy targets mass-produced
repetitive uploads for demonetisation. A few sourced, opinionated videos is a
different object from hundreds of rewritten headlines — but the line is
enforced on what the output looks like, not on intentions. Keep the volume
low and the sourcing real.

## Layout

```
autoedits/
├── pipeline.py       nightly orchestration; only ever produces drafts
├── topics.py         autocomplete demand mining
├── script.py         the writing prompt and JSON→scene conversion
├── voice.py          per-line TTS; durations drive scene timing
├── wordcaps.py       word-by-word captions for Shorts
├── render.py         scene classes + the frame pipe into ffmpeg
├── theme.py          colours, fonts, safe areas — rebrand everything here
├── photo_short.py    Shorts from your own photos and clips
├── footage_shorts.py Shorts from your own filmed footage
├── cars.py           the curated data and the guards around it
├── sources.py        which sources may back which claims
├── pricecheck.py     check prices against the brands' own UAE sites
├── hooks.py          advisory hook and title checks
├── retention.py      viewer-retention brief for the writer
├── comments.py       comment replies, drafted for review
├── publish.py        YouTube upload + stats readback
├── instagram.py      Instagram Reels posting + stats
├── analytics.py      YouTube Analytics into the repo
├── reconcile.py      why Studio and the review app disagree on views
├── audit.py          back-catalogue audit
├── embed.py          semantic similarity for topics and facts
├── doctor.py         pre-flight check
├── config.py         config.yaml + .env
└── db.py             SQLite: topics, drafts, published, metrics
review_app.py         the human check
config.yaml           seeds, models, knobs
data/                 the curated figures (see above)
tests/                the test suite
```

Scene durations come from the length of each narration clip, so visuals always
change on the sentence rather than drifting out of sync.

## Licence

MIT. See [LICENSE](LICENSE). The price and rule files are a snapshot taken on the dates shown in each row. Check the official source before relying on any figure.
