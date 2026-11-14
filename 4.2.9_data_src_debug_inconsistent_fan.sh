#!/usr/bin/env bash
source env.sh

code=0
"$DFL_PYTHON" "$DFL_ROOT/scripts/debug_inconsistent_fan.py" src || code=$?
if [[ "$code" -eq 0 ]]; then
  exec "$DFL_PYTHON" "$DFL_SRC/main.py" xseg editor \
    --input-dir "$DFL_WORKSPACE/data_src/aligned_fan_inconsistent"
fi
exit "$code"
