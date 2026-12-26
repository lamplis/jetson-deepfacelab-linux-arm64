#!/usr/bin/env bash
# Backup packed aligned facesets and live models to the NAS.
# Skips a remote file when its size already matches the local file.
# Always SHA256-verifies every listed file, including skipped copies.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=env.sh
source "$ROOT/env.sh"
# shellcheck source=scripts/dfl_smb_backup_lib.sh
source "$ROOT/scripts/dfl_smb_backup_lib.sh"

WORKDIR="/tmp/dfl-backup-202612"
LIST="$WORKDIR/filelist.txt"
LOCAL_SUMS="$WORKDIR/SHA256SUMS"
REMOTE_SUMS="$WORKDIR/SHA256SUMS.remote"
MANIFEST="$WORKDIR/MANIFEST.txt"

mkdir -p "$WORKDIR"

dfl_backup_refuse_if_trainer
dfl_backup_file_list "$DFL_WORKSPACE" > "$LIST"
dfl_smb_ensure_mounted
dfl_backup_refuse_if_remote_growing "$DFL_WORKSPACE" "$BACKUP_DIR"

mkdir -p \
    "$BACKUP_DIR/data_src/aligned" \
    "$BACKUP_DIR/data_dst/aligned" \
    "$BACKUP_DIR/model" \
    "$BACKUP_DIR/model_xseg"

echo "Writing local SHA256SUMS"
dfl_sha256_write "$DFL_WORKSPACE" "$LOCAL_SUMS"

copied=0
skipped=0
while IFS= read -r rel; do
    [[ -z "$rel" ]] && continue
    src="$DFL_WORKSPACE/$rel"
    dst="$BACKUP_DIR/$rel"
    local_size="$(dfl_file_size "$src")"
    if [[ -f "$dst" ]]; then
        remote_size="$(dfl_file_size "$dst")"
        if [[ "$remote_size" == "$local_size" ]]; then
            echo "skip already present $rel"
            skipped=$((skipped + 1))
            continue
        fi
        echo "replace incomplete $rel (remote $remote_size, local $local_size)"
    else
        echo "copy $rel ($local_size bytes)"
    fi
    dfl_rsync_file "$src" "$dst"
    copied=$((copied + 1))
done < "$LIST"

{
    echo "timestamp: $(date --iso-8601=seconds)"
    echo "host: $(hostname)"
    echo "source: $DFL_WORKSPACE"
    echo "destination: $BACKUP_URI"
    echo "copied: $copied"
    echo "skipped: $skipped"
    echo
    while IFS= read -r rel; do
        [[ -z "$rel" ]] && continue
        printf '%s  %s\n' "$(dfl_file_size "$DFL_WORKSPACE/$rel")" "$rel"
    done < "$LIST"
} > "$MANIFEST"

dfl_rsync_file "$LOCAL_SUMS" "$BACKUP_DIR/SHA256SUMS"
dfl_rsync_file "$MANIFEST" "$BACKUP_DIR/MANIFEST.txt"

echo "Verifying remote sizes and SHA256"
failed=0
while IFS= read -r rel; do
    [[ -z "$rel" ]] && continue
    src="$DFL_WORKSPACE/$rel"
    dst="$BACKUP_DIR/$rel"
    if [[ ! -f "$dst" ]]; then
        echo "MISSING remote $rel" >&2
        failed=1
        continue
    fi
    local_size="$(dfl_file_size "$src")"
    remote_size="$(dfl_file_size "$dst")"
    if [[ "$local_size" != "$remote_size" ]]; then
        echo "SIZE MISMATCH $rel local=$local_size remote=$remote_size" >&2
        failed=1
    fi
done < "$LIST"

echo "Hashing remote copies"
: > "$REMOTE_SUMS"
while IFS= read -r rel; do
    [[ -z "$rel" ]] && continue
    (
        cd "$BACKUP_DIR"
        sha256sum -- "$rel"
    ) >> "$REMOTE_SUMS"
done < "$LIST"

if ! cmp -s "$LOCAL_SUMS" "$REMOTE_SUMS"; then
    echo "SHA256 mismatch between local sources and remote copies" >&2
    diff -u "$LOCAL_SUMS" "$REMOTE_SUMS" >&2 || true
    failed=1
fi

if [[ "$failed" -ne 0 ]]; then
    echo "backup verification failed" >&2
    exit 1
fi

src_pak_size="$(dfl_file_size "$BACKUP_DIR/data_src/aligned/faceset.pak")"
echo "remote data_src/aligned/faceset.pak size: $src_pak_size"
echo "copied: $copied  skipped: $skipped"
echo "backup verified"
