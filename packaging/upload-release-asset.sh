#!/usr/bin/env bash
set -euo pipefail

tag=${GITHUB_REF_NAME:?GitHub tag is required}
repo=${GITHUB_REPOSITORY:?GitHub repository is required}
asset=${1:?Release asset path is required}
test -f "$asset"

release_exists() {
    gh release view "$tag" --repo "$repo" --json id >/dev/null 2>&1
}

if ! release_exists; then
    # Several jobs can see a missing tag release. A losing create request is
    # safe once the winning job's release becomes visible.
    creation_output=$(gh release create "$tag" --repo "$repo" --verify-tag --title "$tag" --notes "" 2>&1) || true
    for delay in 1 2 4 8 16; do
        if release_exists; then
            break
        fi
        sleep "$delay"
    done
    if ! release_exists; then
        printf 'Release %s could not be found after creation.\n%s\n' "$tag" "$creation_output" >&2
        exit 1
    fi
fi

gh release upload "$tag" "$asset" --repo "$repo" --clobber
