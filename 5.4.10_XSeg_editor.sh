#!/usr/bin/env bash
# Open the XSeg editor on one folder. The folder is the first argument.
#   ./5.4.10_XSeg_editor.sh data_xseg/review
#   ./0.sh 5.4.10 data_xseg/review
source env.sh

if [[ $# -ne 1 ]]; then
  echo "usage: $(basename "$0") <folder>" >&2
  exit 2
fi

folder="$1"
if [[ "$folder" != /* ]]; then
  if [[ -d "$folder" ]]; then
    folder="$(cd "$folder" && pwd)"
  elif [[ -d "$DFL_WORKSPACE/$folder" ]]; then
    folder="$DFL_WORKSPACE/$folder"
  fi
fi

if [[ ! -d "$folder" ]]; then
  echo "$1 not found." >&2
  exit 1
fi

count=$(find "$folder" -maxdepth 1 -name '*.jpg' | wc -l)
if [[ "$count" -eq 0 ]]; then
  echo "$folder has no JPEG files." >&2
  exit 1
fi

echo "XSeg editor on $folder ($count files)"
"$DFL_PYTHON" "$DFL_SRC/main.py" xseg editor \
  --input-dir "$folder"
