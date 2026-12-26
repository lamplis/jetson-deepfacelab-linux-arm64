#!/usr/bin/env bash
# Shared helpers for 1.1.2 backup and 1.1.3 restore.
# Sourced, not executed. Does not start or stop a trainer.

SMB_URI="smb://192.168.1.33/media3to"
BACKUP_URI="smb://192.168.1.33/media3to/AI/Backup202612"
GVFS_SHARE="/run/user/1000/gvfs/smb-share:server=192.168.1.33,share=media3to"
BACKUP_DIR="$GVFS_SHARE/AI/Backup202612"

dfl_smb_ensure_mounted() {
    if [[ -d "$BACKUP_DIR" || -d "$GVFS_SHARE/AI" ]]; then
        mkdir -p "$BACKUP_DIR"
        return 0
    fi
    if [[ ! -d "$GVFS_SHARE" ]]; then
        echo "Mounting $SMB_URI"
        gio mount "$SMB_URI" || true
    fi
    if [[ ! -d "$GVFS_SHARE" ]]; then
        echo "SMB share is not mounted: $GVFS_SHARE" >&2
        echo "Open $SMB_URI in the file manager, then retry." >&2
        return 1
    fi
    mkdir -p "$BACKUP_DIR"
    if [[ ! -d "$BACKUP_DIR" ]]; then
        echo "Cannot create backup directory: $BACKUP_DIR" >&2
        return 1
    fi
}

# Print PIDs of real trainers. Ignore shells whose command line only mentions the trainer.
dfl_backup_refuse_if_trainer() {
    local pid cmd found=0
    while IFS= read -r pid; do
        [[ -z "$pid" ]] && continue
        cmd="$(ps -o cmd= -p "$pid" 2>/dev/null || true)"
        case "$cmd" in
            *python*main.py\ train*)
                if [[ $found -eq 0 ]]; then
                    echo "A trainer is running. Backup and restore of live models is refused." >&2
                    found=1
                fi
                ps -o pid,ppid,sid,cmd -p "$pid" >&2 || true
                ;;
        esac
    done < <(pgrep -f '[m]ain.py train' || true)
    if [[ $found -ne 0 ]]; then
        return 1
    fi
    return 0
}

dfl_backup_file_list() {
    local workspace="${1:-$DFL_WORKSPACE}"
    local f rel

    if [[ ! -f "$workspace/data_src/aligned/faceset.pak" ]]; then
        echo "Missing $workspace/data_src/aligned/faceset.pak" >&2
        echo "Pack the source faceset first: ./0.sh 4.2.2" >&2
        return 1
    fi
    if [[ ! -f "$workspace/data_dst/aligned/faceset.pak" ]]; then
        echo "Missing $workspace/data_dst/aligned/faceset.pak" >&2
        echo "Pack the destination faceset first: ./0.sh 5.2.2" >&2
        return 1
    fi

    printf '%s\n' "data_src/aligned/faceset.pak"
    printf '%s\n' "data_dst/aligned/faceset.pak"

    if [[ ! -d "$workspace/model" ]]; then
        echo "Missing $workspace/model" >&2
        return 1
    fi
    while IFS= read -r -d '' f; do
        rel="model/$(basename "$f")"
        printf '%s\n' "$rel"
    done < <(find "$workspace/model" -maxdepth 1 -type f -print0 | sort -z)

    if [[ ! -d "$workspace/model_xseg" ]]; then
        echo "Missing $workspace/model_xseg" >&2
        return 1
    fi
    while IFS= read -r -d '' f; do
        rel="model_xseg/$(basename "$f")"
        printf '%s\n' "$rel"
    done < <(find "$workspace/model_xseg" -maxdepth 1 -type f -print0 | sort -z)
}

dfl_sha256_write() {
    local root="$1"
    local outfile="$2"
    local rel
    local list
    list="$(mktemp)"
    if ! dfl_backup_file_list "$root" > "$list"; then
        rm -f "$list"
        return 1
    fi
    (
        cd "$root" || exit 1
        while IFS= read -r rel; do
            [[ -z "$rel" ]] && continue
            sha256sum -- "$rel"
        done < "$list"
    ) > "$outfile"
    rm -f "$list"
}

dfl_rsync_file() {
    local src="$1"
    local dst="$2"
    local rc=0
    mkdir -p "$(dirname "$dst")"
    # GVFS/SMB rejects chmod. rsync still copies the bytes, then exits 23.
    rsync -t --partial --inplace --no-perms --no-owner --no-group -- "$src" "$dst" || rc=$?
    if [[ $rc -eq 0 ]]; then
        return 0
    fi
    if [[ $rc -eq 23 && -f "$dst" && "$(stat -c%s -- "$src")" == "$(stat -c%s -- "$dst")" ]]; then
        echo "rsync: GVFS does not support permissions; size matches for $(basename "$dst")"
        return 0
    fi
    return "$rc"
}

dfl_file_size() {
    stat -c%s -- "$1"
}

# Exit 1 if a remote file that still needs copying is changing size.
dfl_backup_refuse_if_remote_growing() {
    local workspace="$1"
    local backup_dir="$2"
    local rel src dst s1 s2 local_size
    local list
    list="$(mktemp)"
    dfl_backup_file_list "$workspace" > "$list" || {
        rm -f "$list"
        return 1
    }
    while IFS= read -r rel; do
        [[ -z "$rel" ]] && continue
        src="$workspace/$rel"
        dst="$backup_dir/$rel"
        local_size="$(dfl_file_size "$src")"
        if [[ -f "$dst" ]]; then
            s1="$(dfl_file_size "$dst")"
            if [[ "$s1" == "$local_size" ]]; then
                continue
            fi
            sleep 2
            s2="$(dfl_file_size "$dst")"
            if [[ "$s1" != "$s2" ]]; then
                echo "Remote file is still changing: $dst ($s1 -> $s2)" >&2
                echo "Wait until the other copy finishes, then retry." >&2
                rm -f "$list"
                return 1
            fi
        fi
    done < "$list"
    rm -f "$list"
}

dfl_verify_tree_against_sums() {
    local root="$1"
    local sums="$2"
    local rel hash expected actual size_expected size_actual
    local failed=0

    if [[ ! -f "$sums" ]]; then
        echo "Missing checksum file: $sums" >&2
        return 1
    fi

    while IFS= read -r line; do
        [[ -z "$line" ]] && continue
        hash="${line%% *}"
        rel="${line#* }"
        rel="${rel# }"
        rel="${rel#\*}"
        if [[ ! -f "$root/$rel" ]]; then
            echo "MISSING $rel" >&2
            failed=1
            continue
        fi
        actual="$(sha256sum -- "$root/$rel" | awk '{print $1}')"
        if [[ "$actual" != "$hash" ]]; then
            echo "HASH MISMATCH $rel" >&2
            failed=1
        else
            echo "ok $rel"
        fi
    done < "$sums"

    return "$failed"
}
