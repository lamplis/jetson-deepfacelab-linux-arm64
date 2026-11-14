#!/usr/bin/env bash
source env.sh

"$DFL_PYTHON" "$DFL_ROOT/scripts/fix_failed_faces.py" \
    "$DFL_WORKSPACE/data_dst/aligned_failed" \
    "$DFL_WORKSPACE/data_dst/aligned_failed_fixed" \
    --source-dir "$DFL_WORKSPACE/data_dst" \
    --source-dir "$DFL_WORKSPACE/data_dst_p" \
    "$@"
