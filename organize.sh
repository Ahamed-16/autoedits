#!/usr/bin/env bash
# Tidy the autoedits folder without breaking anything.
#
#   bash organize.sh            show what would move (changes nothing)
#   bash organize.sh --apply    move it, and write organize_undo.sh
#
# Nothing is deleted. Moves never overwrite (mv -n). Every move is logged to
# organize_undo.sh, which puts everything back exactly where it was.
#
# Deliberately NOT touched, because something reads them by path:
#   autoedits/ tests/ assets/      code, tests, fonts and brand images
#   docs/                          the hosted index/privacy pages for the Meta app
#   data/*.csv, *.txt, *.db, *.npz, my_voice.wav, meets/
#                                  read by cars.py, topics.py, voice.py and others
#   work/<topic-slug>/             the database points at these (drafts #159-#164 too)
#   work/jan_meet, motor_show, porsche_meet, road_spots, zayed_museum, flat12
#                                  published videos the database points at
#   work/cron.log, work/pricecheck_*  the nightly job and price checker write here
#   .env, token.json, client_secret.json, ig_token.json, config.yaml

set -u
cd "$(dirname "$0")" || exit 1
[ -d autoedits ] && [ -f config.yaml ] || { echo "Run this from the autoedits folder."; exit 1; }

APPLY=0; [ "${1:-}" = "--apply" ] && APPLY=1
UNDO=organize_undo.sh
moved=0; skipped=0

if [ $APPLY = 1 ]; then
  { echo '#!/usr/bin/env bash'; echo '# Puts back everything organize.sh moved. Run from the autoedits folder.';
    echo 'set -u; cd "$(dirname "$0")" || exit 1'; } > "$UNDO.new"
fi

mv_one() {   # mv_one SRC DEST_DIR
  local src="$1" dest="$2"
  [ -e "$src" ] || return 0
  local target="$dest/$(basename "$src")"
  if [ -e "$target" ]; then echo "  skip (already there): $target"; skipped=$((skipped+1)); return 0; fi
  if [ $APPLY = 1 ]; then
    mkdir -p "$dest" && mv -n -- "$src" "$dest/" && {
      printf 'mkdir -p %q && mv -n -- %q %q\n' "$(dirname "$src")" "$target" "$(dirname "$src")/" >> "$UNDO.new"
      echo "  moved  $src  ->  $dest/"; moved=$((moved+1)); }
  else
    echo "  would move  $src  ->  $dest/"; moved=$((moved+1))
  fi
}

echo "== Grand 12 footage (about 10 GB) out of data/ =="
G=footage/grand12_2025-02-02
for f in data/20250202_164433.mp4 data/20250202_170914.mp4 data/20250202_172436.mp4; do mv_one "$f" "$G/original"; done
[ -d data/grand12_small ] && mv_one data/grand12_small "$G"
[ -d data/grand12_raw ]   && mv_one data/grand12_raw   "$G"

echo "== Finished Shorts you made by hand =="
for d in grand12_jdm grand12_euro xm_vs_yu7 khorfakkan_fuel; do mv_one "work/$d" shorts; done

echo "== Reference material out of data/ =="
for f in data/*.pdf; do mv_one "$f" reference/pdfs; done
for f in data/Screenshot*.png; do mv_one "$f" reference/screenshots; done
mv_one "data/Nine Stages.txt"             reference/notes
mv_one "data/The Auto Edits Runbook.txt"  reference/notes
mv_one data/auto-edits-pipeline-guards.md reference/notes

echo "== Old scraps to archive/ =="
mv_one "Claude outputs"         archive/early_2026-09
mv_one work/compare-groq.json   archive/work_scraps
mv_one work/compare-ollama.json archive/work_scraps
mv_one work/voice_test.mp3      archive/work_scraps
mv_one work/voice-test          archive/work_scraps
mv_one work/dubai_car_meet.mp4  archive/work_scraps
mv_one work/dubai_car_meet.jpg  archive/work_scraps

echo "== .gitignore =="
[ $APPLY = 1 ] && [ ! -e .gitignore.before_organize ] && cp .gitignore .gitignore.before_organize
for line in footage/ shorts/ reference/ archive/ organize_undo.sh .gitignore.before_organize; do
  if ! grep -qxF "$line" .gitignore; then
    if [ $APPLY = 1 ]; then
      grep -qxF '# --------------------------------------------- organised folders (14 Nov) --' .gitignore \
        || printf '\n# --------------------------------------------- organised folders (14 Nov) --\n' >> .gitignore
      echo "$line" >> .gitignore; echo "  added $line"
    else echo "  would add $line"; fi
  fi
done

if [ $APPLY = 1 ]; then
  { echo '[ -f .gitignore.before_organize ] && mv .gitignore.before_organize .gitignore';
    echo 'find footage shorts reference archive -depth -type d -empty -exec rmdir {} \; 2>/dev/null';
    echo 'echo "Everything is back where it was."'; } >> "$UNDO.new"
  mv "$UNDO.new" "$UNDO"; chmod +x "$UNDO"
  echo; echo "Done: $moved moved, $skipped skipped. To put everything back: bash $UNDO"
else
  echo; echo "Dry run: $moved would move, $skipped already in place. Nothing changed."
  echo "Run again with --apply to do it."
fi
