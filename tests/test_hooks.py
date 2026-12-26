"""Hook score and title checks (advisory).

    python tests/test_hooks.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from autoedits import hooks as H          # noqa: E402

CARS = ("hilux", "rav4", "x-terra", "k3", "fj", "tekton", "duster", "toyota")


def names(text: str) -> bool:
    t = text.lower()
    return any(c in t for c in CARS)


def _spec(screen, spoken, title="Title"):
    return {"title": title, "scenes": [{"type": "hook", "text": screen, "narration": spoken}]}


def score(screen, spoken):
    return H.hook_score(_spec(screen, spoken), names_car=names)


def test_a_hook_that_names_the_car_and_the_gap_scores_full():
    s, checks = score("*RAV4 or X-Terra*? 1,000 apart.",
                      "The RAV4 and the X-Terra start just 1,000 dirhams apart.")
    assert s == 100, checks


def test_throat_clearing_openers_lose_points():
    for spoken in ("You wonder if the FJ's price matches its capabilities.",
                   "You're weighing the Kia K3 against the Hyundai Elantra on price.",
                   "Ever wondered why your Salik bill spikes at rush hour?",
                   "Find out the actual fees involved.",
                   "Many new drivers wonder if the 1 Series fits a tight budget."):
        _, checks = score("*Hook*?", spoken)
        assert not checks[4][0], f"not caught: {spoken}"
    _, checks = score("*Hilux 2027* petrol or diesel?",
                      "Toyota's new Hilux comes as a petrol or a diesel.")
    assert checks[4][0], "a direct opener was marked as throat-clearing"


def test_names_it_fast_reads_only_the_first_three_words():
    _, late = score("x", "It is often said the Tekton costs more")
    assert not late[0][0]
    _, early = score("x", "Tekton costs about 7,000 more")
    assert early[0][0]
    _, number = score("x", "71,900 dirhams buys the Tekton")
    assert number[0][0]


def test_long_hooks_fail_the_length_check():
    _, checks = score("one two three four five six seven eight nine",
                      "short")
    assert not checks[3][0]
    _, checks = score("short", " ".join(["word"] * 15))
    assert not checks[3][0]


def test_title_checks():
    p = H.title_problems("Here is everything you need to know about the brand new Toyota Hilux "
                         "in the UAE this year", names_car=names)
    assert any("characters;" in x for x in p), p                 # over 70
    assert any("phone shows" in x for x in p), p                 # car not in first 40
    assert any("Hype" in x for x in H.title_problems("INSANE Tekton deal", names_car=names))
    assert any("repeats the title" in x for x in
               H.title_problems("Tekton or Duster price", "*Tekton or Duster*?", names_car=names))
    assert H.title_problems("Nissan Tekton vs Renault Duster price in UAE",
                            "*7,000 apart*?", names_car=names) == []


def test_report_never_raises_on_odd_specs():
    assert "hook 0/100" in H.report({"title": "", "scenes": []})


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("ok", name)
