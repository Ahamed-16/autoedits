"""Word-by-word captions for Shorts.

Kokoro gives no word timestamps here (and Whisper can't be downloaded), so
timings are estimated from the voice audio itself:
  1. find the pauses in the line's audio (quiet runs of 90 ms or more),
  2. pin the words that end in punctuation to the longest pauses, in order,
  3. share the time between pins across words by syllable count.
The result is usually within about 0.1 s, which is fine for 1-3 word chunks.
"""
import math, re, subprocess
from array import array
from PIL import Image, ImageDraw, ImageFont

PUNCT = re.compile(r"[,.;:?!]$")

def syllables(w):
    w = re.sub(r"[^a-z]", "", w.lower())
    if not w:
        return 2 if re.search(r"\d", w) else 1
    n = len(re.findall(r"[aeiouy]+", w))
    if w.endswith("e") and not w.endswith(("le", "ee")) and n > 1:
        n -= 1
    return max(1, n)

def _levels(wav):
    """Loudness every 10 ms. ffmpeg decodes any wav (int or float) to 16 kHz mono."""
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-ac", "1", "-ar", "16000",
                          "-f", "s16le", "-"], capture_output=True, check=True).stdout
    a = array("h"); a.frombytes(raw[: len(raw) // 2 * 2])
    hop = 160
    return [math.sqrt(sum(x * x for x in a[i:i + hop]) / hop) for i in range(0, len(a) - hop, hop)]


def word_times(wav, text):
    rms = _levels(wav)
    peak = max(rms) or 1.0
    quiet = [v < 0.06 * peak for v in rms]
    # pauses inside the line, as (start s, end s, length s)
    pauses, i = [], 0
    while i < len(quiet):
        if quiet[i]:
            j = i
            while j < len(quiet) and quiet[j]:
                j += 1
            if i > 5 and j < len(quiet) - 5 and (j - i) >= 9:
                pauses.append((i * 0.01, j * 0.01, (j - i) * 0.01))
            i = j
        else:
            i += 1
    voiced = [k for k, q in enumerate(quiet) if not q] or [0, len(quiet) - 1]
    speech0, speech1 = voiced[0] * 0.01, (voiced[-1] + 1) * 0.01
    words = text.split()
    w = [syllables(x) for x in words]
    breaks = [k for k, x in enumerate(words[:-1]) if PUNCT.search(x)]
    picked = sorted(sorted(pauses, key=lambda p: -p[2])[:len(breaks)])
    anchors = list(zip(breaks, picked)) if len(picked) == len(breaks) else []
    # segments: (first word, last word, t0, t1)
    segs, first, t0 = [], 0, speech0
    for k, (p0, p1, _) in anchors:
        segs.append((first, k, t0, p0)); first, t0 = k + 1, p1
    segs.append((first, len(words) - 1, t0, speech1))
    out = []
    for f, l, s0, s1 in segs:
        tot = sum(w[f:l + 1]) or 1
        t = s0
        for k in range(f, l + 1):
            d = (s1 - s0) * w[k] / tot
            out.append((words[k], t, t + d)); t += d
    return out

def chunks(timed, show=None, size=3):
    """Group words into chunks of up to `size`, breaking after punctuation."""
    if show and len(show) == len(timed):
        timed = [(s, a, b) for s, (_, a, b) in zip(show, timed)]
        merged = []
        for s, a, b in timed:  # a "+" token joins the spoken word to the one before
            if s == "+" and merged:
                merged[-1] = (merged[-1][0], merged[-1][1], b)
            else:
                merged.append((s, a, b))
        timed = merged
    out, cur = [], []
    for item in timed:
        cur.append(item)
        if len(cur) == size or PUNCT.search(item[0]):
            out.append(cur); cur = []
    if cur:
        out.append(cur)
    return out

def clean(word):
    return re.sub(r"[,.;:!]+$", "", word).upper()

class Renderer:
    def __init__(self, W, H, font_path, y, accent):
        self.W, self.H, self.fp, self.y, self.accent = W, H, font_path, y, accent
        self.cache = {}

    def layer(self, chunk, hi):
        key = (tuple(c[0] for c in chunk), hi)
        if key in self.cache:
            return self.cache[key]
        im = Image.new("RGBA", (self.W, self.H)); d = ImageDraw.Draw(im)
        words = [clean(c[0]) for c in chunk]
        size = 86
        while size > 48:
            f = ImageFont.truetype(self.fp, size)
            space = d.textlength(" ", font=f)
            total = sum(d.textlength(x, font=f) for x in words) + space * (len(words) - 1)
            if total <= 960:
                break
            size -= 4
        x = (self.W - total) / 2
        for k, s in enumerate(words):
            fill = self.accent if k == hi else (255, 255, 255)
            d.text((x + 3, self.y + 5), s, font=f, fill=(0, 0, 0, 170), stroke_width=7, stroke_fill=(0, 0, 0, 170))
            d.text((x, self.y), s, font=f, fill=fill + (255,), stroke_width=7, stroke_fill=(10, 10, 10, 240))
            x += d.textlength(s, font=f) + space
        self.cache[key] = im
        return im

def active(line_chunks, starts, tt, hold=0.25):
    """The chunk layer args for global time tt, or None."""
    for li, (st, chs) in enumerate(zip(starts, line_chunks)):
        for chunk in chs:
            c0, c1 = st + chunk[0][1], st + chunk[-1][2] + hold
            if c0 <= tt < c1:
                hi = max(k for k, c in enumerate(chunk) if st + c[1] <= tt)
                return li, chunk, hi
    return None
