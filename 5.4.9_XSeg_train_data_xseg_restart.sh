#!/usr/bin/env bash
# Save and restart the XSeg trainer only. SAEHD is also "main.py train" and is never signaled.
source env.sh

xseg_pids() {
  local pid cmd
  for pid in $(pgrep -f "[m]ain.py train" || true); do
    cmd=$(tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null || true)
    if [[ "$cmd" == *"main.py train"* && "$cmd" == *"--model XSeg"* && "$cmd" != *"--model SAEHD"* ]]; then
      echo "$pid"
    fi
  done
}

wait_gone() {
  local seconds="$1"
  local i pid alive
  shift
  for ((i = 1; i <= seconds; i++)); do
    alive=0
    for pid in "$@"; do
      if kill -0 "$pid" 2>/dev/null; then
        alive=1
      fi
    done
    if [[ "$alive" -eq 0 ]]; then
      return 0
    fi
    sleep 1
  done
  return 1
}

mapfile -t pids < <(xseg_pids)
if [[ ${#pids[@]} -gt 0 ]]; then
  echo "Stopping the XSeg trainer (${pids[*]}). The model is saved. SAEHD is left running."
  for pid in "${pids[@]}"; do
    kill -INT "$pid" 2>/dev/null || true
  done
  if ! wait_gone 60 "${pids[@]}"; then
    echo "XSeg is still exiting. Sending the second interrupt to those processes only."
    for pid in "${pids[@]}"; do
      if kill -0 "$pid" 2>/dev/null; then
        kill -INT "$pid" 2>/dev/null || true
      fi
    done
    if ! wait_gone 20 "${pids[@]}"; then
      echo "XSeg did not exit. Sending SIGTERM to those processes only." >&2
      for pid in "${pids[@]}"; do
        if kill -0 "$pid" 2>/dev/null; then
          kill -TERM "$pid" 2>/dev/null || true
        fi
      done
      if ! wait_gone 15 "${pids[@]}"; then
        echo "XSeg is still running. SAEHD was not signaled. Restart aborted." >&2
        exit 1
      fi
    fi
  fi
fi

exec "$DFL_ROOT/5.4.8_XSeg_train_data_xseg.sh"
