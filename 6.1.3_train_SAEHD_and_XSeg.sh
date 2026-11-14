#!/usr/bin/env bash
source env.sh

# Starts each missing trainer in its own terminal. This script signals nothing.
running=$(pgrep -af "[m]ain.py train" || true)

open_trainer() {
    local title="$1"
    local script="$2"
    local log="/tmp/${title// /_}.log"
    DISPLAY="${DISPLAY:-:1}" XAUTHORITY="${XAUTHORITY:-/run/user/1000/gdm/Xauthority}" \
        gnome-terminal --title="$title" -- bash -lc "cd \"$DFL_ROOT\" && ./$script 2>&1 | tee \"$log\""
}

if printf '%s\n' "$running" | grep -q -- "--model SAEHD"; then
    echo "SAEHD trainer already running. Left it alone."
else
    open_trainer "SAEHD train" "6.1.1_train_SAEHD.sh"
fi

if printf '%s\n' "$running" | grep -q -- "--model XSeg"; then
    echo "XSeg trainer already running. Left it alone."
else
    open_trainer "XSeg train" "5.4.8_XSeg_train_data_xseg.sh"
fi
