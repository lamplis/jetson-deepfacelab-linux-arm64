#!/usr/bin/env bash
source env.sh

# This launcher never signals a running trainer. SAEHD and this XSeg job
# both need the GPU, so a second main.py train is refused.
if pgrep -f "[m]ain.py train" >/dev/null; then
    echo "A trainer is already running (main.py train). Nothing started."
    exit 1
fi

src_count=$(find "$DFL_WORKSPACE/data_xseg/src" -maxdepth 1 -name '*.jpg' | wc -l)
dst_count=$(find "$DFL_WORKSPACE/data_xseg/dst" -maxdepth 1 -name '*.jpg' | wc -l)
if [ "$src_count" -eq 0 ] || [ "$dst_count" -eq 0 ]; then
    echo "data_xseg/src or data_xseg/dst has no JPEG. Nothing started."
    exit 1
fi

mkdir -p "$DFL_WORKSPACE/model_xseg"
if [ ! -f "$DFL_WORKSPACE/model_xseg/XSeg_data.dat" ]; then
    for name in XSeg_256.npy XSeg_256_opt.npy XSeg_data.dat XSeg_default_options.dat XSeg_summary.txt; do
        cp -n "$DFL_WORKSPACE/model/$name" "$DFL_WORKSPACE/model_xseg/$name"
    done
fi

"$DFL_PYTHON" "$DFL_SRC/main.py" train \
    --training-data-src-dir "$DFL_WORKSPACE/data_xseg/src" \
    --training-data-dst-dir "$DFL_WORKSPACE/data_xseg/dst" \
    --model-dir "$DFL_WORKSPACE/model_xseg" \
    --model XSeg \
    --silent-start
