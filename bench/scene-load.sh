#!/bin/bash
# How long a scene of plugins takes to load, to load again over the running one and to switch a ZS3, and the memory it
# holds, in plugin-hostd, mod-host and jalv (plugin-hostd#198). bench/README.md, "Loading a scene".
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
command -v python3 >/dev/null || { echo "scene-load.sh: python3 is needed" >&2; exit 2; }
exec python3 -I "$here/lib/scene_load.py" "$@"
