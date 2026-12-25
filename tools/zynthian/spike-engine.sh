# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Pau Aliagas <linuxnow@gmail.com>
#
# The spike's plugind engine, sourced by chain.sh, chain-e2e.sh and path-b.sh. The Zynthian engine that ships is the
# plugin-hostd engine of Open-Mixer/zynthian-ui (branch openmixer); these tools drive the
# daemon's chain verb through the spike's engine, zynthian_engine_plugind and zynthian_plugind_chain, which that
# fork does not carry. The spike's patch is read from the commit of this repository it was last changed at, never
# kept beside the tools: SPIKE_ENGINE_PATCH names a local copy instead.
#
# The commit is read from this repository's own history (`git show SPIKE_REV:SPIKE_PATCH_PATH` in the checkout these
# tools live in), never from a forge's raw URL: that URL carried the runner's organisation, and on a forge whose
# organisation GitHub does not serve (Open-Mixer-dev, the preflight hosts) it answered 404 for a file every clone
# holds. A clone without the commit (a shallow one) is refused by name, exit 2.
#
#   spike_engine_fetch <dir>                                   read the patch into <dir>, export SPIKE_ENGINE_PATCH
#   spike_engine_apply <zynthian-ui worktree at ZUI_SHA> <out-dir>
#
# A script that runs in a network namespace of its own fetches before it enters it.
# Exit 2 with the reason named when the patch cannot be read or does not apply.
ZUI_SHA=f46b0189b6163472db39aa607369f397ed23b65a
SPIKE_REV=b0190da1278f00253964b038ae3624762805472c
SPIKE_PATCH_PATH=docs/zynthian/zynthian_engine_plugind.patch
# the repository these tools live in: the patch is read from its history
SPIKE_REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

spike_engine_fetch() {
    [ -n "${SPIKE_ENGINE_PATCH:-}" ] && return 0
    SPIKE_ENGINE_PATCH=$1/zynthian_engine_plugind.patch
    git -C "$SPIKE_REPO" show "$SPIKE_REV:$SPIKE_PATCH_PATH" > "$SPIKE_ENGINE_PATCH" 2>/dev/null || {
        rm -f "$SPIKE_ENGINE_PATCH"
        echo "the spike engine's patch could not be read: $SPIKE_REPO holds no $SPIKE_PATCH_PATH at $SPIKE_REV (a clone with that commit is needed)" >&2; return 2; }
    export SPIKE_ENGINE_PATCH
}

spike_engine_apply() {
    local zui=$1
    spike_engine_fetch "$2" || return 2
    git -C "$zui" apply "$SPIKE_ENGINE_PATCH" || { echo "the spike engine's patch does not apply at zynthian-ui $ZUI_SHA" >&2; return 2; }
}
