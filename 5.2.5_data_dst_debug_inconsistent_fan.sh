#!/usr/bin/env bash
source env.sh

# aligned_review is the queue. Every JPEG there is a face to fix.
code=0
"$DFL_PYTHON" "$DFL_ROOT/scripts/debug_inconsistent_fan.py" queue dst || code=$?
if [[ "$code" -ne 0 ]]; then
  exit "$code"
fi

frames="$DFL_WORKSPACE/data_dst/aligned_fan_inconsistent/frames.txt"
frame_dir="$DFL_WORKSPACE/data_dst/aligned_fan_frames"
manual_dir="$DFL_WORKSPACE/data_dst/aligned_fan_manual"
reviewed_dir="$DFL_WORKSPACE/data_dst/aligned_reviewed_ok"
src_dir="$DFL_WORKSPACE/data_dst"

if [[ ! -f "$frames" ]]; then
  echo "$frames not found." >&2
  exit 1
fi

rm -rf "$frame_dir"
mkdir -p "$frame_dir"
while IFS= read -r stem || [[ -n "$stem" ]]; do
  [[ -z "$stem" || "$stem" == \#* ]] && continue
  linked=0
  for ext in png jpg jpeg; do
    if [[ -f "$src_dir/${stem}.${ext}" ]]; then
      ln -s "$src_dir/${stem}.${ext}" "$frame_dir/${stem}.${ext}"
      linked=1
      break
    fi
  done
  if [[ "$linked" -eq 0 ]]; then
    echo "no source frame for ${stem}" >&2
  fi
done < "$frames"

# The extractor deletes JPEGs already in its output folder. This folder is
# only the current manual pass, and it is not data_dst/aligned.
mkdir -p "$manual_dir"
find "$manual_dir" -maxdepth 1 -type f -name '*.jpg' -delete

# Enter keeps the locked face. Space skips it. Nothing is written to aligned.
"$DFL_PYTHON" "$DFL_SRC/main.py" extract \
  --input-dir "$frame_dir" \
  --output-dir "$manual_dir" \
  --detector manual \
  --face-type whole_face \
  --max-faces-from-image 0 \
  --image-size 1024 \
  --jpeg-quality 90 \
  --force-gpu-idxs 0 \
  --manual-window-size 1368 \
  --output-debug
extract_code=$?

requeue_skipped() {
  "$DFL_PYTHON" "$DFL_ROOT/scripts/debug_inconsistent_fan.py" requeue dst || true
}

shopt -s nullglob
manual_jpgs=( "$manual_dir"/*.jpg )
if [[ "$extract_code" -ne 0 || ${#manual_jpgs[@]} -eq 0 ]]; then
  echo "No confirmed face was written." >&2
  requeue_skipped
  exit 2
fi

"$DFL_PYTHON" "$DFL_ROOT/scripts/debug_inconsistent_fan.py" segments "$manual_dir" || exit $?

"$DFL_PYTHON" "$DFL_SRC/main.py" xseg editor \
  --input-dir "$manual_dir"
editor_code=$?

mkdir -p "$reviewed_dir"
for jpg in "$manual_dir"/*.jpg; do
  base="$(basename "$jpg")"
  if [[ -e "$reviewed_dir/$base" ]]; then
    echo "$base already in aligned_reviewed_ok, left in aligned_fan_manual" >&2
    continue
  fi
  mv "$jpg" "$reviewed_dir/$base"
done
echo "moved confirmed faces to $reviewed_dir"
requeue_skipped
exit "$editor_code"
