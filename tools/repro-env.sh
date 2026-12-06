#!/usr/bin/env bash
# Shared deterministic environment and archive helpers for reproducible builds.
# Sourced by build/release/packaging scripts; safe for Linux, macOS, and Git Bash.

export LC_ALL=C
export TZ=UTC

repro_to_host_path() {
    case "$(uname -s)" in
        MINGW*|MSYS*|CYGWIN*) cygpath -m "$1" ;;
        *) printf '%s' "$1" ;;
    esac
}

repro_ts_to_epoch() {
    local ts="$1"
    local y="${ts:0:4}" m="${ts:4:2}" d="${ts:6:2}" hh="${ts:9:2}" mm="${ts:11:2}" ss="${ts:13:2}"
    date -u -d "${y}-${m}-${d} ${hh}:${mm}:${ss}" +%s 2>/dev/null \
        || date -j -u -f "%Y%m%d-%H%M%S" "$ts" +%s 2>/dev/null \
        || python3 -c "import datetime; print(int(datetime.datetime($((10#$y)),$((10#$m)),$((10#$d)),$((10#$hh)),$((10#$mm)),$((10#$ss)),tzinfo=datetime.timezone.utc).timestamp()))"
}

repro_epoch_to_ts() {
    local ep="$1"
    date -u -d "@${ep}" +%Y%m%d-%H%M%S 2>/dev/null \
        || date -j -u -r "${ep}" +%Y%m%d-%H%M%S 2>/dev/null \
        || python3 -c "import datetime; print(datetime.datetime.fromtimestamp(${ep}, datetime.timezone.utc).strftime('%Y%m%d-%H%M%S'))"
}

repro_epoch_to_iso() {
    local ep="$1"
    # DOS timestamps inside zip/jar archives hold 2-second precision from 1980 to 2099.
    ep=$(( ep - (ep % 2) ))
    [ "$ep" -ge 315532802 ] || ep=315532802
    [ "$ep" -le 4102444798 ] || ep=4102444798
    date -u -d "@${ep}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
        || date -j -u -r "${ep}" +%Y-%m-%dT%H:%M:%SZ 2>/dev/null \
        || python3 -c "import datetime; print(datetime.datetime.fromtimestamp(${ep}, datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'))"
}

repro_clamp_tree() {
    local root="$1" ep="$2" stamp
    if touch -h -d "@${ep}" "$root" 2>/dev/null; then
        find "$root" -exec touch -h -d "@${ep}" {} +
    else
        stamp="$(date -j -u -r "${ep}" +%Y%m%d%H%M.%S 2>/dev/null || python3 -c "import datetime; print(datetime.datetime.fromtimestamp(${ep}, datetime.timezone.utc).strftime('%Y%m%d%H%M.%S'))")"
        find "$root" -exec touch -h -t "$stamp" {} +
    fi
}

# Build a deterministic jar/zip from <root> (or optional relative <subpath> under <root>).
# Usage: repro_jar_dir <root> <out_file> <iso_date> [manifest_or_empty] [subpath]
repro_jar_dir() {
    local root="$1" out="$2" iso="$3" manifest="${4:-}" subpath="${5:-.}"
    local abs_out out_dir list_file host_out host_list host_manifest
    out_dir="$(cd "$(dirname "$out")" && pwd)"
    abs_out="$out_dir/$(basename "$out")"
    list_file="$(mktemp)"
    (
        cd "$root"
        LC_ALL=C find "$subpath" ! -type d | sed 's|^\./||' | LC_ALL=C sort \
            | sed 's/\\/\\\\/g; s/"/\\"/g; s/.*/"&"/' > "$list_file"
        host_out="$(repro_to_host_path "$abs_out")"
        host_list="$(repro_to_host_path "$list_file")"
        if [ -n "$manifest" ]; then
            host_manifest="$(repro_to_host_path "$manifest")"
            jar --create --file="$host_out" --manifest="$host_manifest" --date="$iso" "@$host_list"
        else
            jar --create --no-manifest --file="$host_out" --date="$iso" "@$host_list"
        fi
    )
    rm -f "$list_file"
}
