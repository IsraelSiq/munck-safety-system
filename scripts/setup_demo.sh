#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."

uv sync --locked --python 3.12 --extra demo --group bootstrap --no-dev --no-editable \
    --no-build-isolation-package munck-safety-system
.venv/bin/python -m pip check

mkdir -p videos
temp_asset=
trap 'if [[ -n "$temp_asset" ]]; then rm -f -- "$temp_asset"; fi' EXIT
while read -r checksum url path; do
    [[ -n "$checksum" && "$checksum" != \#* ]] || continue
    if [[ ! -f "$path" ]]; then
        temp_asset=$(mktemp "${path}.XXXXXX")
        curl --fail --silent --show-error --location --retry 3 \
            --proto '=https' --proto-redir '=https' --output "$temp_asset" "$url"
        if ! printf '%s  %s\n' "$checksum" "$temp_asset" | sha256sum --check --status; then
            printf 'SHA-256 inválido: %s\n' "$url" >&2
            exit 1
        fi
        mv -- "$temp_asset" "$path"
        temp_asset=
    fi
    printf '%s  %s\n' "$checksum" "$path" | sha256sum --check
done < scripts/demo-assets.txt

printf '\nDemo local: SDL_AUDIODRIVER=dummy .venv/bin/munck-safety --config config/demo.json --operation-active\n'
