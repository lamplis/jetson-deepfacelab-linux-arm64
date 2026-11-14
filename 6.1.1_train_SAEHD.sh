#!/usr/bin/env bash
source env.sh

# Stop a previous SAEHD only. dfl_stop_previous_trainer also signals XSeg.
stop_previous_saehd() {
    local pid cmd ppid parent_cmd
    for pid in $(pgrep -f "[m]ain.py train" || true); do
        cmd=$(ps -o cmd= -p "$pid" 2>/dev/null || true)
        case "$cmd" in
            *"--model SAEHD"*) ;;
            *) continue ;;
        esac
        ppid=$(ps -o ppid= -p "$pid" 2>/dev/null | tr -d ' ')
        parent_cmd=$(ps -o cmd= -p "$ppid" 2>/dev/null || true)
        ps -o pid,ppid,sid,cmd -p "$pid" -p "$ppid" || true
        case "$cmd$parent_cmd" in
            *"--model XSeg"*)
                echo "Not stopping $pid: its command or its parent is an XSeg trainer."
                continue
                ;;
        esac
        echo "Stopping the previous SAEHD trainer $pid."
        kill -TERM "$pid" 2>/dev/null || true
    done
    local i
    for i in 1 2 3 4 5 6 7 8 9 10; do
        if ! pgrep -af "[m]ain.py train" | grep -q -- "--model SAEHD"; then
            return 0
        fi
        sleep 0.5
    done
    echo "A previous SAEHD trainer is still running. Nothing started."
    exit 1
}

stop_previous_saehd

export DFL_WORKERS=2
export DFL_PREVIEW_TITLE="SAEHD preview"

$DFL_PYTHON "$DFL_SRC/main.py" train \
    --training-data-src-dir "$DFL_WORKSPACE/data_src/aligned" \
    --training-data-dst-dir "$DFL_WORKSPACE/data_dst/aligned" \
    --pretraining-data-dir "$DFL_SRC/pretrain_CelebA" \
    --model-dir "$DFL_WORKSPACE/model" \
    --model SAEHD \
    --silent-start
