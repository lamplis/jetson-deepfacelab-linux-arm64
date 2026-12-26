#!/usr/bin/env bash
# Restore packed aligned facesets and live models from the NAS backup.
# Default target is workspace/. Existing different files are never overwritten.
#
#   ./1.1.3_workspace_restore_smb.sh --verify-only
#   ./1.1.3_workspace_restore_smb.sh --to /tmp/dfl-restore-test
#   ./1.1.3_workspace_restore_smb.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "$ROOT/env.sh"
# shellcheck source=scripts/dfl_smb_backup_lib.sh
source "$ROOT/scripts/dfl_smb_backup_lib.sh"

VERIFY_ONLY=0
DEST="$DFL_WORKSPACE"

usage() {
    echo "usage: $0 [--verify-only] [--to DIR]" >&2
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --verify-only)
            VERIFY_ONLY=1
            shift
            ;;
        --to)
            if [[ $# -lt 2 ]]; then
                usage
                exit 2
            fi
            DEST="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage
            exit 2
            ;;
    esac
done

dfl_smb_ensure_mounted

SUMS="$BACKUP_DIR/SHA256SUMS"
if [[ ! -f "$SUMS" ]]; then
    echo "Missing $SUMS" >&2
    echo "Run ./1.1.2_workspace_backup_smb.sh first." >&2
    exit 1
fi

echo "Verifying backup at $BACKUP_DIR"
if ! dfl_verify_tree_against_sums "$BACKUP_DIR" "$SUMS"; then
    echo "backup verify failed" >&2
    exit 1
fi
echo "backup verify ok"

if [[ "$VERIFY_ONLY" -eq 1 ]]; then
    echo "verify-only: workspace not written"
    exit 0
fi

# Restoring onto the live workspace must not race a trainer writing model files.
if [[ "$DEST" == "$DFL_WORKSPACE" ]]; then
    dfl_backup_refuse_if_trainer
fi

mkdir -p "$DEST"

restored=0
skipped_identical=0
skipped_conflict=0
conflict_names=()

while IFS= read -r line; do
    [[ -z "$line" ]] && continue
    hash="${line%% *}"
    rel="${line#* }"
    rel="${rel# }"
    rel="${rel#\*}"
    src="$BACKUP_DIR/$rel"
    dst="$DEST/$rel"

    if [[ ! -f "$src" ]]; then
        echo "MISSING backup file $rel" >&2
        exit 1
    fi

    if [[ -f "$dst" ]]; then
        actual="$(sha256sum -- "$dst" | awk '{print $1}')"
        if [[ "$actual" == "$hash" ]]; then
            echo "skip identical $rel"
            skipped_identical=$((skipped_identical + 1))
            continue
        fi
        echo "skip conflict $(basename "$rel")"
        skipped_conflict=$((skipped_conflict + 1))
        conflict_names+=("$(basename "$rel")")
        continue
    fi

    mkdir -p "$(dirname "$dst")"
    echo "restore $rel"
    # Destination does not exist: copy without clobbering.
    cp -n -- "$src" "$dst"
    if [[ ! -f "$dst" ]]; then
        echo "restore failed to create $dst" >&2
        exit 1
    fi
    actual="$(sha256sum -- "$dst" | awk '{print $1}')"
    if [[ "$actual" != "$hash" ]]; then
        echo "HASH MISMATCH after restore $rel" >&2
        exit 1
    fi
    restored=$((restored + 1))
done < "$SUMS"

echo "restored: $restored"
echo "skipped identical: $skipped_identical"
echo "skipped conflict: $skipped_conflict"
if [[ "$skipped_conflict" -ne 0 ]]; then
    echo "conflicting basenames: ${conflict_names[*]}"
    exit 1
fi

echo "restore verified"
