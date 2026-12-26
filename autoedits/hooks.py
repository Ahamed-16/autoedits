"""
Hook score and title checks, the idea borrowed from youtube-agent-skill's
hookscore.py and title lint (github.com/Jakeschincariol/youtube-agent-skill),
rebuilt around what this channel's own Shorts show.

    python -m autoedits.hooks "Title" "*On-screen hook*" "Spoken first line"

Five checks on the hook, 20 points each:

  1. Names it fast    a car or a number in the first 3 spoken words
  2. Has a stake      a price, fine, gap or other figure in the hook
  3. Opens a loop     a question or a contrast the video then answers
  4. Short            spoken line <= 14 words, on-screen text <= 8 words
  5. No throat-clear  doesn't open with "you're wondering", "find out", ...

ADVISORY ONLY. On 23 Dec 2026 the score was compared with the 9 pipeline
Shorts that had 30+ views and Analytics data (data/analytics.csv, 19 Nov):
no relationship showed, in either direction. Nine videos is too few to
trust, so the score is shown in the review app and the nightly log and
never blocks or rewrites a draft. Re-check it against the retention notes
once a few more weeks of videos have data, and only then consider weights
or a gate.

Title checks, same idea: what a phone shows, and whether the title and the
on-screen hook say different things (they appear together, so repeating one
in the other wastes the second line).
"""

from __future__ import annotations

import re
import sys

# Openers that spend the first second saying nothing. Only matched at the
# very start of the spoken hook.
THROAT_CLEARING = re.compile(
    r"^\s*(?:"
    r"you(?:'|’)?re\s+(?:wondering|weighing|looking|hunting|thinking|curious)|"
    r"you\s+(?:wonder|might\s+wonder|may\s+wonder|might\s+be\s+wondering)|"
    r"(?:have\s+you\s+)?ever\s+wondered|have\s+you\s+ever|"
    r"find\s+out|let(?:'|’)?s\s+(?:find|see|look|talk|break)|"
    r"in\s+this\s+video|today\s+(?:we|i)(?:'|’)?(?:re|ll|\s)|"
    r"decide\s+based|we\s+break\s+down|many\s+(?:new\s+)?(?:drivers|people)\s+wonder|"
    r"so\s*,|okay\s*,|hey\s+guys|welcome"
    r")", re.I)

_CONTRAST = re.compile(r"\?|\b(?:or|vs\.?|versus|but|apart|more than|less than|"
                       r"why|which|still|only|cheaper|instead|than)\b", re.I)
_STAKE = re.compile(r"\d|\b(?:aed|dirhams?|fine[sd]?|points?|per cent|percent|"
                    r"hundred|thousand|million|free|half)\b", re.I)
_WORD = re.compile(r"[\w'’-]+")

PASS_SCORE = 60           # below this, the review app flags the hook

# Shorts feed and phone search results show roughly the first 40 characters
# of a title before it fades or wraps; YouTube allows 100.
TITLE_SEEN = 40
TITLE_MAX = 70
_HYPE = re.compile(r"\b(?:insane|shocking|unbelievable|you won'?t believe|mind[- ]?blowing|"
                   r"crazy|secret|nobody tells you|game[- ]?changer|must[- ]?see)\b", re.I)
_STOP = {"the", "a", "an", "in", "of", "for", "to", "and", "or", "vs", "is", "it",
         "uae", "price", "prices", "2026", "2027", "–", "-"}


def _words(text: str) -> list[str]:
    return _WORD.findall((text or "").replace("*", " "))


def _names_car(text: str) -> bool:
    try:
        from . import cars
        return cars.names_a_car(text)
    except Exception:                                 # noqa: BLE001
        return False


def hook_of(spec: dict) -> tuple[str, str]:
    """(on-screen text, spoken line) of the hook scene."""
    hook = next((s for s in spec.get("scenes") or [] if s.get("type") == "hook"), {})
    return (hook.get("text") or "").strip(), (hook.get("narration") or "").strip()


def hook_checks(screen: str, spoken: str, names_car=_names_car) -> list[tuple[bool, str]]:
    sw, tw = _words(spoken), _words(screen)
    head = " ".join(sw[:3])
    both = f"{screen} {spoken}"
    return [
        (bool(re.search(r"\d", head)) or names_car(head),
         "Names the car or the number in the first 3 spoken words"),
        (bool(_STAKE.search(both)),
         "Puts a price, fine or gap in the hook"),
        (bool(_CONTRAST.search(both)),
         "Opens a question or contrast the video answers"),
        (0 < len(sw) <= 14 and 0 < len(tw) <= 8,
         f"Short: {len(sw)} spoken words (max 14), {len(tw)} on screen (max 8)"),
        (bool(sw) and not THROAT_CLEARING.search(spoken),
         "Starts with the point, not \"you're wondering\" / \"find out\""),
    ]


def hook_score(spec: dict, names_car=_names_car) -> tuple[int, list[tuple[bool, str]]]:
    screen, spoken = hook_of(spec)
    checks = hook_checks(screen, spoken, names_car)
    return 20 * sum(ok for ok, _ in checks), checks


def title_problems(title: str, screen_hook: str = "", names_car=_names_car) -> list[str]:
    t = (title or "").strip()
    out = []
    if len(t) > TITLE_MAX:
        out.append(f"Title is {len(t)} characters; keep it under {TITLE_MAX}.")
    seen = t[:TITLE_SEEN]
    if t and not (re.search(r"\d", seen) or names_car(seen)):
        out.append(f"The first {TITLE_SEEN} characters (what a phone shows) name no car "
                   f"and no number: \"{seen}\".")
    if _HYPE.search(t):
        out.append(f"Hype word \"{_HYPE.search(t).group(0)}\" in the title; "
                   "the channel's titles that worked are plain.")
    caps = [w for w in _words(t) if len(w) > 3 and w.isupper() and not w.isdigit()
            and w not in {"AED", "SUV", "UAE", "GCC", "BYD", "BMW"}]
    if len(caps) > 1:
        out.append(f"Shouting: {', '.join(caps)} in capitals.")
    a = {w.lower() for w in _words(t)} - _STOP
    b = {w.lower() for w in _words(screen_hook)} - _STOP
    if a and b and len(a & b) / len(b) >= 0.8 and len(b) >= 2:
        out.append("The on-screen hook repeats the title; they show together, so "
                   "make the hook say something the title doesn't.")
    return out


def report(spec: dict) -> str:
    """One block for the nightly log."""
    score, checks = hook_score(spec)
    lines = [f"hook {score}/100" + ("" if score >= PASS_SCORE else "  (weak: check it in review)")]
    lines += [f"      - {label}" for ok, label in checks if not ok]
    screen, _ = hook_of(spec)
    lines += [f"    title: {p}" for p in title_problems(spec.get("title", ""), screen)]
    return "\n    ".join(lines)


if __name__ == "__main__":
    title, screen, spoken = (sys.argv[1:] + ["", "", ""])[:3]
    spec = {"title": title, "scenes": [{"type": "hook", "text": screen, "narration": spoken}]}
    print(report(spec))
